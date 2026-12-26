"""Import WB report JSON; preserve source rows and keep accounting claims explicit.

Source field definitions: https://dev.wildberries.ru/docs/openapi/financial-reports-and-accounting
Supports current camelCase exports and archived snake_case exports. No obsolete API requests.
"""

import hashlib
import json
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.dateparse import parse_date

from .models import (
    FinancialOperation,
    FinancialOperationRevision,
    FinancialReportImport,
)


FIELDS = {
    "sale_payout": ("forPay", "ppvz_for_pay"),
    "retail_amount": ("retailAmount", "retail_amount"),
    "delivery": ("deliveryService", "delivery_rub"),
    "storage": ("storageFee", "storage_fee", "paidStorage", "paid_storage"),
    "penalties": ("penalty", "penalty"),
    "acceptance": ("paidAcceptance", "paid_acceptance"),
    "deductions": ("deduction", "deduction"),
    "additional_payment": ("additionalPayment", "additional_payment"),
}


def field(row, *aliases):
    return next((row[key] for key in aliases if key in row), None)


def normalize_operation(row):
    if not isinstance(row, dict):
        raise ValidationError("Каждая строка отчёта должна быть объектом.")
    external_id = str(field(row, "rrdId", "rrd_id") or "")
    day = parse_date(str(field(row, "rrDate", "rr_dt") or "")[:10])
    if not external_id.isdigit() or len(external_id) > 100 or day is None:
        raise ValidationError("Строке отчёта нужны номер rrdId и дата rrDate.")
    if (row.get("currency") or row.get("currency_name") or "RUB") not in ("RUB", "руб"):
        raise ValidationError("Поддерживаются отчёты в рублях.")
    article = str(field(row, "nmId", "nm_id") or "")
    if article == "0":
        article = ""
    if len(article) > 100 or (article and not article.isdigit()):
        raise ValidationError("Некорректный артикул в финансовом отчёте.")
    doc_type = str(field(row, "docTypeName", "doc_type_name") or "").strip()
    doc_type = {"продажа": "Продажа", "возврат": "Возврат"}.get(
        doc_type.casefold(), doc_type
    )
    values = {}
    for name, aliases in FIELDS.items():
        raw_values = [row[key] for key in dict.fromkeys(aliases) if key in row and row[key] not in (None, "")]
        if not raw_values:
            values[name] = None
            continue
        try:
            amounts = [Decimal(str(raw_value)) for raw_value in raw_values]
            if any(not amount.is_finite() or abs(amount) > Decimal("99999999999999.99") for amount in amounts):
                raise ValueError()
            if len(set(amounts)) != 1:
                raise ValidationError(f"Противоречащие друг другу aliases {name} в строке {external_id}; уточните сопоставление колонок.")
            amount = amounts[0]
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ValidationError(
                f"Некорректная сумма {aliases[0]} в строке {external_id}."
            ) from exc
        if name in ("sale_payout", "retail_amount") and doc_type == "Возврат":
            amount = -abs(amount)
        values[name] = str(amount)
    values["document_type"] = doc_type
    return {
        "external_id": external_id,
        "article_number": article,
        "operation_date": day,
        "operation_name": str(
            field(row, "sellerOperName", "supplier_oper_name") or doc_type
        ).strip()[:255],
        "raw": row,
        "values": values,
    }


def import_report(token, user, rows, *, filename="", corrections=None, reason=""):
    if corrections is not None and not isinstance(corrections, dict):
        raise ValidationError("Некорректный список версий корректировки.")
    if reason is not None and not isinstance(reason, str):
        raise ValidationError("Причина корректировки должна быть текстом.")
    reason = (reason or "").strip()
    if not isinstance(rows, list) or not rows or len(rows) > 10000:
        raise ValidationError(
            "Загрузите JSON с 1–10000 строками детализации финансового отчёта WB."
        )
    prepared = [normalize_operation(row) for row in rows]
    if len({row["external_id"] for row in prepared}) != len(prepared):
        raise ValidationError("В файле повторяются номера строк отчёта.")
    canonical = json.dumps(
        rows, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    with transaction.atomic():
        # Serialize overlapping imports for one cabinet without merging unrelated source rows.
        type(token).objects.select_for_update().get(pk=token.pk)
        source, _ = FinancialReportImport.objects.get_or_create(
            token=token,
            content_hash=digest,
            defaults={"uploaded_by": user, "filename": str(filename)[:255]},
        )
        existing = {
            op.external_id: op
            for op in FinancialOperation.objects.filter(
                token=token, external_id__in=[row["external_id"] for row in prepared]
            )
        }
        changed = []
        for row in prepared:
            previous = existing.get(row["external_id"])
            if previous and previous.raw != row["raw"]:
                if (
                    not str(reason).strip()
                    or (corrections or {}).get(row["external_id"]) != previous.revision
                ):
                    raise ValidationError(
                        f"Строка {row['external_id']} отличается. Проверьте актуальную версию и укажите причину корректировки."
                    )
                if not previous.revisions.exists():
                    FinancialOperationRevision.objects.create(
                        operation=previous,
                        revision=previous.revision,
                        source_import=previous.source_import,
                        raw=previous.raw,
                        values=previous.values,
                    )
                for key, value in row.items():
                    setattr(previous, key, value)
                previous.source_import = source
                previous.revision += 1
                previous.save()
                FinancialOperationRevision.objects.create(
                    operation=previous,
                    revision=previous.revision,
                    source_import=source,
                    raw=previous.raw,
                    values=previous.values,
                    reason=str(reason)[:2000],
                    actor=user,
                )
                changed.append(previous.id)
        new_rows = [
            FinancialOperation(token=token, source_import=source, **row)
            for row in prepared
            if row["external_id"] not in existing
        ]
        FinancialOperation.objects.bulk_create(new_rows, batch_size=500)
        FinancialOperationRevision.objects.bulk_create(
            [
                FinancialOperationRevision(
                    operation=operation,
                    revision=1,
                    source_import=source,
                    raw=operation.raw,
                    values=operation.values,
                    actor=user,
                )
                for operation in FinancialOperation.objects.filter(
                    token=token,
                    source_import=source,
                    external_id__in=[row.external_id for row in new_rows],
                )
            ],
            batch_size=500,
        )
    return {
        "import_id": source.id,
        "created": len(new_rows),
        "duplicates": len(prepared) - len(new_rows) - len(changed),
        "corrected": len(changed),
    }


def summarize_operations(operations):
    operations = list(operations)
    totals = {}
    for name in FIELDS:
        values = [operation.values.get(name) for operation in operations]
        totals[name] = (
            sum((Decimal(value) for value in values), Decimal("0"))
            if values and None not in values
            else None
        )
    return {
        "operation_count": len(operations),
        "totals": totals,
        "missing_fields": [name for name, value in totals.items() if value is None],
        "unallocated_operations": sum(not op.article_number for op in operations),
        "data_quality": "reported",
        "profit": None,
        "profit_basis": "requires_reconciliation",
    }
