import os
import tempfile
import threading
from pathlib import Path
from unittest import skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4

from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TransactionTestCase
from rest_framework.test import APIClient
from api_tokens.models import UserWBToken
from catalog.models import ProductSnapshot
from catalog.services import sync_token_catalog
from django.utils import timezone
from common.wb_api import WAREHOUSE_REPORT_URL, WBAPIError, wb_rate_limit_context, wb_token_access_profile
from common.wb_transport import wb_transport_url
from wb_simulator.server import create_server
from wb_simulator.tokens import issue_token

from .warehouse import ReportError, ReportPending, load_report, normalize
from .views import get_cluster_stocks_report_data, get_stocks_report_data


def item(nm=101, amount=4, warehouse="Коледино", size="S"):
    return {"nmId": nm, "vendorCode": "article", "techSize": size, "warehouses": [
        {"warehouseName": "В пути до получателей", "quantity": 8},
        {"warehouseName": "В пути возвраты на склад WB", "quantity": 7},
        {"warehouseName": "Всего находится на складах", "quantity": amount},
        {"warehouseName": warehouse, "quantity": amount},
    ]}


class WarehouseNormalizationTest(SimpleTestCase):
    def test_sizes_and_unknown_warehouse_in_both_tables(self):
        rows = normalize([item(), item(amount=7, size="M"), item(102, 3, "Склад WB РФ"),
                          item(999, 300)], ["101", "102"])
        self.assertEqual(len(rows), 3)
        table = get_stocks_report_data(rows)["report_data"]
        self.assertEqual(table[101]["warehouses"]["Коледино"], 11)
        self.assertEqual(table["total"]["total"], 14)
        grouped = get_cluster_stocks_report_data(rows)["report_data"]
        self.assertEqual(grouped["total"]["total"], 14)
        self.assertEqual(grouped[102]["clusters"]["Без распределения"], 3)

    def test_english_transit_and_totals(self):
        rows = [item()]
        for entry, name in zip(rows[0]["warehouses"], ["To the client", "From the client",
                                                      "Total in warehouses", "Warehouse WB RF FEFD SGT"]):
            entry["warehouseName"] = name
        self.assertEqual([row["quantity"] for row in normalize(rows, [101])], [4])

    def test_partial_split_and_zero(self):
        row = item()
        row["warehouses"][2]["quantity"] = 10
        result = normalize([row, item(102, 0)], [101, 102])
        self.assertEqual([x["quantity"] for x in result], [4, 6, 0])
        self.assertEqual(result[1]["warehouseName"], "Без разбивки WB")

    def test_invalid_is_not_a_zero_stock(self):
        broken = item()
        broken["warehouses"][2]["quantity"] = 1
        for rows in [None, [], [item(999)], [item(amount=-1)], [item(amount=None)], [broken], [{}]]:
            with self.subTest(rows=rows), self.assertRaises(ReportError):
                normalize(rows, [101])

    def test_read_only_analytics_is_sufficient(self):
        access = wb_token_access_profile({"categories": ["Аналитика"], "token_type": "basic", "read_only": True})
        self.assertIn("leftovers", access["capabilities"])
        self.assertIn("Статистика", access["missing_by_feature"]["daily_analytics"])

    def test_basic_slots_are_separate_and_independent_of_task_uuid(self):
        def slot(path):
            return wb_rate_limit_context(WAREHOUSE_REPORT_URL + path, "test")
        paths = ["", "/tasks/one/status", "/tasks/one/download"]
        self.assertEqual({slot(path)["interval"] for path in paths}, {900})
        self.assertEqual(len({slot(path)["key"] for path in paths}), 3)
        self.assertEqual(slot(paths[1])["key"], slot("/tasks/two/status")["key"])

    @patch.dict(os.environ, WB_SIMULATOR_URL="", GLADO_PRODUCTION="1", GLADO_WB_READ="true", GLADO_WB_WRITE="false")
    @patch("common.wb_api.validate_glado_wb_token")
    def test_exact_production_allowlist_and_read_gate(self, validate):
        task = f"/tasks/{uuid4()}"
        for suffix in ["", task+"/status", task+"/download"]:
            url = WAREHOUSE_REPORT_URL + suffix
            self.assertEqual(wb_transport_url(url, "test"), url)
        for suffix in ["/tasks/not-an-id/status", task+"/delete", task+"/status/x", "/oops"]:
            with self.assertRaises(ValueError):
                wb_transport_url(WAREHOUSE_REPORT_URL + suffix, "test")
        with patch.dict(os.environ, GLADO_WB_READ="false"), self.assertRaises(ValueError):
            wb_transport_url(WAREHOUSE_REPORT_URL, "test")


