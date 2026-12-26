"""Create only the known GlaDO fixtures, then verify them via independent WB reads."""
from dataclasses import dataclass
import time

from .client import SandboxError


@dataclass(frozen=True)
class Sample:
    code: str
    title: str
    price: int
    discount: int
    reviews: tuple


SAMPLES = (
    Sample("GLADO-SB-A5-01", "Блокнот А5 в клетку на пружине", 600, 10, (
        "Удобно вести записи на занятиях, листы плотные.",
        "Пружина не мешает писать. Хотелось бы больше страниц.",
    )),
    Sample("GLADO-SB-A5-02", "Блокнот для эскизов с чистыми листами", 900, 20, (
        "Для карандашных набросков бумага подошла отлично.",
        "Маркер немного просвечивает с обратной стороны.",
    )),
    Sample("GLADO-SB-A5-03", "Блокнот для планирования в точку", 1200, 15, (
        "Удобная разметка для недельного плана.",
        "Обложка плотная, но один угол приехал помятым.",
    )),
)
BRAND = "GlaDO Studio"


def _list(data, key):
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise SandboxError(f"В ответе WB нет ожидаемого списка {key}.")
    return data[key]


def catalog(client):
    result = {}
    cursor = {"limit": 100}
    specs = {s.code: s for s in SAMPLES}
    for _ in range(20):
        data = client.call("cards", body={"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}})
        rows = _list(data, "cards")
        for card in rows:
            code = card.get("vendorCode")
            if code not in specs:
                continue
            if (code in result or card.get("brand") != BRAND or card.get("title") != specs[code].title
                    or type(card.get("nmID")) is not int or card["nmID"] <= 0):
                raise SandboxError(f"Конфликт учебного артикула {code}. Проверьте карточку в песочнице.")
            result[code] = card["nmID"]
        if len(rows) < 100:
            if len(set(result.values())) != len(result):
                raise SandboxError("Получены повторяющиеся артикулы WB.")
            return result
        marker = data.get("cursor") or {}
        if not marker.get("nmID") or not marker.get("updatedAt"):
            break
        cursor = {"limit": 100, "updatedAt": marker["updatedAt"], "nmID": marker["nmID"]}
    raise SandboxError("Не удалось прочитать весь каталог. Создание остановлено.")


def reviews(client):
    result = {}
    for answered in ("false", "true"):
        for offset in range(0, 10000, 1000):
            data = client.call("reviews", params={"take": 1000, "skip": offset, "isAnswered": answered})
            items = _list(data.get("data"), "feedbacks")
            for row in items:
                nm = (row.get("productDetails") or {}).get("nmId")
                if nm and row.get("text"):
                    result.setdefault(int(nm), {})[row["text"]] = {
                        "text": row["text"], "rating": row.get("productValuation"), "answered": answered == "true"
                    }
            if len(items) < 1000:
                break
        else:
            raise SandboxError("Слишком много отзывов для проверки повторов.")
    return result


def pricing(client):
    prices = {}
    for offset in range(0, 3000, 1000):
        response = client.call("prices", params={"limit": 1000, "offset": offset})
        goods = _list(response.get("data"), "listGoods")
        for row in goods:
            size = (row.get("sizes") or [{}])[0]
            prices[row["nmID"]] = (size.get("price"), row.get("discount"), size.get("discountedPrice"))
        if len(goods) < 1000:
            return prices
    raise SandboxError("Не удалось проверить все цены.")


def snapshot(client):
    cards = catalog(client)
    rates = pricing(client)
    notes = reviews(client)
    result = []
    for spec in SAMPLES:
        nm = cards.get(spec.code)
        price, discount, final = rates.get(nm, (None, None, None))
        texts = notes.get(nm, {})
        result.append({
            "code": spec.code, "article": nm, "title": spec.title,
            "price": price, "discount": discount, "final": final,
            "reviews": [texts[t] for t in spec.reviews if t in texts],
        })
    return result


def _create(client, missing):
    limits = client.call("limits").get("data") or {}
    if (limits.get("freeLimits") or 0) < len(missing):
        raise SandboxError("В песочнице недостаточно бесплатных мест для карточек.")
    codes = _list(client.call("barcodes", body={"count": len(missing)}), "data")
    if len(codes) != len(missing) or len(set(codes)) != len(codes):
        raise SandboxError("Не удалось получить уникальные штрихкоды.")
    payload = []
    for item, code in zip(missing, codes):
        payload.append({"subjectID": 661, "variants": [{
            "vendorCode": item.code, "title": item.title, "brand": BRAND,
            "description": item.title + ". Формат А5, 80 листов. Учебная карточка GlaDO для песочницы WB.",
            "dimensions": {"length": 22, "width": 16, "height": 2, "weightBrutto": 0.28},
            "sizes": [{"techSize": "0", "price": item.price, "skus": [code]}],
        }]})
    client.call("create", body=payload)


def populate(client):
    cards = catalog(client)
    missing = [s for s in SAMPLES if s.code not in cards]
    if missing:
        _create(client, missing)
        for _ in range(4):
            cards = catalog(client)
            if len(cards) == len(SAMPLES):
                break
        else:
            raise SandboxError("WB ещё не подтвердил все учебные карточки. Обновите список перед повтором.")
    prices = pricing(client)
    changes = []
    for item in SAMPLES:
        nm = cards[item.code]
        current = prices.get(nm)
        if current and current[:2] == (item.price, item.discount):
            continue
        if current and current[:2] != (item.price, 0) and item not in missing:
            continue  # Preserve manual repricer experiments.
        changes.append({"nmID": nm, "price": item.price, "discount": item.discount})
    if changes:
        client.call("set_prices", body={"data": changes})
    seen = reviews(client)
    batch = []
    for item in SAMPLES:
        nm = cards[item.code]
        texts = [t for t in item.reviews if t not in seen.get(nm, {})]
        if texts:
            batch.append({"nmId": nm, "texts": texts})
    if batch:
        client.call("make_reviews", body={"feedbacks": batch})
    for _ in range(3):
        result = snapshot(client)
        if all(r["article"] and r["final"] and len(r["reviews"]) == 2 for r in result) and all(
            any(r["article"] == c["nmID"] and r["price"] == c["price"] and r["discount"] == c["discount"]
                for r in result) for c in changes
        ):
            return result
        time.sleep(2)
    raise SandboxError("Часть данных ещё не подтверждена WB. Обновите данные без повторной отправки.")
