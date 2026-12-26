"""Bounded operator report. These are conservative reservations, not invoices."""
from django.conf import settings
from django.db.models import Count, Sum, F
from django.http import JsonResponse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from common.frontend_api import IsSuperuser, json_safe
from accounts.models import ExternalBudget, ResourceReservation
from payments.models import Payment


@api_view(["GET"])
@permission_classes([IsSuperuser])
def resource_cost_report(request):
    month = timezone.now().date().replace(day=1)
    budget = ExternalBudget.objects.filter(month=month).first()
    rows = list(ResourceReservation.objects.filter(budget_month=month).exclude(state="released")
        .values("owner_id", "resource", "state")
        .annotate(operations=Count("pk"), reserved_cost_kopecks=Sum("cost_kopecks"), elapsed_ms=Sum("elapsed_ms"))
        .order_by("-reserved_cost_kopecks")[:50])
    revenue = Payment.objects.filter(entitlement_applied_at__date__gte=month).values("subscription_plan")
    revenue = list(revenue.annotate(receipts_net_refunds=Sum(F("amount")-F("refunded_amount")), payments=Count("pk")))
    return JsonResponse(json_safe({"month": month,
        "cap_kopecks": settings.EXTERNAL_MONTHLY_BUDGET_KOPECKS,
        "committed_kopecks": budget.committed_kopecks if budget else 0,
        "reserved_kopecks": budget.reserved_kopecks if budget else 0,
        "customers": rows, "cash_receipts_by_plan": revenue,
        "scope": "Резервы публичных проверок и денежные поступления месяца. Не включает прочие расходы, налоги и возвраты прошлых месяцев; это не итоговая прибыль и не счета провайдера."}))
