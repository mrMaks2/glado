from datetime import date
from decimal import Decimal, ROUND_FLOOR
from statistics import median

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from catalog.models import ProductVariant
from catalog.services import normalized_article_ids
from workspaces.models import AuditEvent
from .models import PurchaseDraft, PurchaseOrder, PurchaseOrderRevision, Supplier
from .planning import build_purchase_plan, quantity


def order_data(order):
    return {
        "id": order.id,
        "supplier_id": order.supplier_id,
        "reference": order.reference,
        "status": order.status,
        "revision": order.revision,
        "ordered_on": str(order.ordered_on) if order.ordered_on else None,
        "expected_on": str(order.expected_on),
        "received_on": str(order.received_on) if order.received_on else None,
        "lines": order.lines,
        "payments": order.payments,
    }


def supplier_data(supplier):
    actual = [
        (order.received_on - order.ordered_on).days
        for order in PurchaseOrder.objects.filter(
            supplier=supplier,
            status="received",
            ordered_on__isnull=False,
            received_on__isnull=False,
        )
    ]
    return {
        "id": supplier.id,
        "name": supplier.name,
        "contact": supplier.contact,
        "lead_time_days": supplier.lead_time_days,
        "pack_size": supplier.pack_size,
        "minimum_order": supplier.minimum_order,
        "observed_lead": {
            "count": len(actual),
            "median": median(actual) if actual else None,
            "min": min(actual) if actual else None,
            "max": max(actual) if actual else None,
        },
    }


