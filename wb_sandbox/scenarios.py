"""Resumable exercises on GlaDO samples only. No caller-supplied URLs or WB IDs."""
from pathlib import Path
import json
import time

from django.conf import settings
from django.utils import timezone

from .client import SandboxClient, SandboxError
from .seed import SAMPLES, catalog, pricing
from .services import require_sandbox


WAREHOUSE = "GlaDO Studio · FBS"
TARGETS = ("sold", "canceled_by_client", "declined_by_client")


def ensure(ok, message):
    if not ok:
        raise SandboxError(message)


def results_path(token):
    require_sandbox()
    return Path(settings.DATABASES["default"]["NAME"]).parent / f"checks-{token.pk}.json"


def results(token):
    path = results_path(token)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


class Exercises:
    def __init__(self, token, log=print):
        require_sandbox()
        self.token = token
        self.client = SandboxClient(token.wb_api_token)
        self.call = self.client.call
        self.state = results(token)
        self.log = log

    def save(self, **updates):
        self.state.update(updates, checked_at=timezone.now().isoformat())
        path = results_path(self.token)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        self.log(json.dumps(updates, ensure_ascii=False))

    def articles(self):
        items = catalog(self.client)
        ensure(len(items) == len(SAMPLES), "Сначала добавьте примеры.")
        ids = [items[s.code] for s in SAMPLES]
        ensure(self.state.get("articles", ids) == ids, "Состав учебных карточек изменился.")
        if "articles" not in self.state:
            self.save(articles=ids)
        return ids

    def stock(self):
        ids = self.articles()
        cards = self.call("cards", body={"settings": {"cursor": {"limit": 100}, "filter": {"withPhoto": -1}}})
        sizes = {p["nmID"]: p["sizes"][0] for p in cards["cards"] if p["nmID"] in ids and len(p["sizes"]) == 1}
        ensure(len(sizes) == 3, "Нужны три учебные карточки с одним размером.")
        keys = [sizes[n]["chrtID"] for n in ids]
        skus = [sizes[n]["skus"][0] for n in ids]
        stores = self.call("warehouses")
        found = [w for w in stores if w["name"] == WAREHOUSE]
        if not found:
            offices = self.call("offices")
            office = next((o for o in offices if o.get("cargoType") == 1 and o.get("deliveryType") == 1
                           and o["id"] not in {w.get("officeId") for w in stores}), None)
            ensure(office and not self.state.get("warehouse"), "Нет свободного офиса FBS.")
            created = self.call("create_warehouse", body={"officeId": office["id"], "name": WAREHOUSE})
            self.save(warehouse=created["id"])
            found = [w for w in self.call("warehouses") if w["name"] == WAREHOUSE]
        ensure(len(found) == 1 and self.state.get("warehouse") == found[0]["id"], "Проверьте принадлежность склада.")
        warehouse = self.state["warehouse"]

        def read_stock():
            values = self.call("stock", key=warehouse, body={"chrtIds": keys})["stocks"]
            return {r["chrtId"]: r["amount"] for r in values}

        actual = read_stock()
        if "stock" not in self.state:
            target = dict(zip(keys, [24, 36, 48]))
            missing = [{"chrtId": k, "amount": v} for k, v in target.items() if not actual.get(k)]
            if missing:
                self.call("set_stock", key=warehouse, body={"stocks": missing})
                actual = read_stock()
            ensure(all(actual.get(k) == v for k, v in target.items()), "WB ещё не подтвердил остатки.")
        self.save(stock=[actual.get(k, 0) for k in keys])
        return skus

    def statuses(self):
        ids = self.state["orders"]
        items = self.call("order_status", body={"orders": ids})["orders"]
        result = {x["id"]: x for x in items if x["id"] in ids}
        ensure(len(result) == 3, "Нет подтверждённых статусов трёх заказов.")
        self.save(statuses=[result[n]["wbStatus"] for n in ids])
        return [result[n] for n in ids]

    def orders(self):
        skus = self.stock()
        if not self.state.get("orders"):
            if not self.state.get("requested"):
                old = [x["id"] for x in self.call("new_orders")["orders"]]
                self.save(requested=True, previous=old)
                self.call("make_orders", body={"orders": [{"sku": sku, "amount": 1} for sku in skus]})
            items = self.call("new_orders")["orders"]
            fresh = [x for x in items if x["id"] not in self.state["previous"]
                     and x["warehouseId"] == self.state["warehouse"] and x["nmId"] in self.state["articles"]]
            ensure(len(fresh) == 3 and len({x["nmId"] for x in fresh}) == 3,
                   "WB ещё не вернул три новых заказа. Запрос создания не повторён.")
            mapping = {x["nmId"]: x["id"] for x in fresh}
            self.save(orders=[mapping[n] for n in self.state["articles"]])
        statuses = self.statuses()
        orders = self.state["orders"]
        if statuses[2]["wbStatus"] == "waiting":
            self.call("decline", key=orders[2])
            statuses = self.statuses()
        if any(s["supplierStatus"] == "new" for s in statuses[:2]):
            if not self.state.get("supply"):
                self.save(supply=self.call("supply", body={"name": "GlaDO · Проверка FBS"})["id"])
            self.call("add_orders", key=self.state["supply"], body={"orders": orders[:2]})
            statuses = self.statuses()
        if all(s["supplierStatus"] == "confirm" for s in statuses[:2]):
            self.call("dispatch", key=self.state["supply"])
            statuses = self.statuses()
        if all(s["supplierStatus"] == "complete" and s["wbStatus"] == "waiting" for s in statuses[:2]):
            self.call("close", key=self.state["supply"], body={"orderIds": []})
            statuses = self.statuses()
        for index, method in enumerate(("receive", "reject")):
            if statuses[index]["wbStatus"] == "sorted":
                self.call("deliver", key=orders[index])
                statuses = self.statuses()
            if statuses[index]["wbStatus"] == "ready_for_pickup":
                self.call(method, key=orders[index], body={"code": "1234"})
                statuses = self.statuses()
        ensure(tuple(self.state["statuses"]) == TARGETS, "Часть заказов ещё обрабатывается WB.")
        self.stock()

    def price(self):
        from price_tools.services import get_or_create_repricer_rule, run_repricer_rule

        nm = self.articles()[0]
        spec = SAMPLES[0]
        current = pricing(self.client)[nm]
        original = (spec.price, spec.discount)
        if self.state.get("restored") and current[:2] == original:
            return self.log("Цена уже проверена и восстановлена.")
        if "proposed" not in self.state:
            ensure(current[:2] == original, "Сначала проверьте исходную цену примера.")
            rule = get_or_create_repricer_rule(self.token.user, self.token)
            preview = run_repricer_rule(rule, dry_run=True)
            row = next((x for x in preview["decisions"] if str(x["article_id"]) == str(nm)), {})
            ensure(row.get("status") == "preview" and row["discount"] == spec.discount
                   and row["old_base_price"] == spec.price and spec.price < row["new_base_price"] <= spec.price * 1.10,
                   "Для учебного товара нужен предпросмотр повышения до 10% с сохранением скидки.")
            self.save(proposed=int(row["new_base_price"]), initial=spec.price)
        proposal = self.state["proposed"]

        def update(amount):
            self.call("set_prices", body={"data": [{"nmID": nm, "price": amount, "discount": spec.discount}]})

        def wait_price(amount):
            for _ in range(6):
                now = pricing(self.client)[nm]
                if now[:2] == (amount, spec.discount):
                    return now[2]
                ensure(now[:2] in (original, (proposal, spec.discount)), "Цена изменилась вне сценария.")
                time.sleep(2)
            raise SandboxError("Цена ещё не подтверждена. Повторите проверку позже.")

        if current[:2] == original and not self.state.get("price_submitted"):
            update(proposal)
            self.save(price_submitted=True)
        if "changed" not in self.state:
            self.save(changed=wait_price(proposal))
        current = pricing(self.client)[nm]
        if current[:2] == (proposal, spec.discount) and not self.state.get("restore_submitted"):
            update(spec.price)
            self.save(restore_submitted=True)
        self.save(restored=wait_price(spec.price))

    def reply(self):
        from feedback_tools.views import _get_or_create_rule
        from feedback_tools.services import process_rule

        nm = self.articles()[0]
        if not self.state.get("reply_id"):
            preview = process_rule(_get_or_create_rule(self.token.user, self.token.pk), dry_run=True, limit=30)
            rows = {r["feedback_id"]: r for r in preview["items"] if r["status"] == "preview"}
            notes = self.call("reviews", params={"take": 1000, "skip": 0, "isAnswered": "false"})
            note = next((r for r in notes["data"]["feedbacks"] if r["productDetails"]["nmId"] == nm
                         and r["text"] in SAMPLES[0].reviews and r["id"] in rows and not r.get("answer")), None)
            ensure(note, "Нет подходящего учебного отзыва в предпросмотре.")
            text = rows[note["id"]]["response_text"]
            ensure(text == "Здравствуйте! Спасибо за отзыв и высокую оценку. Нам очень приятно, что товар вам понравился!",
                   "Используйте стандартный учебный шаблон.")
            self.call("answer", body={"id": note["id"], "text": text})
            self.save(reply_id=note["id"], reply_text=text)
        for _ in range(4):
            data = self.call("reviews", params={"take": 1000, "skip": 0, "isAnswered": "true"})
            if any(r["id"] == self.state["reply_id"] and (r.get("answer") or {}).get("text") == self.state["reply_text"]
                   for r in data["data"]["feedbacks"]):
                self.save(answered=True)
                return
            time.sleep(2)
        raise SandboxError("WB ещё не подтвердил текст ответа.")

    def advertising(self):
        statuses = {}
        for op in ("ads_ping", "campaigns", "advert_list", "adverts", "ad_balance"):
            try:
                self.call(op)
                statuses[op] = 200
            except SandboxError as exc:
                statuses[op] = str(exc)
        self.save(advertising=statuses)
