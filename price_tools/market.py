"""Comparable storefront measurements, independent of the browser implementation."""
import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal as D, InvalidOperation, ROUND_HALF_UP
from statistics import median

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from common.wb_dom_access import parse_wb_dom_prices, WBDOMParserError

STRATEGIES = {"wallet", "competitors"}
INTERVALS = (0, 1, 6, 12, 24)
MAX_AGE = timedelta(minutes=10)
WALLET_LABEL = re.compile(r"\bс\s+wb\s*кошельком\b", re.I)


def number(value, title):
    try:
        v = D(str(value))
        if v.is_finite() and 0 <= v < 10**10 and v.quantize(D(".01")) == v:
            return v
    except (InvalidOperation, ValueError):
        pass
    raise ValidationError(f"{title} — укажите неотрицательное число с точностью до копейки")


def normalize(strategy, data, *, article, own_seller, step, floor, ceiling, enabled):
    if strategy not in STRATEGIES:
        return {}
    if not isinstance(data, dict):
        raise ValidationError("Неверные параметры витрины")
    if enabled and (floor < 1 or ceiling < floor):
        raise ValidationError(f"Артикул {article} — задайте обе границы цены продавца от 1 ₽")
    out = {"tolerance": float(number(data.get("tolerance", 1), "Допуск"))}
    if strategy == "wallet":
        target = number(data.get("target", 0), "Цена с WB Кошельком")
        if enabled and target < 1:
            raise ValidationError(f"Артикул {article} — укажите целевую цену с WB Кошельком")
        return {**out, "target": float(target)}

    for key, choices in (("benchmark", ("min", "median", "max")),
                         ("position", ("match", "below", "above")), ("unit", ("rub", "percent"))):
        out[key] = data.get(key, choices[0])
        if out[key] not in choices:
            raise ValidationError(f"Артикул {article} — проверьте параметры сравнения")
    if out["position"] != "match" and out["unit"] == "percent" and step >= 100:
        raise ValidationError("Шаг относительно конкурента должен быть меньше 100%")
    peers = data.get("competitors", [])
    if not isinstance(peers, list) or len(peers) > 10 or (enabled and not peers):
        raise ValidationError(f"Артикул {article} — выберите от 1 до 10 товаров конкурентов")
    seen = set()
    out["competitors"] = []
    for peer in peers:
        if not isinstance(peer, dict):
            raise ValidationError("Проверьте список конкурентов")
        seller, sku = (str(peer.get(field) or "").strip() for field in ("seller_id", "article_id"))
        if not all(re.fullmatch(r"[1-9][0-9]{0,18}", x) for x in (seller, sku)):
            raise ValidationError("Для каждого конкурента нужны числовые ID продавца и артикул WB")
        if seller == str(own_seller) or sku == str(article) or sku in seen:
            raise ValidationError(f"Артикул {article} — исключите свой магазин, свой товар и повторы")
        seen.add(sku)
        out["competitors"].append({"seller_id": seller, "article_id": sku})
    return out


def quote(row, observed_at):
    """Use only the displayed amount with an explicit wallet label. Never store card text."""
    row = row or {}
    text = " ".join(str(row.get("price_text") or "").split())
    label = WALLET_LABEL.search(text)
    amount = row.get("discounted_price")
    if not amount or not label:
        return None
    # In a card the visible amount precedes the crossed-out price. Reject mismatches.
    match = re.search(r"(\d[\d ]*)\s*₽", text[:label.start()])
    if not match or int(match[1].replace(" ", "")) != amount or amount <= 0:
        return None
    return {"price": float(amount), "observed_at": observed_at}


