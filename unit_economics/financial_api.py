from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.db import transaction
from django.utils import timezone
from datetime import timedelta
from decimal import InvalidOperation
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasUnitEconomicsAccess, json_safe, parse_payload
from common.wb_api import get_user_wb_token, parse_date_pair
from workspaces.services import ensure_token_role
from .financial_reports import import_report, summarize_operations, normalize_operation
from .financial_files import read_file, map_rows, suggest_mapping, COLUMNS
from .models import FinancialOperation, FinancialImportPreview, FinancialReconciliation
from .reconciliation import reconcile, REPORT_KEYS
from leftovers.planning import quantity
from workspaces.models import AuditEvent


@api_view(["GET", "POST"])
@permission_classes([HasUnitEconomicsAccess])
def financial_report_api(request):
    data = request.GET if request.method == "GET" else parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
        ensure_token_role(request.user, token, "unit_economics")
        if request.method == "POST":
            action = data.get("action", "import")
            if action in ("preview", "confirm"):
                if data.get("preview_id"):
                    preview = FinancialImportPreview.objects.get(
                        pk=data["preview_id"],
                        token=token,
                        actor=request.user,
                        created_at__gte=timezone.now() - timedelta(hours=24),
                    )
                else:
                    if action == "confirm":
                        raise ValidationError("Сначала проверьте соответствие полей.")
                    upload = request.FILES.get("file")
                    rows = read_file(upload) if upload else data.get("rows")
                    if (
                        not isinstance(rows, list)
                        or not rows
                        or len(rows) > 10000
                        or any(not isinstance(row, dict) for row in rows)
                    ):
                        raise ValidationError("Загрузите 1–10000 строк.")
                    preview = FinancialImportPreview.objects.create(
                        token=token,
                        actor=request.user,
                        filename=upload.name
                        if upload
                        else str(data.get("filename", ""))[:255],
                        rows=rows,
                    )
                mapping = data.get("mapping") or suggest_mapping(preview.rows)
                validation_error = ""
                try:
                    mapped = map_rows(preview.rows, mapping)
                    prepared = [normalize_operation(row) for row in mapped]
                except (
                    ValidationError,
                    ValueError,
                    TypeError,
                    InvalidOperation,
                ) as exc:
                    if action == "confirm":
                        raise
                    mapped, prepared, validation_error = preview.rows, [], str(exc)
                existing = {
                    op.external_id: op
                    for op in FinancialOperation.objects.filter(
                        token=token,
                        external_id__in=[row["external_id"] for row in prepared],
                    )
                }
                conflicts = [
                    {
                        "id": row["external_id"],
                        "revision": existing[row["external_id"]].revision,
                        "before": existing[row["external_id"]].raw,
                        "after": row["raw"],
                    }
                    for row in prepared
                    if row["external_id"] in existing
                    and existing[row["external_id"]].raw != row["raw"]
                ]
                if action == "preview":
                    return JsonResponse(
                        json_safe(
                            {
                                "success": True,
                                "preview_id": preview.id,
                                "columns": list(
                                    dict.fromkeys(
                                        key for row in preview.rows for key in row
                                    )
                                ),
                                "fields": list(COLUMNS),
                                "mapping": mapping,
                                "sample": mapped[:10],
                                "count": len(mapped),
                                "conflicts": conflicts,
                                "validation_error": validation_error,
                            }
                        )
                    )
                result = import_report(
                    token,
                    request.user,
                    mapped,
                    filename=preview.filename,
                    corrections=data.get("corrections"),
                    reason=data.get("reason", ""),
                )
                return JsonResponse({"success": True, **result})
            if action == "reconcile":
                date_from, date_to = parse_date_pair(data, default_days=30)
                incoming = data.get("report_totals") or {}
                if not isinstance(incoming, dict) or set(incoming) - {
                    *REPORT_KEYS.values(),
                    "bankPaymentSum",
                }:
                    raise ValidationError("Некорректные итоги отчёта.")
                totals = {
                    key: str(
                        quantity(
                            value, key, minimum=-99999999999999, maximum=99999999999999
                        )
                    )
                    for key, value in incoming.items()
                    if value not in (None, "")
                }
                bank = (
                    quantity(
                        data["bank_payment"],
                        "bank_payment",
                        minimum=-99999999999999,
                        maximum=99999999999999,
                    )
                    if data.get("bank_payment") not in (None, "")
                    else None
                )
                from django.utils.dateparse import parse_date

                bank_date = (
                    parse_date(str(data.get("bank_date") or ""))
                    if data.get("bank_date")
                    else None
                )
                if bank is not None and bank_date is None:
                    raise ValidationError("Укажите дату банковской выплаты.")
                with transaction.atomic():
                    type(token).objects.select_for_update().get(pk=token.pk)
                    item, created = FinancialReconciliation.objects.get_or_create(
                        token=token, date_from=date_from, date_to=date_to
                    )
                    if not created and data.get("revision") != item.revision:
                        raise ValidationError(
                            "Сверка изменена другим пользователем. Обновите данные."
                        )
                    before = {
                        "totals": item.report_totals,
                        "bank": str(item.bank_payment),
                        "revision": item.revision,
                    }
                    item.report_totals, item.bank_payment, item.bank_date = (
                        totals,
                        bank,
                        bank_date,
                    )
                    item.reference, item.actor = (
                        str(data.get("reference", ""))[:255],
                        request.user,
                    )
                    item.revision += 0 if created else 1
                    item.save()
                    AuditEvent.objects.create(
                        workspace=token.cabinet.workspace,
                        actor=request.user,
                        action="financial_reconciliation",
                        entity_type="financial_reconciliation",
                        entity_id=str(item.id),
                        before=before,
                        after={
                            "totals": totals,
                            "bank": str(bank),
                            "bank_date": str(bank_date),
                            "revision": item.revision,
                        },
                    )
                return JsonResponse({"success": True, "revision": item.revision})
            result = import_report(
                token, request.user, data.get("rows"), filename=data.get("filename", "")
            )
            return JsonResponse({"success": True, **result})
        date_from, date_to = parse_date_pair(data, default_days=30)
        queryset = (
            FinancialOperation.objects.filter(
                token=token, operation_date__range=(date_from, date_to)
            )
            .prefetch_related("revisions")
            .order_by("operation_date", "external_id")
        )
        operations = list(queryset)
        summary = summarize_operations(operations)
        grouped = {}
        for operation in operations:
            grouped.setdefault(operation.article_number, []).append(operation)
        rows = [
            {"article": article, **summarize_operations(group)}
            for article, group in grouped.items()
        ]
        return JsonResponse(
            json_safe(
                {
                    "success": True,
                    "date_from": date_from,
                    "date_to": date_to,
                    "summary": summary,
                    "reconciliation": reconcile(token, operations, date_from, date_to),
                    "rows": rows,
                    "operations": [
                        {
                            "id": op.external_id,
                            "article": op.article_number,
                            "date": op.operation_date,
                            "name": op.operation_name,
                            "values": op.values,
                            "source_import_id": op.source_import_id,
                            "raw": op.raw,
                            "revision": op.revision,
                            "history": [
                                {
                                    "revision": version.revision,
                                    "reason": version.reason,
                                    "source_import_id": version.source_import_id,
                                    "raw": version.raw,
                                    "created_at": version.created_at,
                                }
                                for version in op.revisions.all()
                            ],
                        }
                        for op in operations[:500]
                    ],
                    "operations_truncated": len(operations) > 500,
                }
            )
        )
    except PermissionDenied as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except (
        ValidationError,
        ValueError,
        TypeError,
        InvalidOperation,
        FinancialImportPreview.DoesNotExist,
    ) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
