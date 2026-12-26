"""HTTP contract tests; no mocks of requests or application transports."""

import ast
from datetime import date, timedelta
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from common.wb_transport import WB_HOSTS, wb_download_url, wb_transport_url
from .contracts import CONTRACTS
from .server import PNG, StateStore, create_server
from .tokens import issue_token


class SimulatorHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="glado-wb-contract-")
        cls.server = create_server(port=0, state_path=Path(cls.temp.name) / "state.sqlite3", control_key="contract-test-key-123456")
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.temp.cleanup()

    def control(self, action, body=None):
        return requests.post(self.base + "/__control/" + action, json=body or {},
                             headers={"X-Simulator-Key": "contract-test-key-123456"}, timeout=5)

    def setUp(self):
        self.assertEqual(self.control("reset").status_code, 200)

    def request(self, method, host, path, **kwargs):
        headers = kwargs.pop("headers", {"Authorization": issue_token()})
        return requests.request(method, self.base + "/wb/" + host + path, headers=headers, timeout=5, **kwargs)

    def test_every_contract_has_valid_http_response(self):
        # Sequential prerequisites: create upload/report before reading their histories.
        warehouse_id = None
        for method, host, pattern, _, _ in CONTRACTS:
            path = pattern.replace("{id}", "9001" if pattern.startswith("/seller/") else "test-report")
            if "warehouse_remains/tasks/" in pattern:
                path = pattern.replace("{id}", warehouse_id)
            body, params, extra = {}, {}, {}
            if path == "/content/v2/cards/update":
                body = [{"nmID": 101, "title": "Updated title"}]
            elif path.endswith("/media/file"):
                extra = {"files": {"uploadfile": ("test.png", PNG, "image/png")}}
                extra["headers"] = {"Authorization": issue_token(), "X-Nm-Id": "101", "X-Photo-Number": "1"}
            elif path.endswith("/media/save"):
                body = {"nmId": 101, "data": [self.base + "/media/101.png"]}
            elif path == "/api/v2/upload/task":
                body = {"data": [{"nmID": 101, "price": 1050, "discount": 10}]}
            elif path.startswith("/api/v2/history/"):
                params = {"uploadID": 1}
            elif path.endswith("/bids/min"):
                body = {"advert_id": 10001, "nm_ids": [101], "placement_types": ["search"]}
            elif path.endswith("/v1/bids"):
                body = {"bids": [{"advert_id": 10001, "nm_bids": [{"nm_id": 101, "bid_kopecks": 29000, "placement": "search"}]}]}
            elif path in {"/adv/v0/start", "/adv/v0/pause"}:
                params = {"id": 10001}
            elif path == "/api/v2/nm-report/downloads":
                body = {"id": "test-report", "params": {}}
            elif path == "/api/analytics/v3/sales-funnel/products":
                today = date.fromisoformat(self.server.store.value["today"])
                day, past = [(today - timedelta(days=n)).isoformat() for n in (1, 2)]
                body = {"nmIds": [101], "limit": 1, "offset": 0,
                        "selectedPeriod": {"start": day, "end": day},
                        "pastPeriod": {"start": past, "end": past}}
            elif path == "/api/v1/feedbacks/answer":
                body = {"id": "feedback-101", "text": "Спасибо!"}
            if "files" not in extra and method in {"POST", "PATCH"}:
                extra["json"] = body
            with self.subTest(method=method, path=path):
                response = self.request(method, host, path, params=params, **extra)
                if path == "/api/v1/warehouse_remains":
                    warehouse_id = response.json()["data"]["taskId"]
                self.assertIn(response.status_code, (200, 204), response.text)
                if "application/json" in response.headers.get("Content-Type", "") and response.content:
                    self.assertIsInstance(response.json(), (dict, list))
        with self.server.store.lock:
            state = self.server.store.value
            self.assertEqual(state["cabinets"]["9001"]["products"][0]["price"], 1050)
            self.assertEqual(state["cabinets"]["9001"]["adverts"][0]["nm_settings"][0]["bids_kopecks"]["search"], 29000)
            self.assertEqual(state["cabinets"]["9002"]["products"][0]["price"], 1000)
            self.assertEqual(len(state["journal"]), len(CONTRACTS))
            self.assertNotIn(issue_token(), json.dumps(state["journal"]))

    def test_daily_products_batch_boundaries(self):
        day = date.fromisoformat(self.server.store.value["today"]) - timedelta(days=1)
        past = (day - timedelta(days=1)).isoformat()
        for size, status in ((0, 400), (1000, 200), (1001, 400)):
            body = {"nmIds": list(range(1, size+1)), "limit": size, "offset": 0,
                    "selectedPeriod": {"start": day.isoformat(), "end": day.isoformat()},
                    "pastPeriod": {"start": past, "end": past}}
            result = self.request("POST", "seller-analytics-api.wildberries.ru",
                                  "/api/analytics/v3/sales-funnel/products", json=body)
            self.assertEqual(result.status_code, status)

    def test_one_day_repair_and_invalid_funnel_ranges(self):
        today = date.fromisoformat(self.server.store.value["today"])
        for start, end, expected in ((7, 7, 200), (30, 30, 200), (365, 365, 200),
                                     (366, 366, 400), (7, 1, 400), (0, 0, 400)):
            period = {"start": str(today-timedelta(days=start)), "end": str(today-timedelta(days=end))}
            response = self.request("POST", "seller-analytics-api.wildberries.ru",
                "/api/analytics/v3/sales-funnel/products",
                json={"nmIds": [101], "limit": 1, "offset": 0, "selectedPeriod": period})
            self.assertEqual(response.status_code, expected, response.text)
            if expected == 200:
                stats = response.json()["data"]["products"][0]["statistic"]
                self.assertEqual(stats["selected"]["period"], period)
                self.assertNotIn("past", stats)

    def test_auth_scopes_expiry_and_read_only(self):
        host, path = "discounts-prices-api.wildberries.ru", "/api/v2/upload/task"
        for credential, status in (("real-token", 401), (issue_token(expires=1), 401),
                                   (issue_token(scopes=2), 403), (issue_token(read_only=True), 403)):
            with self.subTest(status=status, credential=credential[:10]):
                response = self.request("POST", host, path, headers={"Authorization": credential},
                                        json={"data": [{"nmID": 101, "price": 1100, "discount": 10}]})
                self.assertEqual(response.status_code, status)

    def test_pending_tick_reject_and_quarantine(self):
        host = "discounts-prices-api.wildberries.ru"
        for mode in ("pending", "rejected", "quarantine"):
            self.control("reset")
            self.control("scenario", {"upload_mode": mode})
            response = self.request("POST", host, "/api/v2/upload/task", json={"data": [{"nmID": 101, "price": 1100, "discount": 10}]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.server.store.value["cabinets"]["9001"]["products"][0]["price"], 1000)
            self.control("tick")
            self.assertEqual(self.server.store.value["cabinets"]["9001"]["products"][0]["price"], 1100 if mode == "pending" else 1000)

    def test_faults_are_bounded_and_do_not_mutate(self):
        path = "/api/v2/upload/task"
        self.control("fault", {"path": path, "status": 429, "count": 1})
        response = self.request("POST", "discounts-prices-api.wildberries.ru", path, json={"data": []})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "1")
        self.assertEqual(self.server.store.value["cabinets"]["9001"]["uploads"], [])
        self.assertEqual(self.request("POST", "discounts-prices-api.wildberries.ru", path, json={"data": []}).status_code, 400)

    def test_state_survives_restart_and_control_requires_key(self):
        self.control("scenario", {"html_mode": "blocked"})
        restored = StateStore(self.server.store.path)
        self.assertEqual(restored.value["cabinets"]["9001"]["html_mode"], "blocked")
        self.assertEqual(requests.post(self.base + "/__control/reset", json={}, timeout=5).status_code, 403)

    def test_price_batch_is_atomic_and_cabinet_scoped(self):
        response = self.request("POST", "discounts-prices-api.wildberries.ru", "/api/v2/upload/task",
            json={"data": [{"nmID": 101, "price": 1100, "discount": 10}, {"nmID": 201, "price": 100, "discount": 0}]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.server.store.value["cabinets"]["9001"]["products"][0]["price"], 1000)

    def test_uploaded_media_is_published_byte_for_byte(self):
        response = self.request("POST", "content-api.wildberries.ru", "/content/v3/media/file",
            headers={"Authorization": issue_token(), "X-Nm-Id": "101", "X-Photo-Number": "1"},
            files={"uploadfile": ("fixture.png", PNG, "image/png")})
        self.assertEqual(response.status_code, 200)
        url = self.server.store.value["cabinets"]["9001"]["products"][0]["photos"][0]["big"]
        self.assertEqual(requests.get(url, timeout=5).content, PNG)
        video = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        response = self.request("POST", "content-api.wildberries.ru", "/content/v3/media/file",
            headers={"Authorization": issue_token(), "X-Nm-Id": "101", "X-Photo-Number": "1"},
            files={"uploadfile": ("fixture.mp4", video, "video/mp4")})
        self.assertEqual(response.status_code, 200)
        product = self.server.store.value["cabinets"]["9001"]["products"][0]
        published = requests.get(product["video"], timeout=5)
        self.assertEqual(published.headers["Content-Type"], "video/mp4")
        self.assertEqual(published.content, video)
        self.assertEqual(len(product["photos"]), 1)


class TransportTests(unittest.TestCase):
    def test_simulator_cannot_receive_real_credentials_or_redirect_to_unknown_host(self):
        with patch.dict(os.environ, {"WB_SIMULATOR_URL": "http://127.0.0.1:8099"}):
            with self.assertRaises(ValueError):
                wb_transport_url("https://content-api.wildberries.ru/content/v2/cards/update", "real-secret")
            with self.assertRaises(ValueError):
                wb_transport_url("https://evil.example/path", issue_token())
            self.assertEqual(wb_transport_url("https://card.wb.ru/cards/v4/detail?nm=101"),
                             "http://127.0.0.1:8099/wb/card.wb.ru/cards/v4/detail?nm=101")
        with patch.dict(os.environ, {"WB_SIMULATOR_URL": ""}):
            with self.assertRaises(ValueError):
                wb_transport_url("https://content-api.wildberries.ru/", issue_token())

    def test_media_cannot_escape_the_sandbox(self):
        with patch.dict(os.environ, {"WB_SIMULATOR_URL": "http://wb-simulator:8099",
                                     "WB_SIMULATOR_PUBLIC_URL": "http://127.0.0.1:8099"}):
            self.assertEqual(wb_download_url("http://127.0.0.1:8099/media/101.png"),
                             "http://wb-simulator:8099/media/101.png")
            with self.assertRaises(ValueError):
                wb_download_url("https://external.example/image.png")

    def test_all_project_wb_url_constants_are_covered(self):
        root = Path(__file__).resolve().parent.parent
        registered = {(host, path.split("{", 1)[0]) for _, host, path, _, _ in CONTRACTS}
        for source in root.glob("*/*.py"):
            if source.parent.name in {"wb_simulator", "common"} or "test" in source.name:
                continue
            tree = ast.parse(source.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Constant) or not isinstance(node.value.value, str):
                    continue
                url = urlsplit(node.value.value)
                if url.hostname in WB_HOSTS and url.path not in {"", "/"}:
                    with self.subTest(file=source.name, path=url.path):
                        self.assertIn((url.hostname, url.path), registered)


if __name__ == "__main__":
    unittest.main()
