from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase

from .proxy_pool import ADDRESSES, LOCAL, SEARCH, STORE, pool
from .verify_proxy_pool import request


class LoopbackPoolTests(TestCase):
    def test_round_robin_and_restrictions(self):
        with pool(0, 0) as (port, origin):
            path = f"http://{LOCAL}:{origin.server_port}" + SEARCH
            status, ip, _ = request(ADDRESSES[-1], port, path, headers={"X-Forwarded-For": "192.0.2.1"})
            self.assertEqual((status, ip), (200, ADDRESSES[-1]))
            with ThreadPoolExecutor(max_workers=8) as clients:
                results = list(clients.map(lambda _: request(LOCAL, port, SEARCH), range(12)))
            self.assertEqual(sorted(ip for _, ip, _ in results), sorted(ADDRESSES[:12]))
            self.assertEqual({s for s, _, _ in results}, {200})
            for method, url, headers in [
                ("CONNECT", "example.invalid:443", {}),
                ("GET", "http://example.invalid"+SEARCH, {}),
                ("GET", SEARCH, {"Host": "example.invalid"}),
                ("GET", "/control/state", {}),
                ("GET", "/wb/content-api.wildberries.ru/content/v2/get/cards/list", {}),
                ("GET", SEARCH, {"Authorization": "fixture"}),
                ("GET", SEARCH, {"Proxy-Authorization": "fixture"}),
                ("GET", SEARCH, {"Cookie": "fixture"}),
                ("POST", SEARCH, {}),
            ]:
                status, ip, _ = request(LOCAL, port, url, method=method, headers=headers)
                self.assertIn(status, (403, 405))
                self.assertIsNone(ip)
            self.assertEqual(len(origin.store.value["journal"]), 13)
            self.assertEqual(request(LOCAL, port, STORE+"9001")[1], ADDRESSES[12])

    def test_refusal_and_cooldown_shared_by_all_addresses(self):
        with pool(0, 0) as (port, origin):
            origin.store.value["faults"] = [{"status": 403, "remaining": 1}]
            self.assertEqual(request(LOCAL, port, SEARCH)[:2], (403, ADDRESSES[0]))
            for addr in [LOCAL, ADDRESSES[1], ADDRESSES[50]]:
                self.assertEqual(request(addr, port, SEARCH)[:2], (403, None))
            self.assertEqual(len(origin.store.value["journal"]), 1)
            origin.store.value["faults"] = [{"status": 429, "remaining": 1}]
            self.assertEqual(request(LOCAL, port, STORE+"9001")[:2], (429, ADDRESSES[0]))
            self.assertEqual(request(ADDRESSES[2], port, STORE+"9002")[:2], (429, None))
            self.assertEqual(len(origin.store.value["journal"]), 2)
