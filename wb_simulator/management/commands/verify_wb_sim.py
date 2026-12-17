"""Exercise the real application clients and Chromium against the sandbox."""

import asyncio
import json
import logging
import os
from datetime import timedelta
from pathlib import Path

import aiohttp
import requests
from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = "Verify GlaDO clients through the WB simulator using actual HTTP and Chromium"

    def handle(self, *args, **options):
        if settings.SETTINGS_MODULE != "wb_simulator.settings":
            raise CommandError("Only isolated simulator settings are supported")
        from api_tokens.models import UserWBToken
        from common.wb_api import WBAPIError, resolve_wb_seller_id, wb_request
        from common.wb_dom_parser import WBDOMPageStateError, parse_wb_dom_prices
        from leftovers.tasks import _load_warehouse_remains_data, get_stocks_data
        from price_tools.services import fetch_wb_prices_api_rows
        from promotion_tools.models import AutoBidderRule
        from promotion_tools.services import (fetch_campaign_states, fetch_campaign_article_metrics,
            fetch_minimum_bids, fetch_bid_recommendation, fetch_daily_spend)
        from search_tools.services import find_article_rank
        from statistics_app.tasks import process_user_advertising_data_async, make_async_request
        from statistics_app.models import Statics
        from ab_tests.models import ABTest
        from ab_tests.services import fetch_card, inspect_image, wb_request_logged

        diagnostics = logging.StreamHandler(self.stdout)
        diagnostics.setLevel(logging.WARNING)
        logging.getLogger("statistics_app.tasks").addHandler(diagnostics)
        logging.getLogger("statistics_app.tasks").setLevel(logging.WARNING)

        token = UserWBToken.objects.select_related("user").get(user__username="wb-sim", seller_id="9001")
        rule = AutoBidderRule.objects.get(token=token)
        base = os.environ["WB_SIMULATOR_URL"]
        key = {"X-Simulator-Key": os.environ["WB_SIMULATOR_CONTROL_KEY"]}
        checks = []

        def control(action, body):
            response = requests.post(base + "/__control/" + action, json=body, headers=key, timeout=5)
            response.raise_for_status()
            cache.clear()

        def check(name, condition):
            if not condition:
                raise CommandError(f"Integration check failed: {name}")
            checks.append(name)
            self.stdout.write(f"PASS: {name}")

        check("seller-info", str(resolve_wb_seller_id(token)) == "9001")
        prices = fetch_wb_prices_api_rows(token, fresh=True)
        check("prices include both SKUs and seller prices", len(prices) == 2 and prices[0]["seller_base_price"] == 1000)
        states = fetch_campaign_states(rule, fresh=True)
        check("campaign bids are decoded from kopecks", states["10001"]["bids"]["101"] == 300)
        _, _, metrics, _ = fetch_campaign_article_metrics(rule)
        check("campaign-SKU statistics", metrics[("10001", "101")]["orders"] > 0)
        check("minimum bids", fetch_minimum_bids(rule, states)[("10001", "101")] == 100)
        check("bid recommendations", bool(fetch_bid_recommendation(rule, "10001", "101", states["10001"])))
        check("daily advertising spend", bool(fetch_daily_spend(rule)))
        check("public SEO search", find_article_rank("футболка", "101", billing_token=token)["rank"] == 1)
        ab = ABTest.objects.create(user=token.user, token=token, name="Simulator transport smoke", nm_id="102")
        check("A/B logged content client", fetch_card(ab)["nmID"] == 102)
        check("A/B logged promotion client", bool(wb_request_logged(ab, "GET",
              "https://advert-api.wildberries.ru/api/advert/v2/adverts", token.wb_api_token).get("adverts")))
        check("A/B validates and hashes real mock media", inspect_image(base + "/media/102.png")["width"] == 700)

        async def verify_async():
            start = (timezone.localdate() - timedelta(days=2)).isoformat()
            end = (timezone.localdate() - timedelta(days=1)).isoformat()
            headers = {"Authorization": token.wb_api_token}
            async with aiohttp.ClientSession() as session:
                stocks = await make_async_request(session, "https://statistics-api.wildberries.ru/api/v1/supplier/stocks", headers)
                check("aiohttp supplier stocks with sizes", len(stocks) == 4)
            warehouses = await _load_warehouse_remains_data(headers, token.id, start, [101, 102])
            check("analytics warehouse inventory adaptation", len(warehouses) >= 2)
            supplier = await get_stocks_data(token.id, start)
            check("leftovers supplier inventory transport", len(supplier) >= 2)
            success = await process_user_advertising_data_async(token.user, token.wb_api_token,
                token.articul_numbers, token.id, token.token_name, has_jem=True,
                token_permissions=token.token_permissions, date_from=start, date_to=end)
            check("full statistics synchronization", success is True)

        asyncio.run(verify_async())
        from statistics_app.history_sync import start_history, advance
        from statistics_app.models import HistorySync
        start_history(token, token.articul_numbers, 2, None, None)
        for _ in range(2):
            HistorySync.objects.filter(token=token, due__isnull=False).update(due=timezone.now())
            advance(token.pk)
        job = HistorySync.objects.get(token=token)
        check("durable WB funnel import", job.phase == "done" and job.returned > 0)
        # The persisted buyout amount must come from returned WB sales, not seeded values.
        yesterday = Statics.objects.get(token=token, article_number_WB="101", date=timezone.localdate() - timedelta(days=1))
        check("statistics persisted actual fractional buyouts", float(yesterday.buyouts_sum) == 3422)
        for mode in ("normal", "delayed", "empty", "blocked", "loading", "malformed"):
            control("scenario", {"seller": "9001", "html_mode": mode})
            try:
                rows = parse_wb_dom_prices(seller_id="9001", billing_token=token, article_ids=["101", "102"])
            except WBDOMPageStateError as exc:
                check(f"Chromium detects {mode} HTML ({exc.state})", exc.state == {
                    "blocked": "wb_block_page", "loading": "wb_page_stuck_loading",
                    "malformed": "wb_dom_not_ready",
                }.get(mode))
            else:
                check(f"Chromium parses {mode} HTML", (len(rows) == 2 and rows["101"]["price"] == 1000) if mode in {"normal", "delayed"} else mode == "empty" and rows == {})
        control("scenario", {"html_mode": "normal"})
        control("fault", {"path": "/api/v1/seller-info", "status": 429, "count": 1})
        retry = wb_request("GET", "https://common-api.wildberries.ru/api/v1/seller-info", token.wb_api_token, use_cache=False)
        check("429 retry recovers", retry["sid"] == "9001")
        control("fault", {"path": "/api/v1/seller-info", "status": 200, "malformed": True, "count": 1})
        try:
            wb_request("GET", "https://common-api.wildberries.ru/api/v1/seller-info", token.wb_api_token, use_cache=False)
        except WBAPIError:
            check("malformed success response is rejected", True)
        else:
            raise CommandError("Malformed JSON was accepted")
        journal = requests.get(base + "/__control/journal", headers=key, timeout=5).json()
        check("no unknown simulator routes", all(r["status"] != 404 for r in journal))
        artifact = Path(os.environ["SQLITE_DATABASE_NAME"]).parent / "integration-results.json"
        artifact.write_text(json.dumps({"checks": checks, "request_count": len(journal)}, indent=2, ensure_ascii=False), encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"{len(checks)} real client checks passed"))