def save_order(token, actor, data):
    today = timezone.localdate()
    supplier = Supplier.objects.get(pk=data.get("supplier_id"), token=token)
    reference = str(data.get("reference") or "").strip()
    if not reference or len(reference) > 100:
        raise ValidationError("Укажите номер заказа до 100 символов.")
    expected = date.fromisoformat(str(data.get("expected_on") or ""))
    ordered = (
        date.fromisoformat(str(data["ordered_on"])) if data.get("ordered_on") else None
    )
    received = (
        date.fromisoformat(str(data["received_on"]))
        if data.get("received_on")
        else None
    )
    status = data.get("status", "draft")
    if status not in ("draft", "placed", "received", "cancelled") or (
        status in ("placed", "received") and ordered is None
    ):
        raise ValidationError("Для размещённого заказа укажите дату заказа.")
    if ordered and (ordered > today or expected < ordered):
        raise ValidationError("Проверьте дату заказа и ожидаемую поставку.")
    if status == "received" and (
        received is None or received < ordered or received > today
    ):
        raise ValidationError("Укажите фактическую дату получения.")
    lines = data.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 200:
        raise ValidationError("Добавьте 1–200 строк заказа.")
    known = set(normalized_article_ids(token))
    variants = set(
        ProductVariant.objects.filter(
            cabinet_product__cabinet__token=token
        ).values_list("cabinet_product__product__external_id", "external_id")
    )
    prepared, seen = [], set()
    for line in lines:
        if not isinstance(line, dict):
            raise ValidationError("Некорректная строка заказа.")
        article, variant = (
            str(line.get("article") or ""),
            str(line.get("variant") or ""),
        )
        if (
            article not in known
            or (variant and (article, variant) not in variants)
            or (article, variant) in seen
        ):
            raise ValidationError("Проверьте кабинет, варианты и повторяющиеся товары.")
        seen.add((article, variant))
        count = int(quantity(line.get("quantity"), "quantity", minimum=1, integer=True))
        cost = quantity(line.get("purchase_cost"), "purchase_cost", minimum="0.01")
        pack = int(
            quantity(
                line.get("pack_size", supplier.pack_size),
                "pack_size",
                minimum=1,
                integer=True,
            )
        )
        moq = int(
            quantity(
                line.get("minimum_order", supplier.minimum_order),
                "minimum_order",
                minimum=1,
                integer=True,
            )
        )
        if count % pack or count < moq:
            raise ValidationError(
                "Количество должно учитывать упаковку и минимальную партию."
            )
        prepared.append(
            {
                "article": article,
                "variant": variant,
                "quantity": count,
                "purchase_cost": str(cost),
                "pack_size": pack,
                "minimum_order": moq,
            }
        )
    payments = data.get("payments") or []
    if not isinstance(payments, list) or len(payments) > 30:
        raise ValidationError("Не больше 30 платежей заказа.")
    schedule = []
    for payment in payments:
        day = date.fromisoformat(str(payment.get("date") or ""))
        if ordered and day < ordered:
            raise ValidationError("Дата платежа раньше заказа.")
        schedule.append(
            {
                "date": str(day),
                "amount": str(
                    quantity(
                        payment.get("amount"),
                        "payment",
                        minimum="0.01",
                        maximum="999999999999.99",
                    )
                ),
                "paid": payment.get("paid") is True,
            }
        )
    total = sum(Decimal(line["purchase_cost"]) * line["quantity"] for line in prepared)
    if (
        status in ("placed", "received")
        and sum((Decimal(payment["amount"]) for payment in schedule), Decimal(0))
        != total
    ):
        raise ValidationError(
            "Календарь платежей должен покрывать полную стоимость заказа."
        )
    with transaction.atomic():
        type(token).objects.select_for_update().get(pk=token.pk)
        if data.get("id"):
            order = PurchaseOrder.objects.select_for_update().get(
                pk=data["id"], token=token
            )
            if data.get("revision") != order.revision:
                raise ValidationError("Заказ изменён. Обновите версию.")
            if order.status in ("received", "cancelled"):
                raise ValidationError("Закрытый заказ нельзя изменять.")
            if order.status == "placed" and status == "draft":
                raise ValidationError("Размещённый заказ нельзя вернуть в черновик.")
            order.revision += 1
        else:
            if PurchaseOrder.objects.filter(token=token, reference=reference).exists():
                raise ValidationError("Заказ с таким номером уже существует.")
            order = PurchaseOrder(token=token)
        order.supplier, order.reference, order.status = supplier, reference, status
        order.expected_on, order.ordered_on, order.received_on = (
            expected,
            ordered,
            received,
        )
        order.lines, order.payments, order.actor = prepared, schedule, actor
        order.save()
        snapshot = order_data(order)
        PurchaseOrderRevision.objects.create(
            order=order, revision=order.revision, snapshot=snapshot, actor=actor
        )
        AuditEvent.objects.create(
            workspace=token.cabinet.workspace,
            actor=actor,
            action="purchase_order_saved",
            entity_type="purchase_order",
            entity_id=str(order.id),
            after=snapshot,
        )
    return snapshot


def incoming_orders(token):
    result = {}
    today = timezone.localdate()
    for order in PurchaseOrder.objects.filter(token=token, status="placed"):
        for line in order.lines:
            result.setdefault((line["article"], line.get("variant", "")), []).append(
                {
                    "order_id": order.id,
                    "reference": order.reference,
                    "eta": str(max(today, order.expected_on)),
                    "confirmed_eta": str(order.expected_on),
                    "overdue": order.expected_on < today,
                    "quantity": line["quantity"] if order.expected_on >= today else 0,
                    "ordered_quantity": line["quantity"],
                }
            )
    return result


