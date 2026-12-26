"""Explain every known difference; never spread cabinet fees over SKUs silently."""

from decimal import Decimal

from django.utils.dateparse import parse_date

from statistics_app.models import Statics
from .calculations import aggregate_economics
from .financial_reports import summarize_operations
from .models import FinancialOperation, FinancialReconciliation
from .services import CostResolver, economics_for_stat


REPORT_KEYS = {
    "sale_payout": "forPaySum",
    "retail_amount": "retailAmountSum",
    "delivery": "deliveryServiceSum",
    "storage": "paidStorageSum",
    "penalties": "penaltySum",
    "acceptance": "paidAcceptanceSum",
    "deductions": "deductionSum",
    "additional_payment": "additionalPaymentSum",
}


def complete_sum(values):
    values = list(values)
    return (
        sum(values, Decimal("0"))
        if values and all(value is not None for value in values)
        else None
    )


def reconcile(token, operations, date_from, date_to):
    totals = summarize_operations(operations)["totals"]
    signs = {
        key: (1 if key in ("sale_payout", "additional_payment") else -1)
        for key in totals
        if key != "retail_amount"
    }
    settlement = complete_sum(
        totals[key] * sign if totals[key] is not None else None
        for key, sign in signs.items()
    )
    resolver = CostResolver([token])
    links = []
    # The return refers to an original unit, not the cost version on its return day.
    prior_sales = {}
    for sale in FinancialOperation.objects.filter(
        token=token, operation_date__lte=date_to
    ).order_by("operation_date", "id"):
        unit_id = sale.raw.get("shkId") or sale.raw.get("shk_id")
        if (
            unit_id
            and sale.values.get("document_type") == "Продажа"
            and sale.operation_name.lower() == "продажа"
        ):
            prior_sales.setdefault((sale.article_number, str(unit_id)), []).append(sale)
    for op in operations:
        if op.operation_name.lower() not in ("продажа", "возврат"):
            if any(
                op.values.get(key) is not None and Decimal(op.values[key]) != 0
                for key in ("sale_payout", "retail_amount")
            ):
                links.append(
                    {
                        "id": op.external_id,
                        "article": op.article_number,
                        "cost_date": None,
                        "cost_id": None,
                        "cost_version": None,
                        "original_operation": None,
                        "quantity": None,
                        "cogs": None,
                        "tax_estimate": None,
                        "issues": ["sale_operation_unclassified"],
                    }
                )
            continue
        returned = op.operation_name.lower() == "возврат"
        issues = []
        original = None
        raw_day = (
            op.raw.get("originalSaleDate")
            if returned
            else (op.raw.get("saleDt") or op.raw.get("sale_dt"))
        )
        day = parse_date(str(raw_day or "")[:10])
        if returned and day is None:
            unit_id = op.raw.get("shkId") or op.raw.get("shk_id")
            candidates = [
                sale
                for sale in prior_sales.get((op.article_number, str(unit_id)), [])
                if sale.operation_date <= op.operation_date
            ]
            if len(candidates) == 1:
                original = candidates[0]
                day = parse_date(
                    str(
                        original.raw.get("saleDt")
                        or original.raw.get("sale_dt")
                        or original.operation_date
                    )[:10]
                )
            else:
                issues.append("original_sale_unknown")
        if not returned and day is None:
            day = op.operation_date
            issues.append("cost_date_uses_report_date")
        cost = (
            resolver.get(token.id, op.article_number, day)
            if day and op.article_number
            else None
        )
        if cost is None:
            issues.append("historical_cost_missing")
        try:
            units = Decimal(str(op.raw.get("quantity")))
            if (
                not units.is_finite()
                or units < 0
                or units != units.to_integral_value()
                or units > 100000000
            ):
                raise ValueError()
        except (ValueError, ArithmeticError):
            units = None
            issues.append("quantity_missing")
        cogs = (
            (-cost.cost_price if returned else cost.direct_unit_cost) * units
            if cost and units is not None
            else None
        )
        if returned and op.raw.get("returnRestocked") is not True:
            cogs = None
            issues.append("return_inventory_recovery_unconfirmed")
        retail = op.values.get("retail_amount")
        tax = (
            Decimal(retail) * cost.tax_rate / 100
            if retail is not None and cost
            else None
        )
        links.append(
            {
                "id": op.external_id,
                "article": op.article_number,
                "cost_date": day,
                "cost_id": cost.id if cost else None,
                "cost_version": cost.updated_at if cost else None,
                "original_operation": original.external_id if original else None,
                "quantity": units,
                "cogs": cogs,
                "tax_estimate": tax,
                "issues": issues,
            }
        )
    cogs = complete_sum(row["cogs"] for row in links)
    tax = complete_sum(row["tax_estimate"] for row in links)
    stats = list(Statics.objects.filter(token=token, date__range=(date_from, date_to)))
    estimated = aggregate_economics(economics_for_stat(row, resolver) for row in stats)
    ad = complete_sum(row.adv_expenses for row in stats)
    profit = (
        settlement - cogs - tax - ad
        if all(value is not None for value in (settlement, cogs, tax, ad))
        else None
    )
    saved = FinancialReconciliation.objects.filter(
        token=token, date_from=date_from, date_to=date_to
    ).first()
    expected = saved.report_totals if saved else {}
    differences = [
        {
            "field": key,
            "detail": value,
            "report": Decimal(str(expected[REPORT_KEYS[key]]))
            if expected.get(REPORT_KEYS[key]) is not None
            else None,
            "difference": value - Decimal(str(expected[REPORT_KEYS[key]]))
            if value is not None and expected.get(REPORT_KEYS[key]) is not None
            else None,
        }
        for key, value in totals.items()
    ]
    bank = saved.bank_payment if saved else None
    report_bank = (
        Decimal(str(expected["bankPaymentSum"]))
        if expected.get("bankPaymentSum") is not None
        else None
    )
    bridge = [
        {"reason": "estimated_profit", "amount": estimated.get("profit")},
        {"reason": "reported_profit", "amount": profit},
        {
            "reason": "retail_and_returns",
            "amount": totals["retail_amount"] - estimated["buyouts_sum"]
            if totals["retail_amount"] is not None
            and estimated.get("buyouts_sum") is not None
            else None,
        },
        {
            "reason": "wb_actual_vs_estimated",
            "amount": settlement - totals["retail_amount"] + estimated["wb_expenses"]
            if settlement is not None
            and totals["retail_amount"] is not None
            and estimated.get("wb_expenses") is not None
            else None,
        },
        {
            "reason": "historical_cogs",
            "amount": estimated["cogs"] - cogs
            if cogs is not None and estimated.get("cogs") is not None
            else None,
        },
        {
            "reason": "tax_basis",
            "amount": estimated["tax"] - tax
            if tax is not None and estimated.get("tax") is not None
            else None,
        },
        {
            "reason": "ad_cost",
            "amount": estimated["ad_cost"] - ad
            if ad is not None and estimated.get("ad_cost") is not None
            else None,
        },
    ]
    explained = complete_sum(row["amount"] for row in bridge[2:])
    delta = (
        profit - estimated["profit"]
        if profit is not None and estimated.get("profit") is not None
        else None
    )
    products = []
    for article in sorted(
        {op.article_number for op in operations if op.article_number}
    ):
        product_ops = [op for op in operations if op.article_number == article]
        product_links = [link for link in links if link["article"] == article]
        product_stats = [row for row in stats if str(row.article_number_WB) == article]
        product_totals = summarize_operations(product_ops)["totals"]
        product_settlement = complete_sum(
            product_totals[key] * sign if product_totals[key] is not None else None
            for key, sign in signs.items()
        )
        product_cogs = complete_sum(link["cogs"] for link in product_links)
        product_tax = complete_sum(link["tax_estimate"] for link in product_links)
        product_ad = complete_sum(row.adv_expenses for row in product_stats)
        product_estimate = aggregate_economics(
            economics_for_stat(row, resolver) for row in product_stats
        ).get("profit")
        product_profit = (
            product_settlement - product_cogs - product_tax - product_ad
            if all(
                value is not None
                for value in (product_settlement, product_cogs, product_tax, product_ad)
            )
            else None
        )
        products.append(
            {
                "article": article,
                "settlement": product_settlement,
                "cogs": product_cogs,
                "tax_estimate": product_tax,
                "ad_cost": product_ad,
                "profit_before_unallocated_cabinet_fees": product_profit,
                "estimated_profit": product_estimate,
                "difference": product_profit - product_estimate
                if product_profit is not None and product_estimate is not None
                else None,
            }
        )
    return {
        "products": products,
        "settlement_from_details": settlement,
        "profit": profit,
        "profit_basis": "reported_settlement_minus_historical_cost_tax_estimate_and_stat_ads",
        "cogs": cogs,
        "tax_estimate": tax,
        "ad_cost": ad,
        "cost_links": links,
        "report_differences": differences,
        "bank_payment": bank,
        "report_bank_payment": report_bank,
        "bank_vs_report": bank - report_bank
        if bank is not None and report_bank is not None
        else None,
        "unexplained_settlement": report_bank - settlement
        if report_bank is not None and settlement is not None
        else None,
        "bank_vs_details": bank - settlement
        if bank is not None and settlement is not None
        else None,
        "profit_difference": delta,
        "profit_bridge": bridge,
        "unexplained_profit": delta - explained
        if delta is not None and explained is not None
        else None,
        "revision": saved.revision if saved else 0,
        "reference": saved.reference if saved else "",
        "bank_date": saved.bank_date if saved else None,
        "report_totals": expected,
        "unallocated": summarize_operations(
            [op for op in operations if not op.article_number]
        ),
        "tax_basis": "retailAmount × historical tax_rate; requires seller tax reconciliation",
    }
