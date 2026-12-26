"""Run with python -m wb_simulator.server; no Django or service credentials needed."""

import argparse
import base64
import copy
import csv
from datetime import date, timedelta
import html
import hashlib
import io
import json
import os
import sqlite3
import struct
import threading
import time
import traceback
import zipfile
import zlib
from uuid import uuid4
from contextlib import closing
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import scale
from .contracts import CONTRACTS, match_contract
from .fixtures import days, finance_rows, initial_state
from .tokens import decode_simulator_token

def _png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def mock_png(reverse=False):
    """Programmatic image fixture meets the project's WB 700x900 requirement."""
    width, height = 700, 900
    shades = [255 - x * 255 // width if reverse else x * 255 // width for x in range(width)]
    row = b"\x00" + b"".join(bytes([shade] * 3) for shade in shades)
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(row * height)) + _png_chunk(b"IEND", b""))


PNG = mock_png()
TEMPLATE = Path(__file__).with_name("templates").joinpath("seller.html")


def fresh_store():
    state = initial_state()
    return scale.populate_state(state) if os.environ.get("WB_SIM_SCALE") == "1" else state


class StateStore:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
                row = db.execute("SELECT value FROM state WHERE id=1").fetchone()
        self.value = json.loads(row[0]) if row else fresh_store()
        if bool(self.value["cabinets"]["9001"].get("scale")) != (os.environ.get("WB_SIM_SCALE") == "1"):
            raise ValueError("Use a separate run directory for the large store")
        if os.environ.get("WB_SIM_SCALE") == "1":
            self.value["today"] = initial_state()["today"]
        self.save()

    def save(self):
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("INSERT OR REPLACE INTO state VALUES (1, ?)",
                           [json.dumps(self.value, ensure_ascii=False)])


def goods(product):
    return {"nmID": product["nmID"], "vendorCode": product["vendorCode"],
            "discount": product["discount"], "currencyIsoCode4217": "RUB", "editableSizePrice": False,
            "sizes": [{"sizeID": s["chrtID"], "techSizeName": s["techSize"], "price": product["price"],
                       "discountedPrice": round(product["price"] * (1 - product["discount"] / 100), 2)}
                      for s in product["sizes"]]}


def apply_upload(cabinet, upload):
    for row in upload["goods"]:
        if upload["mode"] != "applied":
            continue
        product = next(p for p in cabinet["products"] if p["nmID"] == row["nmID"])
        product.update(price=row["price"], discount=row["discount"])
    upload["status"] = {"applied": 3, "rejected": 5, "quarantine": 6, "pending": 1}[upload["mode"]]


def seller_html(cabinet, seller):
    mode = cabinet["html_mode"]
    if mode == "blocked":
        cards, script = "Подтвердите, что вы не робот. captcha", ""
    elif mode == "empty":
        cards, script = "У продавца пока нет товаров", ""
    elif mode == "loading":
        cards, script = "Загружаем товары", ""
    else:
        rows = []
        for p in cabinet["products"]:
            price = round(p["price"] * (1 - p["discount"] / 100))
            rows.append(f'<article class="product-card j-card-item" data-nm-id="{p["nmID"]}">'
                        f'<a class="product-card__name">{html.escape(p["title"])}</a>'
                        f'<p class="product-card__price"><ins class="price__lower-price wallet-price">{price:,} ₽</ins> '
                        f'<del>{p["price"]:,} ₽</del> <span>-{p["discount"]}%</span> с WB Кошельком</p></article>'.replace(",", "\u00a0"))
        cards, script = "".join(rows), ""
        if mode == "delayed":
            script = '<script>setTimeout(()=>{document.getElementById("catalog").innerHTML=' + json.dumps(cards) + ';},250);</script>'
            cards = "Загрузка товаров"
        if mode == "malformed":
            cards = cards.replace("data-nm-id", "data-unknown-id")
    return TEMPLATE.read_text(encoding="utf-8").replace("{{seller}}", html.escape(seller)).replace(
        "{{cards}}", cards).replace("{{script}}", script).encode("utf-8")