def build_scenarios(token, inputs):
    today = timezone.localdate()
    items = inputs.get("products")
    if not isinstance(items, list) or not items or len(items) > 200:
        raise ValidationError("Добавьте 1–200 товаров.")
    known = set(normalized_article_ids(token))
    variants = set(
        ProductVariant.objects.filter(
            cabinet_product__cabinet__token=token
        ).values_list("cabinet_product__product__external_id", "external_id")
    )
    suppliers = {
        supplier.id: supplier for supplier in Supplier.objects.filter(token=token)
    }
    incoming = incoming_orders(token)
    identities = {
        (str(item.get("article") or ""), str(item.get("variant") or ""))
        for item in items
        if isinstance(item, dict)
    }
    if any((article, "") in identities and variant for article, variant in identities):
        raise ValidationError(
            "Нельзя одновременно планировать весь артикул и его отдельные варианты."
        )
    prepared = []
    for item in items:
        if not isinstance(item, dict):
            raise ValidationError("Некорректный товар.")
        article, variant = (
            str(item.get("article") or ""),
            str(item.get("variant") or ""),
        )
        if article not in known or (variant and (article, variant) not in variants):
            raise ValidationError("Выберите товары и варианты из кабинета.")
        row = dict(item)
        supplier = (
            suppliers.get(int(item["supplier_id"])) if item.get("supplier_id") else None
        )
        if item.get("supplier_id") and supplier is None:
            raise ValidationError("Поставщик из другого кабинета.")
        if supplier:
            row.update(
                lead_time_days=supplier.lead_time_days,
                pack_size=supplier.pack_size,
                minimum_order=supplier.minimum_order,
            )
        manual = item.get("incoming") or []
        if not isinstance(manual, list) or any(
            not isinstance(delivery, dict) for delivery in manual
        ):
            raise ValidationError("Некорректные поставки.")
        # A manual row with an order ID cannot count that same registered order twice.
        if any(delivery.get("order_id") for delivery in manual):
            raise ValidationError(
                "Зарегистрированные заказы учитываются автоматически. Удалите их из ручных поставок."
            )
        registered = (
            incoming.get((article, variant), [])
            if variant
            else [
                delivery
                for (sku, _size), deliveries in incoming.items()
                if sku == article
                for delivery in deliveries
            ]
        )
        if any(
            str(delivery.get("eta")) == known_delivery["eta"]
            and quantity(delivery.get("quantity"), "incoming quantity", integer=True)
            == known_delivery["ordered_quantity"]
            for delivery in manual
            for known_delivery in registered
        ):
            raise ValidationError(
                "Ручная поставка совпадает с заказом в реестре. Удалите повтор."
            )
        row["incoming"] = manual + registered
        row["registered_orders"] = registered
        prepared.append(row)
    cash = inputs.get("cash") or {}
    has_cash = cash.get("opening_balance") not in (None, "")
    events = []
    if has_cash:
        opening = quantity(
            cash["opening_balance"], "opening_balance", maximum="999999999999.99"
        )
        receipts = cash.get("receipts") or []
        if not isinstance(receipts, list) or len(receipts) > 100:
            raise ValidationError("Не больше 100 ожидаемых поступлений.")
        for receipt in receipts:
            day = date.fromisoformat(str(receipt.get("date") or ""))
            if day < today:
                raise ValidationError(
                    "Прошлые выплаты включите в текущий остаток денег."
                )
            events.append(
                {
                    "date": day,
                    "amount": quantity(
                        receipt.get("amount"), "receipt", maximum="999999999999.99"
                    ),
                    "reason": str(receipt.get("reference") or "Поступление")[:100],
                    "source": "seller_forecast",
                }
            )
        for order in PurchaseOrder.objects.filter(
            token=token, status__in=("placed", "received")
        ):
            for payment in order.payments:
                if not payment.get("paid"):
                    events.append(
                        {
                            "date": max(today, date.fromisoformat(payment["date"])),
                            "amount": -Decimal(payment["amount"]),
                            "reason": order.reference,
                            "source": "purchase_order",
                        }
                    )
    else:
        opening = None
    results = {}
    factors = {"weak": Decimal("0.75"), "base": Decimal("1"), "strong": Decimal("1.25")}
    for name, factor in factors.items():
        plan = build_purchase_plan(
            [
                {
                    **item,
                    "daily_demand": quantity(item.get("daily_demand"), "daily_demand")
                    * factor,
                }
                for item in prepared
            ],
            budget=None if has_cash else inputs.get("budget"),
            as_of=today,
        )
        calendar = list(events)
        if has_cash and inputs.get("budget") not in (None, ""):
            plan["budget"] = quantity(
                inputs["budget"], "budget", maximum="999999999999.99"
            )
        allocated = Decimal(0)
        for row in plan["rows"]:
            if row["payment_date"] < today:
                raise ValidationError("Дата оплаты черновика не может быть в прошлом.")
            if opening is not None:
                payment_day = row["payment_date"]
                days = sorted(
                    {
                        payment_day,
                        *(
                            event["date"]
                            for event in calendar
                            if event["date"] >= payment_day
                        ),
                    }
                )
                available = min(
                    opening
                    + sum(
                        (event["amount"] for event in calendar if event["date"] <= day),
                        Decimal(0),
                    )
                    for day in days
                )
                if plan["budget"] is not None:
                    available = min(available, plan["budget"] - allocated)
                affordable = (
                    int(
                        (
                            max(available, Decimal(0))
                            / (row["purchase_cost"] * row["pack_size"])
                        ).to_integral_value(rounding=ROUND_FLOOR)
                    )
                    * row["pack_size"]
                )
                chosen = min(row["quantity"], affordable)
                if chosen < row["minimum_order"]:
                    chosen = 0
                row["quantity"], row["amount"] = chosen, chosen * row["purchase_cost"]
                row["unfunded_quantity"] = row["required_quantity"] - chosen
                row["status"] = (
                    "cash_limited"
                    if row["unfunded_quantity"]
                    else ("planned" if chosen else "covered")
                )
            if row["amount"]:
                calendar.append(
                    {
                        "date": row["payment_date"],
                        "amount": -row["amount"],
                        "reason": f"Черновик {row['article']} {row['variant']}",
                        "source": "draft",
                    }
                )
            allocated += row["amount"]
            row["incoming_orders"] = next(
                item["registered_orders"]
                for item in prepared
                if str(item["article"]) == row["article"]
                and str(item.get("variant") or "") == row["variant"]
            )
            row["overdue_supply"] = any(
                delivery["overdue"] for delivery in row["incoming_orders"]
            )
        plan["total_cost"] = sum((row["amount"] for row in plan["rows"]), Decimal(0))
        plan["remaining_budget"] = (
            plan["budget"] - plan["total_cost"] if plan["budget"] is not None else None
        )
        plan["unfunded_products"] = sum(
            row["unfunded_quantity"] > 0 for row in plan["rows"]
        )
        balance, daily = opening, []
        for day in sorted({event["date"] for event in calendar}):
            changes = [event for event in calendar if event["date"] == day]
            balance = (
                balance + sum((event["amount"] for event in changes), Decimal(0))
                if balance is not None
                else None
            )
            daily.append(
                {
                    "date": day,
                    "balance": balance,
                    "events": changes,
                    "gap": balance is not None and balance < 0,
                }
            )
        plan.update(
            demand_factor=factor,
            cash_calendar=daily,
            cash_quality="seller_forecast" if has_cash else "missing",
            cash_gap=any(day["gap"] for day in daily),
        )
        results[name] = plan
    return results


def save_draft(token, actor, data):
    from common.frontend_api import json_safe

    name = str(data.get("name") or "").strip()
    if not name or len(name) > 200:
        raise ValidationError("Укажите название черновика.")
    with transaction.atomic():
        type(token).objects.select_for_update().get(pk=token.pk)
        latest = (
            PurchaseDraft.objects.filter(token=token, name=name)
            .order_by("-revision")
            .first()
        )
        if data.get("revision", 0) != (latest.revision if latest else 0):
            raise ValidationError("Черновик изменён. Обновите версию.")
        scenarios = build_scenarios(token, data)
        draft = PurchaseDraft.objects.create(
            token=token,
            actor=actor,
            name=name,
            revision=(latest.revision + 1 if latest else 1),
            inputs=data,
            scenarios=json_safe(scenarios),
        )
    return {
        "id": draft.id,
        "name": draft.name,
        "revision": draft.revision,
        "inputs": draft.inputs,
        "scenarios": draft.scenarios,
    }
