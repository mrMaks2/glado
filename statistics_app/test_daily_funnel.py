"""Daily WB funnel with a controlled clock, real persistence and isolated transports."""
import os
import tempfile
import threading
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from accounts.models import Subscription, User
from api_tokens.models import UserWBToken
from common import wb_api
from wb_simulator.server import create_server
from wb_simulator.tokens import issue_token
from . import tasks
from .history_sync import advance, coverage, start_history
from .models import HistorySync, Statics
from .test_history_resume import Response, synthetic


def block(nm, period, **values):
    return {"product": {"nmId": nm}, "statistic": {"selected": {"period": period, **values}}}


def daily_response(url, **kw):
    data = kw["json"]
    return Response({"data": {"products": [
        block(nm, data["selectedPeriod"], openCount=nm, cartCount=0, orderCount=2, orderSum=10.05)
        for nm in reversed(data["nmIds"])
    ]}})


class DailyFunnel(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.now = timezone.localtime().replace(hour=9, minute=0)
        clock = SimpleNamespace(monotonic=time.monotonic, monotonic_ns=time.monotonic_ns,
                                time=lambda: self.now.timestamp(), sleep=time.sleep)
        self.enterContext(patch.object(wb_api, "time", clock))
        self.enterContext(patch.object(timezone, "now", side_effect=lambda: self.now))
        self.enterContext(patch.dict(os.environ, WB_SIMULATOR_URL="", GLADO_WB_READ="true",
                                     GLADO_WB_WRITE="false", GLADO_PRODUCTION="1"))
        self.post = self.enterContext(patch("aiohttp.ClientSession.post", side_effect=daily_response))
        self.user = User.objects.create_user(username="funnel", is_staff=True)
        self.day = timezone.localdate() - timedelta(days=1)
        self.period = {"start": str(self.day), "end": str(self.day)}

    def token(self, size, seller=100, seq=1):
        return UserWBToken.objects.create(
            user=self.user, token_name=f"shop-{seller}-{seq}", wb_api_token=synthetic(seller, seq),
            token_permissions=["Аналитика"], articul_numbers=list(range(1, size+1)),
            initial_sync_status="completed",
        )

    def daily(self, token):
        return start_history(token, token.articul_numbers, 1, None, None)

    def test_scheduled_refresh_plan_sizes_and_resumption_across_midnight(self):
        for size in (1, 100, 500, 1000, 1001, 1500, 1501, 2000):
            with self.subTest(size=size):
                self.post.reset_mock()
                self.now = timezone.localtime().replace(hour=23, minute=50)
                token = self.token(size, seller=size)
                target = timezone.localdate() - timedelta(days=1)
                tasks.process_single_user_token.run(token.pk, 1)
                job = HistorySync.objects.get(token=token)
                self.assertEqual((job.start, job.end), (target, target))
                self.assertEqual(job.checked, min(size, 1000))
                self.assertEqual(self.post.call_count, 1)
                if size > 1000:
                    self.assertEqual(job.phase, "daily")
                    self.assertEqual(advance(token.pk), "Not due")
                    self.now += timedelta(minutes=30)
                    tasks.continue_history.run(token.pk)
                    job.refresh_from_db()
                self.assertEqual((job.phase, job.checked, job.returned), ("done", size, size))
                self.assertEqual(self.post.call_count, (size + 999)//1000)
                all_ids = []
                for call in self.post.call_args_list:
                    self.assertEqual(call.args[0], wb_api.WB_FUNNEL_PRODUCTS_URL)
                    self.assertFalse(call.kwargs["allow_redirects"])
                    self.assertNotIn("X-Client-Secret", call.kwargs["headers"])
                    body = call.kwargs["json"]
                    self.assertEqual(body["selectedPeriod"], {"start": str(target), "end": str(target)})
                    self.assertEqual(body["limit"], len(body["nmIds"]))
                    self.assertLessEqual(body["limit"], 1000)
                    self.assertEqual(body["offset"], 0)
                    all_ids.extend(body["nmIds"])
                self.assertEqual(all_ids, token.articul_numbers)
                self.assertEqual(Statics.objects.filter(token=token, date=target).count(), size)
                row = Statics.objects.get(token=token, article_number_WB=str(size))
                self.assertEqual((row.total_clicks, row.total_basket, row.total_num_orders, row.total_sum_orders),
                                 (size, 0, 2, Decimal("10.05")))

    def test_daily_route_caps_trial_and_skips_duplicate_finished_run(self):
        self.user.is_staff = False
        self.user.save(update_fields=["is_staff"])
        Subscription.objects.create(user=self.user, plan="trial", end_date=self.now+timedelta(days=5))
        token = self.token(1600)
        self.daily(token)
        self.now += timedelta(hours=1)
        self.daily(token)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.post.call_args.kwargs["json"]["nmIds"], list(range(1, 101)))
        job = HistorySync.objects.get(token=token)
        self.assertEqual((job.requested, job.checked), (1600, 100))

    def test_previous_day_corrections_do_not_hide_missing_yesterday(self):
        token = self.token(3)
        prior = self.day - timedelta(days=1)
        before = {"start": str(prior), "end": str(prior)}
        for day in (self.day, prior):
            Statics.objects.create(token=token, user=self.user, date=day, article_number_WB="1",
                                   total_clicks=4, total_basket=3, comments="keep", adv_expenses=7)
        first = block(1, self.period, openCount=0, orderSum="bad")
        first["statistic"]["past"] = {"period": before, "openCount": 17}
        second = block(2, self.period, openCount=10, cartCount=1, orderCount=2, orderSum=45)
        second["statistic"]["past"] = {"period": self.period, "openCount": 99}
        self.post.side_effect = [Response({"data": {"products": [first, second]}})]
        self.daily(token)
        self.assertEqual(self.post.call_args.kwargs["json"]["pastPeriod"], before)
        for day, clicks in ((self.day, 0), (prior, 17)):
            row = Statics.objects.get(token=token, date=day, article_number_WB="1")
            self.assertEqual((row.total_clicks, row.total_basket, row.comments, row.adv_expenses),
                             (clicks, 3, "keep", 7))
        self.assertEqual(Statics.objects.filter(token=token).count(), 3)
        state = coverage(UserWBToken.objects.get(pk=token.pk))
        self.assertEqual((state["expected_days"], state["observed_days"], state["returned"], state["incomplete"]),
                         (3, 2, 2, 1))

    def test_bad_rows_do_not_commit_any_part_of_batch(self):
        valid = block(1, self.period, openCount=7)
        invalid = [block(2, {"start": str(self.day-timedelta(days=1)), "end": str(self.day)}),
                   block(3, self.period), valid, {"product": {"nmId": 2}}, None]
        responses = [{"data": {"products": [valid, bad]}} for bad in invalid] + [{}, [], {"data": {}}]
        for seller, response in enumerate(responses, 1):
            with self.subTest(seller=seller):
                token = self.token(2, seller=seller)
                self.post.side_effect = [Response(response)]
                self.daily(token)
                job = HistorySync.objects.get(token=token)
                self.assertEqual((job.phase, job.checked, job.due), ("error", 0, None))
                self.assertFalse(Statics.objects.filter(token=token).exists())

    def test_same_seller_shared_limit_and_retry_only_failed_chunk(self):
        first, second = self.token(1001), self.token(5, seq=2)
        self.daily(first)
        self.daily(second)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(HistorySync.objects.get(token=second).checked, 0)
        self.now += timedelta(minutes=30)
        busy = Response({"detail": "too many requests"}, 429)
        busy.headers = {"X-Ratelimit-Retry": "2400"}
        self.post.side_effect = [busy]
        advance(first.pk)
        job = HistorySync.objects.get(token=first)
        self.assertEqual((job.phase, job.checked), ("daily", 1000))
        self.now += timedelta(minutes=30)
        advance(first.pk)
        self.assertEqual(self.post.call_count, 2)
        self.now += timedelta(minutes=11)
        self.post.side_effect = daily_response
        advance(first.pk)
        self.assertEqual(self.post.call_args.kwargs["json"]["nmIds"], [1001])
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(Statics.objects.filter(token=first).count(), 1001)
        self.assertEqual(HistorySync.objects.get(token=first).phase, "done")

    def test_read_disabled_and_access_revoked_before_second_request(self):
        with patch.dict(os.environ, GLADO_WB_READ="false"):
            token = self.token(1)
            self.daily(token)
            self.assertEqual(HistorySync.objects.get(token=token).phase, "access")
        self.post.assert_not_called()
        token = self.token(1001, seller=2)
        self.daily(token)
        UserWBToken.objects.filter(pk=token.pk).update(is_active=False)
        self.now += timedelta(minutes=30)
        advance(token.pk)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(HistorySync.objects.get(token=token).phase, "access")

    def test_manual_single_day_queues_daily_across_midnight(self):
        token = self.token(1001)
        start_history(token, token.articul_numbers, 1, str(self.day), str(self.day))
        self.assertEqual(self.post.call_args.args[0], wb_api.WB_FUNNEL_PRODUCTS_URL)
        self.assertEqual(len(self.post.call_args.kwargs["json"]["nmIds"]), 1000)
        self.assertNotIn("pastPeriod", self.post.call_args.kwargs["json"])
        self.now += timedelta(days=1)
        self.daily(token)
        job = HistorySync.objects.get(token=token)
        self.assertEqual(self.post.call_args.kwargs["json"]["nmIds"], [1001])
        self.assertEqual((job.phase, job.checked, job.end), ("daily", 0, self.day+timedelta(days=1)))
        for _ in range(2):
            self.now += timedelta(minutes=30)
            advance(token.pk)
        job.refresh_from_db()
        self.assertEqual((job.phase, job.checked, job.pending_daily), ("done", 1001, None))
        self.assertEqual(self.post.call_count, 4)

    def test_explicit_repair_includes_prior_days_if_daily_in_progress(self):
        token = self.token(1001)
        self.daily(token)
        self.now += timedelta(minutes=30)
        start_history(token, token.articul_numbers, 3, str(self.day-timedelta(days=2)), str(self.day))
        job = HistorySync.objects.get(token=token)
        self.assertEqual((job.phase, job.cursor_day, job.end), ("history", self.day-timedelta(days=1), self.day))
        self.assertEqual(self.post.call_args.args[0], wb_api.WB_FUNNEL_PRODUCTS_URL)
        self.assertEqual(Statics.objects.filter(token=token).count(), 1000)

    def test_repair_uses_paired_days_and_retries_partial_comparison_as_selected(self):
        token = self.token(2)
        def pair(url, **kw):
            body = kw["json"]
            result = daily_response(url, **kw)
            for item in result.data["data"]["products"]:
                if "pastPeriod" in body:
                    item["statistic"]["past"] = dict(period=body["pastPeriod"], openCount=41,
                                                     cartCount=3, orderCount=2, orderSum=5)
            if body["selectedPeriod"] == self.period:
                del result.data["data"]["products"][0]["statistic"]["past"]["orderSum"]
            return result
        self.post.side_effect = pair
        start_history(token, token.articul_numbers, 10, str(self.day-timedelta(days=9)), str(self.day))
        job = HistorySync.objects.get(token=token)
        self.assertEqual(job.cursor_day, self.day-timedelta(days=1))
        self.assertEqual(coverage(UserWBToken.objects.get(pk=token.pk))["returned"], 2)
        self.now = job.due
        self.post.side_effect = [Response({"detail": "busy"}, 429)]
        advance(token.pk)
        job.refresh_from_db()
        self.assertEqual(job.cursor_day, self.day-timedelta(days=1))
        self.post.side_effect = pair
        for _ in range(5):
            # The adaptive 429 cooldown includes a small random delay.
            self.now = job.due + timedelta(seconds=1)
            advance(token.pk)
            job.refresh_from_db()
        self.assertEqual((job.phase, job.checked, job.returned, job.observed_days), ("done", 2, 2, 20))
        self.assertIsNone(job.cursor_day)
        self.assertEqual(job.batch_returned, [])
        self.assertEqual(Statics.objects.filter(token=token).count(), 20)
        self.assertEqual(Statics.objects.filter(token=token, total_clicks=41).count(), 8)
        self.assertEqual(self.post.call_count, 7)

    def test_jam_daily_still_uses_csv(self):
        token = self.token(52)
        token.has_jem = True
        token.save(update_fields=["has_jem"])
        self.post.side_effect = [Response({"error": False})]
        self.daily(token)
        self.assertEqual(self.post.call_args.args[0], tasks.url_create_report)
        self.assertEqual(self.post.call_args.kwargs["json"]["reportType"], "DETAIL_HISTORY_REPORT")


class DailyFunnelHTTP(TestCase):
    def test_premium_from_loopback_simulator_to_database(self):
        cache.clear()
        self.addCleanup(cache.clear)
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(port=0, state_path=Path(directory)/"daily.db", control_key="daily-test-control")
            ids = list(range(101, 1601))
            server.store.value["cabinets"]["9001"]["products"] = [
                {"nmID": nm, "vendorCode": f"test-{nm}"} for nm in ids
            ]
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.dict(os.environ, WB_SIMULATOR_URL=f"http://127.0.0.1:{server.server_port}"):
                    user = User.objects.create_user(username="funnel-loopback", is_staff=True)
                    token = UserWBToken.objects.create(
                        user=user, token_name="Analytics", wb_api_token=issue_token(scopes=4, read_only=True),
                        articul_numbers=ids,
                    )
                    tasks.process_single_user_token.run(token.pk, 1)
                    self.assertEqual(len(server.store.value["journal"]), 1)
                    job = HistorySync.objects.get(token=token)
                    self.assertEqual((job.phase, job.observed_days, job.returned), ("daily", 1000, 1000))
                    with patch.object(timezone, "now", return_value=job.due):
                        tasks.continue_history.run(token.pk)
                    job.refresh_from_db()
                    self.assertEqual(len(server.store.value["journal"]), 2)
                    self.assertEqual((job.phase, job.observed_days, job.returned), ("done", 1500, 1500))
                    self.assertEqual(Statics.objects.filter(token=token).count(), 3000)
                    days = list(Statics.objects.filter(token=token, article_number_WB="101")
                                .order_by("date").values_list("date", "total_clicks"))
                    self.assertEqual(days, [(job.end-timedelta(days=1), 94), (job.end, 100)])
                    # A fresh seven-day import and a gap repair use the very same
                    # HTTP contract, including the unpaired oldest day.
                    for days, calls in ((7, 8), (2, 2)):
                        cache.clear()
                        before = len(server.store.value["journal"])
                        first = timezone.localdate()-timedelta(days=days)
                        start_history(token, ids, days, str(first) if days == 2 else None,
                                      str(job.end) if days == 2 else None)
                        job.refresh_from_db()
                        for _ in range(calls-1):
                            self.assertIsNotNone(job.due)
                            with patch.object(timezone, "now", return_value=job.due):
                                tasks.continue_history.run(token.pk)
                            job.refresh_from_db()
                        self.assertEqual(len(server.store.value["journal"])-before, calls)
                        self.assertEqual((job.phase, job.start, job.observed_days, job.returned),
                                         ("done", first, days*1500, 1500))
                        self.assertEqual(Statics.objects.filter(token=token).count(), 7*1500)
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=3)
