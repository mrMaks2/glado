"""Deterministic fixtures, dated relative to the simulated business day."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def initial_state(today=None):
    try:
        business_zone = ZoneInfo("Europe/Moscow")
    except ZoneInfoNotFoundError:
        # Minimal standalone containers may omit the system timezone database.
        business_zone = timezone(timedelta(hours=3))
    today = today or datetime.now(business_zone).date()
    cabinets = {}
    for seller, articles in (("9001", [101, 102]), ("9002", [201, 202])):
        products = []
        for index, article in enumerate(articles):
            products.append({
                "nmID": article, "imtID": article + 10000, "nmUUID": f"mock-{article}",
                "subjectID": 69, "subjectName": "Футболки", "vendorCode": f"SIM-{article}",
                "title": f"Футболка GlaDO {article}", "brand": "GlaDO Test",
                "description": "Хлопковая футболка для проверки карточек и поиска",
                "dimensions": {"length": 20, "width": 15, "height": 2, "weightBrutto": 0.2},
                "characteristics": [{"id": 1, "name": "Цвет", "value": ["белый"]}],
                "photos": [], "video": "", "tags": [],
                "sizes": [{"chrtID": article * 10 + i, "techSize": size, "wbSize": size,
                           "skus": [f"290000{article}{i}"]} for i, size in enumerate(["S", "M"])],
                "createdAt": "2026-01-01T00:00:00Z", "updatedAt": today.isoformat() + "T00:00:00Z",
                "price": 1000 + index * 500, "discount": 10, "stock": 120 - index * 110,
            })
        campaign = int(seller) + 1000
        cabinets[seller] = {
            "products": products,
            "adverts": [{"id": campaign, "status": 9, "bid_type": "manual",
                         "settings": {"name": f"Тестовая кампания {seller}", "payment_type": "cpm",
                                      "placements": {"search": True, "recommendations": True}},
                         "nm_settings": [{"nm_id": a, "bids_kopecks": {"search": 30000, "recommendations": 30000},
                                          "subject": {"id": 69, "name": "Футболки"}} for a in articles]}],
            "feedbacks": [{"id": f"feedback-{a}", "productValuation": 5,
                           "text": "Отличная футболка", "createdDate": today.isoformat() + "T08:00:00Z",
                           "answer": None, "productDetails": {"nmId": a, "productName": f"Футболка {a}",
                           "supplierArticle": f"SIM-{a}"}} for a in articles],
            "uploads": [], "reports": {}, "html_mode": "normal",
        }
    return {"schema_version": 1, "today": today.isoformat(), "cabinets": cabinets,
            "faults": [], "journal": [], "upload_mode": "applied"}


def days(state, start=None, end=None):
    today = date.fromisoformat(state["today"])
    first = date.fromisoformat(str(start or today - timedelta(days=30))[:10])
    last = date.fromisoformat(str(end or today - timedelta(days=1))[:10])
    if last < first or (last - first).days > 366:
        raise ValueError("Date range must contain at most 367 days")
    return [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]


def finance_rows(state, cabinet):
    day = (date.fromisoformat(state["today"]) - timedelta(days=1)).isoformat()
    article = cabinet["products"][0]["nmID"]
    return [{"rrdId": "900000000000001", "rrDate": day, "saleDt": day,
             "nmId": article, "docTypeName": "Продажа", "sellerOperName": "Продажа",
             "quantity": 1, "retailAmount": 900, "forPay": 720,
             "deliveryService": 20, "storageFee": 0, "deduction": 0, "penalty": 0,
             "paidAcceptance": 0, "additionalPayment": 0, "shkId": str(article * 100 + 1)}]
