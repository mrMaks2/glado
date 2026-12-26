"""An opt-in deterministic store. Keep daily metrics identical across API endpoints and SQLite."""
from datetime import date, timedelta
from typing import NamedTuple

COUNT = 1500
DAYS = 365
CAMPAIGNS = 30
DEPOTS = ("Коледино", "Казань", "Электросталь", "Краснодар")
TITLES = ("Футболка оверсайз", "Пижама с шортами", "Худи унисекс", "Спортивные брюки",
          "Свитшот с принтом", "Рубашка из льна", "Лёгкая куртка", "Топ в рубчик")
COLORS = ("молочный", "графит", "сапфир", "мята", "лаванда", "песочный", "кофе")
REVIEWS = ("Пришёл другой размер.", "Не подошла посадка, оформила возврат.", "Цвет светлее, чем на фото.",
           "Размер подошёл, упаковка немного помята.", "Хорошее качество, после стирки форма сохранилась.")
BASE = 310000


def populate_state(state):
    day = date.fromisoformat(state["today"])
    store = state["cabinets"]["9001"]
    template = store["products"][0]
    products, campaigns, reviews = [], [], []
    for i in range(COUNT):
        nm = BASE + i
        price = 800 + (i * 13 % 44) * 100
        discount = 5 * (1 + i % 5)
        title = f"{TITLES[i % len(TITLES)]} · {COLORS[i % len(COLORS)]} №{i + 1}"
        p = dict(template, nmID=nm, imtID=nm + 10000, nmUUID=f"sim-{nm}", title=title,
                 vendorCode=f"V-{nm}", brand="VERA", subjectName=TITLES[i % len(TITLES)],
                 description=title + ". Коллекция VERA.", characteristics=[], photos=[], tags=[],
                 createdAt=(day - timedelta(days=DAYS)).isoformat() + "T00:00:00Z",
                 price=price, discount=discount, base_price=price, base_discount=discount,
                 stock=0 if i % 59 == 11 else 4 + (i * 17 + 50) % 310,
                 sizes=[{"chrtID": nm * 10 + k, "techSize": size, "wbSize": size,
                         "skus": [f"290000{nm}{k}"]} for k, size in enumerate(("S", "M"))])
        products.append(p)
        if i < CAMPAIGNS:
            campaigns.append({"id": 10001 + i, "status": 9, "bid_type": "manual",
                              "settings": {"name": f"VERA · Группа {i + 1:02d}", "payment_type": "cpm",
                                           "placements": {"search": True, "recommendations": True}}, "nm_settings": []})
        if i < 300:
            campaigns[i % CAMPAIGNS]["nm_settings"].append({
                "nm_id": nm, "bids_kopecks": {"search": 30000, "recommendations": 30000},
                "subject": {"id": 69, "name": p["subjectName"]}})
        for j in range(3):
            rating = (5, 4, 5, 3, 5, 1, 4, 2, 5)[(i + j * 2) % 9]
            reviews.append({"id": f"sim-{nm}-{j}", "productValuation": rating, "text": REVIEWS[rating - 1],
                            "createdDate": (day - timedelta(days=1 + (i + j * 27) % 90)).isoformat() + "T12:00:00Z",
                            "answer": {"text": "Спасибо за отзыв!", "state": "wbRu"} if j == 2 and rating == 5 else None,
                            "productDetails": {"nmId": nm, "productName": title, "supplierArticle": p["vendorCode"]}})
    store.update(products=products, adverts=campaigns,
                 feedbacks=sorted(reviews, key=lambda x: x["createdDate"], reverse=True), scale=True)
    state["cabinets"] = {"9001": store}
    return state


class Daily(NamedTuple):
    price: int
    discount: int
    final: int
    opens: int
    carts: int
    orders: int
    canceled: int
    returns: int
    sold: int
    views: int
    clicks: int
    ad_carts: int
    ad_orders: int
    spend: int