def collect(token, seller, rules, rows):
    """A single pass for each distinct seller, even across many configured articles."""
    from accounts.usage import public_data_authorized

    by_sku = {str(r["article"]): r for r in rows}
    wanted = defaultdict(set)
    own = str(seller or "")
    eligible = []
    for item in rules:
        row = by_sku.setdefault(item.article_id, {"article": item.article_id})
        row["market"] = {"seller_id": own, "wallet": None, "peers": [], "error": ""}
        if not row.get("seller_price_verified"):
            continue
        eligible.append(item)
        wanted[own].add(item.article_id)
        for peer in item.market.get("competitors", []):
            wanted[peer["seller_id"]].add(peer["article_id"])
    if not eligible:
        return list(by_sku.values())
    error = ""
    if not public_data_authorized():
        error = "Проверка витрины недоступна"
    elif not own.isascii() or not own.isdigit() or own.startswith("0"):
        error = "Не определён числовой ID продавца WB"
    found = {}
    if not error:
        for seller_id, ids in wanted.items():
            if seller_id != own:
                # Do not spend a visit on references whose own item has no wallet quote.
                ids = {p["article_id"] for r in eligible if (own, r.article_id) in found
                       for p in r.market.get("competitors", []) if p["seller_id"] == seller_id}
                if not ids:
                    continue
            try:
                parsed = parse_wb_dom_prices(seller_id=seller_id, article_ids=sorted(ids), billing_token=token)
            except WBDOMParserError as exc:
                error = ("WB ограничил доступ к витрине" if "wb_block_page" in str(exc)
                         else f"Не удалось проверить витрину {seller_id}. Проверьте доступ и лимит проверок")
                break
            observed_at = timezone.now().isoformat()
            for sku in ids:
                value = quote(parsed.get(sku), observed_at)
                if value:
                    found[seller_id, sku] = value
    for item in eligible:
        data = by_sku[item.article_id]["market"]
        data["wallet"] = found.get((own, item.article_id))
        for peer in item.market.get("competitors", []):
            value = found.get((peer["seller_id"], peer["article_id"]))
            data["peers"].append({**peer, **(value or {})})
        if not data["wallet"] or any(not p.get("price") for p in data["peers"]):
            data["error"] = error or "Не найдены все цены с явной отметкой «с WB Кошельком»"
    return list(by_sku.values())


def fresh(value, now):
    try:
        dt = parse_datetime(value or "")
        return dt is not None and timezone.is_aware(dt) and timedelta(0) <= now - dt <= MAX_AGE
    except (TypeError, ValueError):
        return False


def target(row, rule, seller_price):
    """Estimate the seller price at an unchanged WB-to-seller ratio."""
    data = row.get("market") or {}
    own = data.get("wallet") or {}
    peers = data.get("peers") or []
    cfg = rule.market
    metrics = {"strategy": rule.strategy, "storefront": data, "seller_checked_at": row.get("seller_checked_at")}
    if data.get("error"):
        return None, data["error"], metrics
    if not own.get("price"):
        return None, "Нет измерения с WB Кошельком для этого запуска", metrics
    now = timezone.now()
    if not fresh(row.get("seller_checked_at"), now) or not fresh(own.get("observed_at"), now):
        return None, "Цены устарели. Нужна новая проверка", metrics
    wallet = D(str(own["price"]))
    if wallet <= 0 or seller_price <= 0 or wallet > seller_price + 1:
        return None, "Цена витрины не согласуется с ценой продавца", metrics
    if rule.min_price < 1 or rule.max_price < rule.min_price:
        return None, "Задайте границы цены продавца", metrics
    if rule.strategy == "wallet":
        desired = D(str(cfg.get("target", 0)))
        reason = "Удержание цены с WB Кошельком"
    else:
        expected = [(p["seller_id"], p["article_id"]) for p in cfg.get("competitors", [])]
        if (not expected or [(p["seller_id"], p["article_id"]) for p in peers] != expected
                or any(not p.get("price") or not fresh(p.get("observed_at"), now)
                       or p["seller_id"] == data.get("seller_id") for p in peers)):
            return None, "Нет свежих цен всех выбранных конкурентов", metrics
        prices = [D(str(p["price"])) for p in peers]
        reference = {"min": min, "max": max, "median": median}[cfg["benchmark"]](prices)
        shift = rule.price_step if cfg["unit"] == "rub" else reference * rule.price_step / 100
        desired = reference + shift * {"below": -1, "match": 0, "above": 1}[cfg["position"]]
        metrics["benchmark_price"] = float(reference)
        metrics["benchmark"] = cfg["benchmark"]
        reason = {"below": "Ниже ориентира", "above": "Выше ориентира", "match": "На уровне ориентира"}[cfg["position"]]
    desired = desired.quantize(D(".01"), rounding=ROUND_HALF_UP)
    if desired < 1:
        return None, "Целевая цена ниже 1 ₽. Проверьте шаг", metrics
    tolerance = D(str(cfg["tolerance"]))
    metrics.update(wallet_target=float(desired), wallet_tolerance=float(tolerance),
                   wallet_current=float(wallet), wallet_estimate=float(wallet))
    if abs(desired - wallet) <= tolerance and rule.min_price <= seller_price <= rule.max_price:
        return None, "Цена с WB Кошельком в пределах допуска", metrics
    return seller_price * desired / wallet, reason, metrics
