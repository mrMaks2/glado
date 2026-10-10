"""Deterministic purchase draft; inputs are supplied by the seller, no WB writes."""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR


def quantity(value, name, *, maximum=100000000, minimum=0, integer=False):
    maximum, minimum = Decimal(str(maximum)), Decimal(str(minimum))
    try:
        value = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {name}") from exc
    if (
        not value.is_finite()
        or value < minimum
        or value > maximum
        or (integer and value != value.to_integral_value())
    ):
        raise ValueError(f"Invalid {name}")
    return value


def purchase_line(item, *, as_of):
    article = str(item.get("article") or "").strip()
    if not article:
        raise ValueError("Article is required")
    stock = quantity(item.get("stock"), "stock", integer=True)
    demand = quantity(item.get("daily_demand"), "daily_demand")
    cost = quantity(item.get("purchase_cost"), "purchase_cost", minimum=Decimal("0.01"))
    lead = int(
        quantity(
            item.get("lead_time_days", 14), "lead_time_days", maximum=180, integer=True
        )
    )
    review = int(
        quantity(item.get("review_days", 14), "review_days", maximum=180, integer=True)
    )
    safety = int(
        quantity(item.get("safety_days", 3), "safety_days", maximum=60, integer=True)
    )
    pack = int(quantity(item.get("pack_size", 1), "pack_size", minimum=1, integer=True))
    moq = int(
        quantity(item.get("minimum_order", 1), "minimum_order", minimum=1, integer=True)
    )
    priority = int(
        quantity(item.get("priority", 0), "priority", maximum=100, integer=True)
    )
    horizon = lead + review + safety
    incoming = item.get("incoming") or []
    if not isinstance(incoming, list) or len(incoming) > 100:
        raise ValueError("Invalid incoming deliveries")
    deliveries = []
    for delivery in incoming:
        if not isinstance(delivery, dict):
            raise ValueError("Invalid incoming delivery")
        eta = date.fromisoformat(str(delivery.get("eta") or ""))
        amount = quantity(delivery.get("quantity"), "incoming quantity", integer=True)
        if eta < as_of:
            raise ValueError(
                "Past incoming deliveries must be included in available stock"
            )
        deliveries.append((eta, amount))
    arrivals = sum(
        (
            amount
            for eta, amount in deliveries
            if eta <= as_of + timedelta(days=horizon)
        ),
        Decimal("0"),
    )
    needed = max(Decimal("0"), demand * horizon - stock - arrivals)
    required = (
        int(
            (max(needed, Decimal(moq)) / pack).quantize(
                Decimal("1"), rounding=ROUND_CEILING
            )
        )
        * pack
        if needed > 0
        else 0
    )
    projected_stock = stock
    shortage_date = None
    for offset in range(horizon + 1):
        day = as_of + timedelta(days=offset)
        projected_stock += sum(
            (amount for eta, amount in deliveries if eta == day), Decimal("0")
        )
        if offset < horizon:
            projected_stock -= demand
            if projected_stock < 0 and shortage_date is None:
                shortage_date = day
    return {
        "article": article,
        "variant": str(item.get("variant") or "")[:100],
        "supplier_id": item.get("supplier_id"),
        "payment_date": date.fromisoformat(str(item.get("payment_date") or as_of)),
        "stock": stock,
        "daily_demand": demand,
        "purchase_cost": cost,
        "lead_time_days": lead,
        "horizon_days": horizon,
        "pack_size": pack,
        "minimum_order": moq,
        "incoming_in_horizon": arrivals,
        "required_quantity": required,
        "priority": priority,
        "arrival_date": as_of + timedelta(days=lead),
        "shortage_date": shortage_date,
        "stockout_before_arrival": bool(
            shortage_date and shortage_date < as_of + timedelta(days=lead)
        ),
        "demand_basis": "seller_estimate",
        "destination": str(item.get("destination") or "")[:200],
    }


def build_purchase_plan(items, *, budget=None, as_of=None):
    as_of = as_of or date.today()
    if (
        not isinstance(items, list)
        or not items
        or len(items) > 200
        or any(not isinstance(item, dict) for item in items)
    ):
        raise ValueError("Provide 1 to 200 products")
    if len({(str(item.get("article")), str(item.get("variant") or "")) for item in items}) != len(items):
        raise ValueError("Duplicate products in purchase plan")
    available = (
        quantity(budget, "budget", maximum=Decimal("999999999999.99"))
        if budget not in (None, "")
        else None
    )
    rows = [purchase_line(item, as_of=as_of) for item in items]
    rows.sort(
        key=lambda row: (
            -row["priority"],
            row["shortage_date"] or date.max,
            row["article"],
        )
    )
    total = Decimal("0")
    for row in rows:
        chosen = row["required_quantity"]
        if available is not None:
            affordable_packs = int(
                (
                    max(available - total, Decimal("0"))
                    / (row["purchase_cost"] * row["pack_size"])
                ).quantize(Decimal("1"), rounding=ROUND_FLOOR)
            )
            chosen = min(chosen, affordable_packs * row["pack_size"])
            if chosen < row["minimum_order"]:
                chosen = 0
        row["quantity"] = chosen
        row["amount"] = row["purchase_cost"] * chosen
        row["unfunded_quantity"] = row["required_quantity"] - chosen
        row["status"] = (
            "budget_limited"
            if row["unfunded_quantity"]
            else ("planned" if chosen else "covered")
        )
        total += row["amount"]
    return {
        "as_of": as_of,
        "rows": rows,
        "total_cost": total,
        "budget": available,
        "remaining_budget": available - total if available is not None else None,
        "unfunded_products": sum(row["unfunded_quantity"] > 0 for row in rows),
        "data_quality": "scenario",
        "status": "draft",
    }