def daily(product, day):
    i = product["nmID"] - BASE
    ordinal = day.toordinal()
    wave = (ordinal * 37 + i * 19 + (ordinal * i) % 79) % 101
    holiday = day.month in (11, 12) or day.month == 3 and day.day <= 8
    promo = (ordinal + i * 3) % 28 < 4
    price = product["base_price"] + 100 * ((day.month + i) % 3 - 1)
    discount = product["base_discount"] + 10 * promo
    final = price * (100 - discount) // 100
    opens = (12 + wave + (i % 7) * 3) * (1 + int(holiday)) + 45 * promo + 12 * (day.weekday() >= 5)
    carts = opens * (7 + i % 12) // 100
    orders = carts * (12 + wave % 19) // 100 if wave and (ordinal + i) % 53 else 0
    canceled = int(orders > 0 and wave % 9 == 0)
    returns = int(orders > canceled and (wave + i) % 13 == 0)
    clicks = opens // 3 if i < 300 else 0
    views = clicks * (18 + i % 11)
    ad_orders = orders // 2 if clicks else 0
    return Daily(price, discount, final, opens, carts, orders, canceled, returns, orders - canceled - returns,
                 views, clicks, carts // 2 if clicks else 0, ad_orders, views * 3 // 10)


def distribution(units, index):
    # Rotate the main warehouse, retaining the exact per-size subtotal.
    amounts = (units // 2, units // 4, units // 8)
    return [{"warehouseName": DEPOTS[(index + n) % len(DEPOTS)], "quantity": qty}
            for n, qty in enumerate((*amounts, units - sum(amounts)))]


def events(products, dates, sales, since=""):
    # WB limits the feed. A time cursor lets the client request the next page.
    result = []
    for value in dates:
        day = date.fromisoformat(value)
        for p in products:
            f = daily(p, day)
            nm = p["nmID"]
            for i in range(f.orders):
                cancel = i < f.canceled
                if sales and cancel:
                    continue
                size = p["sizes"][i % 2]
                stamp = (day.isoformat() + "T" + f"{8 + (nm - BASE) // 100:02d}:{(nm % 100) // 2:02d}:{(nm % 2)*30+i:02d}")
                if stamp <= since:
                    continue
                if len(result) >= (79999 if sales else 80000):
                    return result
                ref = f"{nm}-{value}-{i}"
                row = {"nmId": nm, "date": stamp, "lastChangeDate": stamp, "supplierArticle": p["vendorCode"],
                       "barcode": size["skus"][0], "techSize": size["techSize"], "warehouseName": DEPOTS[nm % 4],
                       "regionName": "Москва", "oblastOkrugName": "Центральный", "totalPrice": f.price,
                       "discountPercent": f.discount, "spp": 0, "priceWithDisc": f.final, "finishedPrice": f.final,
                       "forPay": round(f.final * .8, 2), "isCancel": cancel, "srid": ref, "gNumber": ref}
                if sales:
                    row["saleID"] = "S" + ref
                    row["isRealization"] = i < f.orders - f.returns
                result.append(row)
                if sales and i >= f.orders - f.returns:
                    result.append(dict(row, saleID="R" + ref, forPay=-row["forPay"],
                                       priceWithDisc=-f.final, finishedPrice=-f.final))
    return result


def campaign_report(products, campaigns, dates):
    index = {p["nmID"]: p for p in products}
    for campaign in campaigns:
        result = {"advertId": campaign["id"], "days": [], "views": 0, "clicks": 0, "orders": 0, "sum": 0}
        for value in dates:
            day = date.fromisoformat(value)
            rows = []
            for entry in campaign["nm_settings"]:
                nm = entry["nm_id"]
                p = index[nm]
                f = daily(p, day)
                row = {"nmId": nm, "name": p["title"], "views": f.views, "clicks": f.clicks, "atbs": f.ad_carts,
                       "orders": f.ad_orders, "shks": f.ad_orders, "sum": f.spend, "sum_price": f.ad_orders * f.final}
                for key in ("views", "clicks", "orders", "sum"):
                    result[key] += row[key]
                rows.append(row)
            result["days"].append({"date": value + "T00:00:00Z", "apps": [{"appType": 1, "nms": rows}]})
        yield result