@patch.dict(os.environ, WB_SIMULATOR_URL="", GLADO_WB_READ="true")
class WarehouseLifecycleTest(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        validate = patch("leftovers.warehouse.validate_glado_wb_token", return_value={"categories": ["Аналитика"]})
        validate.start()
        self.addCleanup(validate.stop)
        self.uid = str(uuid4())
        self.created = {"data": {"taskId": self.uid}}
        self.ready = {"data": {"status": "done", "id": self.uid}}

    def run_step(self, **kw):
        return load_report("synthetic", 5, [101], **kw)

    @patch("leftovers.warehouse.wb_request")
    def test_pending_resume_then_reuse(self, request):
        request.side_effect = [self.created, {"data": {"status": "processing"}}, self.ready, [item()]]
        for delay in [8, 901]:
            with self.assertRaises(ReportPending) as wait:
                self.run_step()
            self.assertEqual(wait.exception.args[0], delay)
        calls = []
        rows = self.run_step(on_download=lambda r, t: calls.append(t))
        self.assertEqual(self.run_step(on_download=lambda r, t: calls.append(t)), rows)
        self.assertEqual(len(calls), 1)
        self.assertLessEqual(calls[0], timezone.now())
        self.assertEqual([c.args[1].split("/")[-1] for c in request.call_args_list],
                         ["warehouse_remains", "status", "status", "download"])
        self.assertTrue(all(c.args[0] == "GET" and not c.kwargs["use_cache"] for c in request.call_args_list))
        self.assertEqual(request.call_args_list[0].kwargs["params"]["groupByNm"], "true")

    @patch("leftovers.warehouse.wb_request")
    def test_retry_resumes_download_only(self, request):
        request.side_effect = [self.created, self.ready, WBAPIError("wait", 429), [item()]]
        for _ in range(2):
            with self.assertRaises(ReportPending):
                self.run_step()
        self.assertEqual(self.run_step()[0]["quantity"], 4)
        self.assertEqual(request.call_args_list[2].args, request.call_args_list[3].args)

    @patch("leftovers.warehouse.wb_request")
    def test_no_fallback_on_terminal_failure(self, request):
        for bad in [{"data": {"status": "canceled"}}, {"data": {"status": "purged"}},
                    {"data": {"status": "done", "id": str(uuid4())}}, WBAPIError("test", 403)]:
            cache.clear()
            request.reset_mock()
            request.side_effect = [self.created, bad]
            with self.assertRaises(ReportPending):
                self.run_step()
            with self.assertRaises(ReportError):
                self.run_step()
            self.assertEqual(request.call_count, 2)
            request.side_effect = [self.created]
            with self.assertRaises(ReportPending):
                self.run_step()
            self.assertEqual(request.call_args.args[1], WAREHOUSE_REPORT_URL)

    @patch("leftovers.warehouse.wb_request")
    def test_gate_catalog_scope_and_expired_task(self, request):
        for code in (401, 402, 403):
            request.side_effect = WBAPIError("test", code)
            with self.assertRaises(ReportError):
                self.run_step()
        request.reset_mock()
        with patch.dict(os.environ, GLADO_WB_READ="false"), self.assertRaises(ReportError):
            self.run_step()
        with self.assertRaises(ReportError):
            load_report("synthetic", 5, [])
        request.assert_not_called()


class WarehouseHTTPTest(SimpleTestCase):
    @patch.dict(os.environ, WB_SIMULATOR_URL="", GLADO_PRODUCTION="1", GLADO_WB_READ="true", GLADO_WB_WRITE="false")
    @patch("common.wb_api.requests.request")
    def test_basic_authorization_and_rate_limiter_through_transport(self, send):
        from api_tokens.tests import make_wb_token
        cache.clear()
        self.addCleanup(cache.clear)
        token = make_wb_token(categories=["Аналитика"], read_only=True)
        task_id = str(uuid4())

        def response(data):
            value = Mock(status_code=200, headers={}, content=b"json")
            value.json.return_value = data
            return value

        send.side_effect = [
            response({"data": {"taskId": task_id}}),
            response({"data": {"id": task_id, "status": "done"}}),
            response([item()]),
        ]
        with self.assertRaises(ReportPending):
            load_report(token, 21, [101])
        self.assertEqual(load_report(token, 21, [101])[0]["quantity"], 4)
        # Another cabinet with the same seller cannot start another report yet.
        with self.assertRaises(ReportPending) as wait:
            load_report(token, 22, [101])
        self.assertGreater(wait.exception.args[0], 890)
        self.assertEqual(send.call_count, 3)
        for call in send.call_args_list:
            self.assertEqual(call.args[0], "GET")
            self.assertEqual(call.kwargs["headers"], {"Authorization": f"Bearer {token}"})
            self.assertFalse(call.kwargs["allow_redirects"])

    def test_real_transport_isolated_simulator(self):
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(port=0, state_path=Path(directory)/"stock.sqlite3", control_key="warehouse-test-control")
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                base = "http://127.0.0.1:" + str(server.server_port)
                with patch.dict(os.environ, WB_SIMULATOR_URL=base):
                    rows = load_report(issue_token(scopes=4, read_only=True), 55, [101])
                    self.assertEqual(len(rows), 2)
                    self.assertEqual({r["nmId"] for r in rows}, {101})
                    self.assertEqual({r["warehouseName"] for r in rows}, {"Коледино"})
                    self.assertEqual(len(server.store.value["journal"]), 3)
                    with self.assertRaises(ReportError):
                        load_report(issue_token(scopes=2), 55, [101])
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=3)


