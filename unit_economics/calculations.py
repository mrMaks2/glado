"""Shared estimated economics. Missing inputs never become zero expenses."""

from decimal import Decimal


MONEY_FIELDS = (
    "revenue",
    "buyouts_sum",
    "cogs",
    "tax",
    "wb_commission",
    "logistics",
    "storage",
    "penalties",
    "paid_acceptance",
    "wb_expenses",
    "ad_cost",
    "gross_profit",
    "profit",
    "order_profit",
)


def number(value):
    return Decimal(str(value)) if value is not None else None


def unit_profit(price, fixed_cost, tax_rate, commission_rate):
    return price * (Decimal("1") - (tax_rate + commission_rate) / 100) - fixed_cost


def calculate_economics(*, revenue, orders, buyouts_sum, buyouts_num, ad_cost, cost):
    revenue, orders, buyouts_sum, buyouts_num, ad_cost = map(
        number, (revenue, orders, buyouts_sum, buyouts_num, ad_cost)
    )
    direct = cost.direct_unit_cost if cost else None
    wb_unit = cost.wb_unit_cost if cost else None
    cogs = (
        buyouts_num * direct if buyouts_num is not None and direct is not None else None
    )
    tax = (
        buyouts_sum * cost.tax_rate / 100 if buyouts_sum is not None and cost else None
    )
    commission = (
        buyouts_sum * cost.wb_commission_rate / 100
        if buyouts_sum is not None and cost
        else None
    )
    operations = {
        name: buyouts_num * getattr(cost, field)
        if buyouts_num is not None and cost
        else None
        for name, field in (
            ("logistics", "logistics_cost"),
            ("storage", "storage_cost"),
            ("penalties", "penalty_cost"),
            ("paid_acceptance", "paid_acceptance_cost"),
        )
    }
    parts = [commission, *operations.values()]
    wb_expenses = sum(parts, Decimal("0")) if None not in parts else None
    gross = (
        buyouts_sum - cogs - tax - wb_expenses
        if None not in (buyouts_sum, cogs, tax, wb_expenses)
        else None
    )
    profit = gross - ad_cost if gross is not None and ad_cost is not None else None
    order_profit = (
        unit_profit(
            revenue, orders * (direct + wb_unit), cost.tax_rate, cost.wb_commission_rate
        )
        - ad_cost
        if cost and None not in (revenue, orders, ad_cost)
        else None
    )
    missing = [
        key
        for key, value in {
            "cost": cost,
            "buyouts_sum": buyouts_sum,
            "buyouts_num": buyouts_num,
            "ad_cost": ad_cost,
        }.items()
        if value is None
    ]
    return {
        "revenue": revenue,
        "orders": orders,
        "buyouts_sum": buyouts_sum,
        "buyouts_num": buyouts_num,
        "unit_cost": direct,
        "wb_unit_cost": wb_unit,
        "full_unit_cost": direct + wb_unit if cost else None,
        "cogs": cogs,
        "tax": tax,
        "wb_commission": commission,
        **operations,
        "wb_expenses": wb_expenses,
        "ad_cost": ad_cost,
        "gross_profit": gross,
        "profit": profit,
        "order_profit": order_profit,
        "margin": profit / buyouts_sum * 100
        if profit is not None and buyouts_sum not in (None, 0)
        else None,
        "break_even_drr": gross / buyouts_sum * 100
        if gross is not None and buyouts_sum not in (None, 0)
        else None,
        "data_quality": "estimated" if profit is not None else "missing",
        "profit_basis": "buyouts",
        "missing_inputs": missing,
    }


def sum_complete(rows, field):
    values = [row.get(field) for row in rows]
    return sum(values, Decimal("0")) if values and None not in values else None


def aggregate_economics(rows):
    rows = list(rows)
    totals = {field: sum_complete(rows, field) for field in MONEY_FIELDS}
    for field in ("orders", "buyouts_num"):
        totals[field] = sum_complete(rows, field)
    totals["margin"] = (
        totals["profit"] / totals["buyouts_sum"] * 100
        if totals["profit"] is not None and totals["buyouts_sum"] not in (None, 0)
        else None
    )
    totals["break_even_drr"] = (
        totals["gross_profit"] / totals["buyouts_sum"] * 100
        if totals["gross_profit"] is not None and totals["buyouts_sum"] not in (None, 0)
        else None
    )
    totals["data_quality"] = "estimated" if totals["profit"] is not None else "missing"
    totals["profit_basis"] = "buyouts"
    totals["ad_spend_sources"] = sorted({row.get("ad_spend_source", "unspecified") for row in rows})
    totals["ad_spend_verified"] = bool(rows) and all(row.get("ad_spend_source") == "wb_campaign_sku" for row in rows)
    totals["missing_inputs"] = sorted(
        {key for row in rows for key in row.get("missing_inputs", [])}
    )
    return totals