def dispatch(state, cabinet, method, path, query, body, headers):
    products = cabinet["products"] if cabinet else [p for c in state["cabinets"].values() for p in c["products"]]
    def q(name, default=""):
        return query.get(name, [default])[0]

    def selected(name="ids"):
        return {x for x in q(name).replace(";", ",").split(",") if x}
    if path == "/api/v1/seller-info":
        seller = next(s for s, c in state["cabinets"].items() if c is cabinet)
        return 200, {"name": f"Тестовый продавец {seller}", "sid": seller, "tradeMark": "GlaDO Test"}
    if path == "/content/v2/get/cards/list":
        settings = body.get("settings", {})
        cursor = settings.get("cursor", {})
        rows = [p for p in products if p["nmID"] > int(cursor.get("nmID") or 0)]
        text = str(settings.get("filter", {}).get("textSearch") or "").lower()
        if text:
            rows = [p for p in rows if text in str(p["nmID"]) or text in p["vendorCode"].lower() or text in p["title"].lower()]
        rows = rows[:max(1, min(int(cursor.get("limit", 100)), 100))]
        return 200, {"cards": rows, "cursor": {"updatedAt": state["today"] + "T00:00:00Z",
                                              "nmID": rows[-1]["nmID"] if rows else 0, "total": len(rows)}}
    if path == "/content/v2/cards/update":
        if not isinstance(body, list) or not body:
            raise ValueError("Expected non-empty card array")
        updates = [(next((p for p in products if p["nmID"] == row.get("nmID")), None), row) for row in body]
        if any(p is None for p, _ in updates):
            raise ValueError("Unknown product in this cabinet")
        for p, row in updates:
            p.update({k: v for k, v in row.items() if k in {"title", "description", "brand", "characteristics", "dimensions", "sizes"}})
        return 200, {"error": False, "errorText": "", "data": {}}
    if path.startswith("/content/v3/media/"):
        article = int(headers.get("X-Nm-Id") or (body.get("nmId", 0) if isinstance(body, dict) else 0))
        p = next((p for p in products if p["nmID"] == article), None)
        if p is None:
            raise ValueError("Unknown media product")
        if path.endswith("/save"):
            media = body.get("data", [])
            videos = [value for value in media if urlsplit(value).path.lower().endswith((".mp4", ".mov"))]
            p["photos"] = [{"big": value, "c516x688": value} for value in media if value not in videos]
            if videos:
                p["video"] = videos[-1]
        else:
            if not isinstance(body, bytes) or b"uploadfile" not in body:
                raise ValueError("Expected multipart uploadfile")
            message = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: " + headers["Content-Type"].encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
            part = next((part for part in message.iter_parts()
                         if part.get_param("name", header="content-disposition") == "uploadfile"), None)
            if part is None:
                raise ValueError("Multipart file is missing")
            content = part.get_payload(decode=True)
            media_type = part.get_content_type()
            extensions = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
                          "image/gif": ".gif", "image/bmp": ".bmp", "video/mp4": ".mp4", "video/quicktime": ".mov"}
            if media_type not in extensions or not content:
                raise ValueError("Unsupported or empty media file")
            asset_path = f"/media/{article}-{hashlib.sha256(content).hexdigest()[:16]}{extensions[media_type]}"
            origin = (os.getenv("WB_SIMULATOR_PUBLIC_URL") or f"http://{headers['Host']}").rstrip("/")
            photo = {"big": origin + asset_path, "c516x688": origin + asset_path}
            number = int(headers.get("X-Photo-Number", 1))
            if not 1 <= number <= 30:
                raise ValueError("Photo number must be 1..30")
            state.setdefault("media", {})[asset_path] = {"data": base64.b64encode(content).decode(), "type": media_type}
            if media_type.startswith("video/"):
                p["video"] = origin + asset_path
            elif number <= len(p["photos"]):
                p["photos"][number - 1] = photo
            else:
                p["photos"].append(photo)
        return 200, {"error": False, "errorText": "", "data": {}}
    if path == "/api/v2/list/goods/filter":
        ids = set((body or {}).get("nmList") or []) if isinstance(body, dict) else set()
        rows = [goods(p) for p in products if not ids or p["nmID"] in ids]
        if q("filterNmID"):
            rows = [row for row in rows if row["nmID"] == int(q("filterNmID"))]
        offset, limit = int(q("offset", 0)), max(1, min(int(q("limit", 1000)), 1000))
        return 200, {"data": {"listGoods": rows[offset:offset + limit]}, "error": False, "errorText": ""}
    if path == "/api/v2/upload/task":
        rows = body.get("data")
        if not isinstance(rows, list) or not rows or len(rows) > 1000:
            raise ValueError("Expected 1..1000 price updates")
        for row in rows:
            if (not any(p["nmID"] == row.get("nmID") for p in products)
                    or type(row.get("price")) is not int or row["price"] <= 0
                    or type(row.get("discount")) is not int or not 0 <= row["discount"] <= 99):
                raise ValueError("Invalid or foreign product price update")
        upload = {"id": len(cabinet["uploads"]) + 1, "goods": copy.deepcopy(rows), "mode": state["upload_mode"]}
        apply_upload(cabinet, upload)
        cabinet["uploads"].append(upload)
        return 200, {"data": {"id": upload["id"], "alreadyExists": False}, "error": False, "errorText": ""}
    if path.startswith("/api/v2/history/"):
        upload = next((u for u in cabinet["uploads"] if u["id"] == int(q("uploadID", q("uploadId", 0)))), None)
        if not upload:
            return 404, {"error": True, "errorText": "Upload not found"}
        if path.endswith("/tasks"):
            return 200, {"data": {"id": upload["id"], "status": upload["status"], "uploadDate": state["today"],
                                  "overAllGoodsNumber": len(upload["goods"]), "successGoodsNumber": len(upload["goods"]) if upload["mode"] == "applied" else 0}}
        rows = [{**r, "errorText": {"rejected": "Invalid price", "quarantine": "Price quarantine"}.get(upload["mode"], ""),
                 "status": upload["mode"]} for r in upload["goods"]]
        return 200, {"data": {"historyGoods": rows, "listGoods": rows}}
    if path == "/adv/v1/promotion/count":
        return 200, {"all": len(cabinet["adverts"]), "adverts": [{"type": 9, "status": a["status"], "count": 1,
                    "advert_list": [{"advertId": a["id"], "changeTime": state["today"]}]} for a in cabinet["adverts"]]}
    if path == "/api/advert/v2/adverts":
        return 200, {"adverts": [a for a in cabinet["adverts"] if not selected() or str(a["id"]) in selected()]}
    if path == "/api/advert/v3/adverts":
        ids = set(str(q('advertIds', '')).split(',')) - {''}
        rows = [a for a in cabinet['adverts'] if not ids or str(a['id']) in ids]
        return 200, {'next': '', 'adverts': [{'advertId': a['id'], 'status': a['status'],
            'settings': {'name': a['settings']['name'], 'paymentType': a['settings']['payment_type'],
                'placements': [key for key, value in a['settings']['placements'].items() if value]},
            'nms': [{'nmId': nm['nm_id'], 'bids': [{'type': key, 'value': value} for key, value in nm['bids_kopecks'].items()]}
                for nm in a['nm_settings']]} for a in rows]}
    if path == "/api/advert/v1/bids/min":
        if not any(a["id"] == body.get("advert_id") for a in cabinet["adverts"]):
            raise ValueError("Unknown campaign")
        return 200, {"bids": [{"nm_id": a, "bids": [{"type": p, "value": 10000} for p in body.get("placement_types", [])]}
                              for a in body.get("nm_ids", [])]}
    if path == "/api/advert/v0/bids/recommendations":
        return 200, {"base": {key: {"bidKopecks": value} for key, value in
                              (("competitiveBid", 25000), ("leadersBid", 35000), ("top2", 40000))}}
    if path == "/api/advert/v1/bids":
        updates = []
        for group in body.get("bids", []):
            campaign = next((a for a in cabinet["adverts"] if a["id"] == group.get("advert_id")), None)
            if campaign is None:
                raise ValueError("Unknown campaign")
            for row in group.get("nm_bids", []):
                nm = next((n for n in campaign["nm_settings"] if n["nm_id"] == row.get("nm_id")), None)
                placement = "recommendations" if row.get("placement") == "recommendation" else row.get("placement")
                if nm is None or placement not in {"search", "recommendations", "combined"} or int(row.get("bid_kopecks", 0)) < 10000:
                    raise ValueError("Invalid bid")
                updates.append((nm, placement, int(row["bid_kopecks"])))
        if not updates:
            raise ValueError("Empty bid request")
        for nm, placement, value in updates:
            for key in (["search", "recommendations"] if placement == "combined" else [placement]):
                nm["bids_kopecks"][key] = value
        return 204, None
    if path in {"/adv/v0/pause", "/adv/v0/start"}:
        campaign = next((a for a in cabinet["adverts"] if str(a["id"]) == q("id")), None)
        if campaign is None:
            raise ValueError("Unknown campaign")
        campaign["status"] = 11 if path.endswith("pause") else 9
        return 204, None
    if path == "/adv/v3/fullstats":
        dates = days(state, q("beginDate", None), q("endDate", None))
        if cabinet.get("scale"):
            campaigns = [a for a in cabinet["adverts"] if not selected() or str(a["id"]) in selected()]
            return 200, list(scale.campaign_report(products, campaigns, dates))
        return 200, [{"advertId": a["id"], "views": 1000 * len(dates), "clicks": 40 * len(dates),
                      "orders": 4 * len(dates), "sum": 400 * len(dates),
                      "days": [{"date": d + "T00:00:00Z", "apps": [{"appType": 1, "nms": [
                          {"nmId": n["nm_id"], "name": f"Футболка {n['nm_id']}", "views": 1000,
                           "clicks": 40, "atbs": 10, "orders": 4, "shks": 4, "sum": 400, "sum_price": 3600}
                          for n in a["nm_settings"]]}]} for d in dates]}
                     for a in cabinet["adverts"] if not selected() or str(a["id"]) in selected()]
    if path == "/adv/v1/upd":
        if cabinet.get("scale"):
            dates = days(state, q("from", None), q("to", None))
            return 200, [{"updNum": i, "updTime": d["date"], "updSum": sum(x["sum"] for x in d["apps"][0]["nms"]),
                          "advertId": a["advertId"], "advertType": 9, "advertStatus": 9}
                         for a in scale.campaign_report(products, cabinet["adverts"], dates)
                         for i, d in enumerate(a["days"])]
        return 200, [{"updNum": i, "updTime": d + "T12:00:00Z", "updSum": 400, "advertId": a["id"],
                      "advertType": 9, "advertStatus": a["status"], "campName": a["settings"]["name"]}
                     for a in cabinet["adverts"] for i, d in enumerate(days(state, q("from", None), q("to", None)))]
    if path.endswith("/supplier/orders") or path.endswith("/supplier/sales"):
        if cabinet.get("scale"):
            start = q("dateFrom", None)
            dates = days(state, start, start if q("flag") == "1" else None)
            return 200, scale.events(products, dates, path.endswith("/sales"), since=start or "")
        rows = []
        for d in days(state, q("dateFrom", None)):
            for p in products:
                for i in range(4):
                    rows.append({"nmId": p["nmID"], "date": d + "T12:00:00", "lastChangeDate": d + "T12:00:00",
                                 "supplierArticle": p["vendorCode"], "barcode": p["sizes"][0]["skus"][0], "techSize": "S",
                                 "warehouseName": "Коледино", "regionName": "Москва", "oblastOkrugName": "Центральный",
                                 "totalPrice": p["price"], "discountPercent": p["discount"], "spp": 5,
                                 "priceWithDisc": round(p["price"] * 0.8555, 2) if path.endswith("/sales") else round(p["price"] * (1 - p["discount"] / 100), 2), "finishedPrice": round(p["price"] * 0.8555, 2),
                                 "forPay": 720, "isCancel": False, "saleID": f"S{p['nmID']}{d}{i}",
                                 "srid": f"{p['nmID']}-{d}-{i}", "gNumber": f"{p['nmID']}-{i}"})
        return 200, rows
    if path == "/api/v1/warehouse_remains":
        cabinet["warehouse_task"] = str(uuid4())
        return 200, {"data": {"taskId": cabinet["warehouse_task"]}}
    if path.startswith("/api/v1/warehouse_remains/tasks/"):
        task_id = path.split("/")[-2]
        if task_id != cabinet.get("warehouse_task"):
            return 404, {"detail": "Report missing"}
        if path.endswith("/status"):
            return 200, {"data": {"id": task_id, "status": "done"}}
        return 200, [
            {"nmId": p["nmID"], "brand": p["brand"], "subjectName": p["subjectName"],
             "vendorCode": p["vendorCode"], "techSize": size["techSize"], "barcode": size["skus"][0],
             "warehouses": [
                 {"warehouseName": "В пути до получателей", "quantity": 2},
                 {"warehouseName": "В пути возвраты на склад WB", "quantity": 1},
                 {"warehouseName": "Всего находится на складах", "quantity": units},
                 *(scale.distribution(units, p["nmID"]) if cabinet.get("scale")
                   else [{"warehouseName": "Коледино", "quantity": units}])]}
            for p in products for i, size in enumerate(p["sizes"])
            for units in [p["stock"] // len(p["sizes"]) + int(i < p["stock"] % len(p["sizes"]))]]
    if path == "/api/analytics/v3/sales-funnel/products":
        # GlaDO requests a single completed day and its comparison day.
        try:
            period = body["selectedPeriod"]
            day = date.fromisoformat(period["start"])
            today = date.fromisoformat(state["today"])
            previous = (day - timedelta(days=1)).isoformat()
            ids = body["nmIds"]
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 1000
                    or any(type(n) is not int or n <= 0 for n in ids)
                    or len(set(ids)) != len(ids) or body.get("limit") != len(ids)
                    or body.get("offset") != 0 or period["end"] != day.isoformat()
                    or ("pastPeriod" in body and body["pastPeriod"] != {"start": previous, "end": previous})
                    or not today - timedelta(days=365) <= day < today
                    or ("pastPeriod" in body and day == today - timedelta(days=365))):
                raise ValueError("Invalid daily period or list")
        except (KeyError, TypeError, ValueError):
            return 400, {"detail": "Expected a daily funnel request for 1..1000 products"}
        if cabinet.get("scale"):
            def funnel(p, for_day, span):
                f = scale.daily(p, for_day)
                return {"period": span, "openCount": f.opens, "cartCount": f.carts,
                        "orderCount": f.orders, "orderSum": f.orders * f.final}
            rows = []
            requested = set(ids)
            for p in products:
                if p["nmID"] in requested:
                    stats = {"selected": funnel(p, day, period)}
                    if "pastPeriod" in body:
                        stats["past"] = funnel(p, day - timedelta(days=1), body["pastPeriod"])
                    rows.append({"product": {"nmId": p["nmID"], "vendorCode": p["vendorCode"]}, "statistic": stats})
            return 200, {"data": {"products": rows}}
        return 200, {"data": {"products": [
            {"product": {"nmId": p["nmID"], "vendorCode": p["vendorCode"]},
             "statistic": {
                 "selected": {"period": period, "openCount": 100, "cartCount": 20,
                              "orderCount": 4, "orderSum": 3600},
                 **({"past": {"period": body["pastPeriod"], "openCount": 94, "cartCount": 19,
                              "orderCount": 3, "orderSum": 2700}} if "pastPeriod" in body else {})}}
            for p in products if p["nmID"] in ids]}}
    if path == "/api/v2/search-report/product/search-texts":
        return 200, {"data": {"items": [{"text": "футболка хлопок", "nmId": p["nmID"], "frequency": 1000,
                                        "avgPosition": {"current": 3, "dynamics": -1},
                                        "openCard": {"current": 100}, "addToCart": {"current": 20}, "orders": {"current": 4}}
                                       for p in products], "total": len(products)}}
    if path == "/api/v2/nm-report/downloads":
        if method == "GET":
            return 200, {"data": [{"id": key, "status": "SUCCESS"} for key in cabinet["reports"]
                                   if key == q("filter[downloadIds]", key)]}
        cabinet["reports"][body["id"]] = body
        return 200, {"data": {"id": body["id"]}, "error": False}
    if path.startswith("/api/v2/nm-report/downloads/file/"):
        report = cabinet["reports"].get(path.rsplit("/", 1)[-1])
        if not report:
            return 404, {"error": "Unknown report"}
        content = io.StringIO()
        writer = csv.writer(content)
        writer.writerow(["dt", "nmID", "openCardCount", "addToCartCount", "ordersCount", "ordersSumRub"])
        for p in products:
            for d in days(state, report.get("params", {}).get("startDate"), report.get("params", {}).get("endDate")):
                if cabinet.get("scale"):
                    f = scale.daily(p, date.fromisoformat(d))
                    writer.writerow([d, p["nmID"], f.opens, f.carts, f.orders, f.orders * f.final])
                else:
                    writer.writerow([d, p["nmID"], 100, 20, 4, 3600])
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("report.csv", content.getvalue().encode("utf-8-sig"))
        return 200, zipped.getvalue()
    if path == "/api/v1/feedbacks":
        answered = q("isAnswered", "false").lower() == "true"
        rows = [f for f in cabinet["feedbacks"] if bool(f["answer"]) == answered]
        skip, take = int(q("skip", 0)), int(q("take", 100))
        return 200, {"data": {"feedbacks": rows[skip:skip + take], "countUnanswered": len(rows), "countArchive": 0}, "error": False}
    if path == "/api/v1/feedbacks/answer":
        feedback = next((f for f in cabinet["feedbacks"] if f["id"] == body.get("id")), None)
        if feedback is None or not str(body.get("text", "")).strip():
            raise ValueError("Unknown feedback or empty answer")
        feedback["answer"] = {"text": body["text"], "state": "wbRu"}
        return 204, None
    if path == "/cards/v4/detail":
        return 200, {"products": [{"id": p["nmID"], "name": p["title"], "supplierId": int(s),
                                   "sizes": [{"price": {"basic": p["price"] * 100, "product": round(p["price"] * (1 - p["discount"] / 100) * 100)}}]}
                                  for s, c in state["cabinets"].items() for p in c["products"]
                                  if not selected("nm") or str(p["nmID"]) in selected("nm")]}
    if path.endswith("/search"):
        rows = [{"id": p["nmID"], "name": p["title"], "brand": p["brand"]} for p in products]
        if int(q("page", 1)) > 1:
            rows = []
        return 200, {"products": rows, "data": {"products": rows}, "total": len(rows)}
    if path.startswith("/seller/"):
        seller = path.rsplit("/", 1)[-1]
        target = state["cabinets"].get(seller)
        return (200, seller_html(target, seller)) if target else (404, b"Seller not found")
    raise RuntimeError("Contract has no handler")


class Handler(BaseHTTPRequestHandler):
    server_version = "GlaDO-WB-Simulator/1.0"

    def log_message(self, *_args):
        pass

    def respond(self, status, payload, content_type=None):
        if isinstance(payload, bytes):
            raw = payload
            content_type = content_type or ("text/html; charset=utf-8" if raw.startswith(b"<!doctype") else "application/zip")
        else:
            raw = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            content_type = content_type or "application/json; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if status == 429:
            self.send_header("Retry-After", "1")
            self.send_header("X-Ratelimit-Retry", "1")
        self.end_headers()
        self.wfile.write(raw)

    def handle_request(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 51 * 1024 * 1024:
            return self.respond(413, {"error": "Payload too large"})
        raw = self.rfile.read(length)
        body = {}
        try:
            if raw:
                body = json.loads(raw) if "application/json" in self.headers.get("Content-Type", "") else raw
        except ValueError:
            return self.respond(400, {"error": "Malformed JSON"})
        if parsed.path == "/health/":
            return self.respond(200, {"service": "wb-simulator", "status": "ok"})
        if parsed.path == "/contracts":
            return self.respond(200, {"contracts": CONTRACTS})
        store = self.server.store
        with store.lock:
            state = store.value
            if parsed.path.startswith("/media/"):
                asset = state.get("media", {}).get(parsed.path)
                if asset:
                    return self.respond(200, base64.b64decode(asset["data"]), asset["type"])
                return self.respond(200, mock_png(reverse=True) if parsed.path.endswith("-b.png") else PNG, "image/png")
            if parsed.path.startswith("/__control/"):
                if self.headers.get("X-Simulator-Key") != self.server.control_key:
                    return self.respond(403, {"error": "Control key required"})
                action = parsed.path[len("/__control/"):]
                if self.command == "GET" and action in {"state", "journal", "financial-report"}:
                    if action == "financial-report":
                        cabinet = state["cabinets"].get(query.get("seller", ["9001"])[0])
                        if not cabinet:
                            return self.respond(404, {"error": "Unknown seller"})
                        return self.respond(200, finance_rows(state, cabinet))
                    return self.respond(200, state if action == "state" else state["journal"])
                if self.command != "POST" or not isinstance(body, dict):
                    return self.respond(400, {"error": "Invalid control operation"})
                if action == "reset":
                    store.value = state = fresh_store()
                elif action == "fault":
                    status = body.get("status", 500)
                    if status not in {400, 401, 403, 429, 500, 503, 200} or int(body.get("count", 1)) not in range(1, 11):
                        return self.respond(400, {"error": "Invalid fault"})
                    state["faults"].append({**body, "remaining": int(body.get("count", 1))})
                elif action == "scenario":
                    if body.get("upload_mode", state["upload_mode"]) not in {"applied", "pending", "rejected", "quarantine"}:
                        return self.respond(400, {"error": "Invalid upload mode"})
                    if body.get("html_mode", "normal") not in {"normal", "empty", "blocked", "loading", "delayed", "malformed"}:
                        return self.respond(400, {"error": "Invalid HTML mode"})
                    seller = str(body.get("seller", "9001"))
                    if seller not in state["cabinets"]:
                        return self.respond(404, {"error": "Unknown seller"})
                    state["upload_mode"] = body.get("upload_mode", state["upload_mode"])
                    if "html_mode" in body:
                        state["cabinets"][seller]["html_mode"] = body["html_mode"]
                elif action == "tick":
                    for c in state["cabinets"].values():
                        for u in c["uploads"]:
                            if u["mode"] == "pending":
                                u["mode"] = "applied"
                                apply_upload(c, u)
                else:
                    return self.respond(404, {"error": "Unknown control operation"})
                store.save()
                return self.respond(200, {"ok": True})
            parts = parsed.path.split("/", 3)
            if len(parts) < 4 or parts[1] != "wb":
                return self.respond(404, {"error": "Unknown route"})
            host, path = parts[2], "/" + parts[3]
            contract = match_contract(self.command, host, path)
            status, payload, seller, cabinet = 404, {"error": "Unknown WB contract"}, "", None
            if contract:
                _, _, _, scope, mutation = contract
                try:
                    if scope is not None:
                        token = decode_simulator_token(self.headers.get("Authorization", ""))
                        seller = token["seller"]
                        cabinet = state["cabinets"].get(seller)
                        if not cabinet:
                            raise ValueError("Unknown seller")
                        if scope and not token["s"] & (1 << scope):
                            status, payload = 403, {"error": "Token category denied"}
                        elif mutation and token.get("read_only"):
                            status, payload = 403, {"error": "Read-only token"}
                        else:
                            status = 200
                    else:
                        status = 200
                except ValueError:
                    status, payload = 401, {"error": "Invalid or expired mock token"}
                if status == 200:
                    fault = next((f for f in state["faults"] if f["remaining"] > 0 and
                                  f.get("path", path) == path and f.get("method", self.command) == self.command
                                  and f.get("seller", seller) == seller), None)
                    if fault:
                        fault["remaining"] -= 1
                        status = fault.get("status", 500)
                        payload = b"not-json" if fault.get("malformed") else fault.get("body", {"error": "Injected fault"})
                    else:
                        try:
                            status, payload = dispatch(state, cabinet, self.command, path, query, body, self.headers)
                        except (ValueError, KeyError, TypeError, StopIteration) as exc:
                            status, payload = 400, {"error": True, "errorText": str(exc)}
                        except Exception:
                            traceback.print_exc()
                            status, payload = 500, {"error": "Simulator handler failed"}
            state["journal"].append({"index": len(state["journal"]) + 1, "time": time.time(), "method": self.command,
                                     "host": host, "path": path, "query": query, "seller": seller, "status": status,
                                     "body": copy.deepcopy(body) if not isinstance(body, bytes) else {"multipart_bytes": len(body)}})
            state["journal"] = state["journal"][-5000:]
            store.save()
            return self.respond(status, payload)

    do_GET = handle_request
    do_POST = handle_request
    do_PATCH = handle_request


def create_server(host="127.0.0.1", port=8099, *, state_path=".wb-sim/simulator.sqlite3", control_key=None):
    key = control_key or os.getenv("WB_SIMULATOR_CONTROL_KEY", "")
    if len(key) < 16:
        raise ValueError("WB_SIMULATOR_CONTROL_KEY must contain at least 16 characters")
    server = ThreadingHTTPServer((host, port), Handler)
    server.store = StateStore(state_path)
    server.control_key = key
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--state", default=".wb-sim/simulator.sqlite3")
    args = parser.parse_args()
    server = create_server(args.host, args.port, state_path=args.state)
    print(f"WB simulator: http://{args.host}:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