@skipUnless(
    os.environ.get("CELERY_TASK_ALWAYS_EAGER", "").lower() == "true"
    and os.environ.get("CELERY_RESULT_BACKEND") == "cache+memory://",
    "Run the full HTTP + task test with wb_simulator.settings and in-memory Celery",
)
class WarehouseAPITest(TransactionTestCase):
    def test_from_cabinet_to_table(self):
        cache.clear()
        self.addCleanup(cache.clear)
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(port=0, state_path=Path(directory)/"stock.sqlite3", control_key="warehouse-test-control")
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.dict(os.environ, WB_SIMULATOR_URL=f"http://127.0.0.1:{server.server_port}"):
                    self.check_report(server)
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=3)

    def check_report(self, server):
        user = get_user_model().objects.create_superuser(username="stock", email="stocks@example.test")
        token = UserWBToken.objects.create(
            user=user, token_name="Stock", wb_api_token=issue_token(scopes=4, read_only=True),
            articul_numbers=["101"],
        )
        sync_token_catalog(token)
        client = APIClient()
        client.force_authenticate(user=user)
        base = "/api/frontend/leftovers/"
        data = {"cab_num": token.pk, "report_type": "stocks"}
        started = client.post(base + "report/", data, format="json")
        self.assertEqual(started.status_code, 200, started.content[:400])
        job = started.json()["task_id"]
        url = f"{base}tasks/{job}/"
        self.assertEqual(client.get(f"{base}tasks/{uuid4()}/").status_code, 404)
        response = client.get(url)
        self.assertEqual(response.status_code, 200, response.content[:400])
        self.assertEqual(response.json()["status"], "completed")
        report = response.json()["report_data"]
        self.assertTrue(report["stock_received_at"])
        stock = report["report_data"]["101"]
        self.assertGreater(stock["warehouses"]["Коледино"], 0)
        self.assertEqual(stock["total"], stock["warehouses"]["Коледино"])
        self.assertEqual(ProductSnapshot.objects.get(cabinet_product__cabinet__token=token).stock, stock["total"])
        data["report_type"] = "cluster_stocks"
        clustered = client.post(base + "report/", data, format="json").json()
        cluster_url = base + "tasks/" + clustered["task_id"] + "/"
        cluster = client.get(cluster_url).json()["report_data"]
        self.assertEqual(cluster["report_data"]["101"]["clusters"]["Центральный"], stock["total"])
        self.assertEqual(ProductSnapshot.objects.filter(cabinet_product__cabinet__token=token).count(), 1)
        self.assertEqual(len(server.store.value["journal"]), 3)
        data["report_type"] = "turnover"
        self.assertEqual(client.post(base + "report/", data, format="json").status_code, 409)
