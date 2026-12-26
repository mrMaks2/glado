"""Reconcile an outstanding writer without repeating its HTTP request."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from price_tools.models import RepricerLog, RepricerUpload
from price_tools.services import fetch_wb_prices_api_rows, verify_reprice_upload
from promotion_tools.models import AutoBidderRule
from promotion_tools.services import fetch_campaign_states
from workspaces.models import AuditEvent
from .models import ProductExecutionLock


def recover_lock(token, article, actor):
    lock = ProductExecutionLock.objects.get(token=token, article_number=str(article))
    if not lock.owner:
        return {"status": "free"}
    if lock.owner.startswith("plan:"):
        raise ValidationError("Сверьте общий план, которому принадлежит блокировка.")
    if lock.reference.get(
        "state"
    ) == "sending" and timezone.now() - lock.acquired_at < timedelta(minutes=5):
        raise ValidationError(
            "Запрос ещё отправляется. Повторите сверку после завершения."
        )
    owner, reference = lock.owner, lock.reference
    decisions = [
        item
        for item in reference.get("decisions", [])
        if str(item.get("article_id")) == str(article)
    ]
    if not decisions:
        raise ValidationError("Нет сохранённых значений изменения.")
    kind, rejected = reference.get("kind"), False
    if kind == "repricer":
        rows = {
            str(row["article"]): row
            for row in fetch_wb_prices_api_rows(token, [str(article)], fresh=True)
        }
        actual = rows.get(str(article))
        applied = bool(
            actual
            and actual.get("seller_price_verified")
            and all(
                Decimal(str(actual["seller_base_price"]))
                == Decimal(str(item["new_base_price"]))
                and Decimal(str(actual["seller_discount"]))
                == Decimal(str(item["discount"]))
                for item in decisions
            )
        )
        if not applied and reference.get("upload_id"):
            report = verify_reprice_upload(
                RepricerUpload.objects.get(pk=reference["upload_id"], token=token)
            )
            rejected = str(article) in {
                str(item["article_id"]) for item in report.get("rejected", [])
            } and bool(
                actual
                and all(
                    Decimal(str(actual["seller_base_price"]))
                    == Decimal(str(item["old_base_price"]))
                    and Decimal(str(actual["seller_discount"]))
                    == Decimal(str(item.get("old_discount", 0)))
                    for item in decisions
                )
            )
    elif kind == "autobidder":
        states = fetch_campaign_states(
            AutoBidderRule.objects.get(pk=reference.get("rule_id"), token=token),
            fresh=True,
        )
        applied = True
        for item in decisions:
            actual = (
                (states.get(str(item["campaign_id"])) or {}).get("bids") or {}
            ).get(str(article))
            applied = (
                applied
                and actual is not None
                and abs(Decimal(str(actual)) - Decimal(str(item["new_bid"])))
                <= Decimal("0.01")
            )
    else:
        raise ValidationError("Неизвестный источник блокировки.")
    if not applied and not rejected:
        return {
            "status": "unresolved",
            "message": "WB не подтвердил результат. Блокировка сохранена; повторная отправка запрещена.",
        }
    with transaction.atomic():
        current = ProductExecutionLock.objects.select_for_update().get(pk=lock.pk)
        if current.owner != owner or current.reference != reference:
            raise ValidationError("Состояние изменилось. Обновите данные.")
        current.owner, current.reference, current.acquired_at = "", {}, None
        current.save()
        if kind == "repricer" and reference.get("upload_id"):
            RepricerLog.objects.filter(
                token=token,
                article_id=str(article),
                upload_id=reference["upload_id"],
                status="processing",
            ).update(status="applied" if applied else "rejected")
        AuditEvent.objects.create(
            workspace=token.cabinet.workspace,
            actor=actor,
            action="product_lock_reconciled",
            entity_type="product",
            entity_id=str(article),
            before={"owner": owner, "reference": reference},
            after={"status": "applied" if applied else "rejected"},
        )
    return {"status": "applied" if applied else "rejected"}
