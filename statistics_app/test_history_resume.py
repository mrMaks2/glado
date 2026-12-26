from unittest.mock import patch
from django.test import SimpleTestCase
from . import tasks


class HistoryValues(SimpleTestCase):
    def test_explicit_zero_partial_and_absent_day(self):
        rows = [tasks._funnel_row(15, "2026-12-01",
                                  {"openCount": 0, "cartCount": 0, "orderCount": 0, "orderSum": 0}),
                tasks._funnel_row(15, "2026-12-03", {"openCount": 5, "cartCount": 2.5, "orderSum": "bad"})]
        self.assertEqual([r["dt"] for r in rows], ["2026-12-01", "2026-12-03"])
        for key in ("ordersCount", "ordersSumRub", "addToCartCount"):
            self.assertEqual(rows[0][key], 0)
            self.assertIsNone(rows[1][key])
        self.assertEqual(rows[1]["openCardCount"], 5)

    def test_dispatch_progress(self):
        with patch.object(tasks, "get_batch_processing_status", return_value={"processed_tokens": 10, "total_tokens": 10}):
            self.assertEqual(tasks.get_batch_processing_metrics.run()["progress_percentage"], 100)


import base64
import json
import time
from datetime import timedelta
from types import SimpleNamespace
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from accounts.models import User
from api_tokens.models import UserWBToken
from api_tokens.services import reconcile_stale_token_sync
from common import wb_api
from .history_sync import advance, start_history
from .models import HistorySync, Statics


def synthetic(seller, seq=1, scopes=4):
    raw = json.dumps(dict(sid=str(seller), acc=1, t=False, s=scopes, id=seq, exp=4102444800)).encode()
    return "a." + base64.urlsafe_b64encode(raw).decode().rstrip("=") + ".synthetic"


class Response:
    headers = {}

    def __init__(self, data, status=200):
        self.data, self.status = data, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **kw):
        return self.data

    async def read(self):
        return self.data


class HistoryResume(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="history-local", is_staff=True)
        self.now = timezone.now()
        clock = SimpleNamespace(monotonic=time.monotonic, monotonic_ns=time.monotonic_ns,
                                time=lambda: self.now.timestamp(), sleep=time.sleep)
        self.enterContext(patch.object(wb_api, "time", clock))
        self.enterContext(patch.object(timezone, "now", side_effect=lambda: self.now))
        self.enterContext(patch("common.wb_transport.simulator_url", return_value=""))
        self.post = self.enterContext(patch("aiohttp.ClientSession.post", side_effect=self.respond))
        # Only the local, mocked history transport is allowed in these unit tests.
        self.read_gate = self.enterContext(patch("statistics_app.history_sync.wb_access", return_value=True))
        self.visits = []

    def test_history_read_disabled_stops_before_transport(self):
        self.read_gate.return_value = False
        token = self.token(1)
        start_history(token, token.articul_numbers, 7, None, None)
        self.assertEqual(HistorySync.objects.get(token=token).phase, "access")
        self.post.assert_not_called()

    def respond(self, url, **kw):
        ids = kw["json"]["nmIds"]
        self.visits.extend(ids)
        return Response({"data": {"products": [
            {"product": {"nmId": n}, "statistic": {"selected": {
                "period": kw["json"]["selectedPeriod"], "openCount": 0, "orderSum": 10.01}}}
            for n in ids]}})

    def token(self, size, seller=99, seq=1):
        return UserWBToken.objects.create(user=self.user, token_name=f"shop-{size}-{seq}",
            wb_api_token=synthetic(seller, seq), token_permissions=["Аналитика"],
            articul_numbers=list(range(1, size+1)), initial_sync_status="running", initial_sync_started_at=self.now)

    def test_seller_wide_data_does_not_add_products_outside_the_token_catalog(self):
        from asgiref.sync import async_to_sync

        token = self.token(2)
        day = timezone.localdate().isoformat()
        sales = {(day, nm): {"count": 1, "sum": 50} for nm in ("1", "2", "3")}
        save = async_to_sync(tasks.save_user_stats_to_db_async)
        for allowed in ([1, "2"], ["4"]):
            self.assertTrue(save([], [], [], [], {}, {3: ["other", "", "Outside"]}, token.token_name,
                                 self.user.pk, token.pk, day, day, sales, {}, allowed_articles=allowed))
        self.assertCountEqual(Statics.objects.filter(token=token).values_list("article_number_WB", flat=True),
                              ["1", "2"])

    @patch("aiohttp.ClientSession.get")
    def test_jem_report_covers_only_the_tokens_allowance(self, get):
        from io import BytesIO
        from zipfile import ZipFile
        from accounts.models import Subscription

        self.user.is_staff = False
        self.user.save(update_fields=["is_staff"])
        Subscription.objects.create(user=self.user, plan="beginner", end_date=self.now + timedelta(days=10))
        token = self.token(501)
        token.has_jem = True
        token.save(update_fields=["has_jem"])
        self.post.side_effect = lambda *a, **kw: Response({"error": False})
        start_history(token, token.articul_numbers, 30, None, None)
        job = HistorySync.objects.get(token=token)
        self.assertEqual((job.phase, job.requested, len(job.articles)), ("poll", 501, 500))
        payload = self.post.call_args.kwargs["json"]
        self.assertEqual(payload["reportType"], "DETAIL_HISTORY_REPORT")
        self.assertEqual(payload["params"]["nmIDs"], list(range(1, 501)))
        self.assertEqual(payload["params"]["startDate"], (timezone.localdate() - timedelta(days=30)).isoformat())

        archive = BytesIO()
        with ZipFile(archive, "w") as report:
            report.writestr("history.csv", "nmID,dt,openCardCount,addToCartCount,ordersCount,ordersSumRub\n"
                            f"500,{job.end},18,3,1,199.99\n")
        get.side_effect = [Response({"data": [{"id": str(job.report_id), "status": "SUCCESS"}]}),
                           Response(archive.getvalue())]
        self.now += timedelta(hours=1)
        advance(token.pk)
        job.refresh_from_db()
        self.assertEqual(job.phase, "download")
        self.now += timedelta(hours=1)
        advance(token.pk)
        job.refresh_from_db()
        self.assertEqual((job.phase, job.checked, job.returned), ("done", 500, 1))
        self.assertEqual(Statics.objects.get(token=token, article_number_WB="500").total_clicks, 18)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(get.call_count, 2)

    @patch("statistics_app.history_sync.advance")
    def test_changing_jem_replaces_pending_request_with_same_token(self, _advance):
        from .history_sync import coverage

        token = self.token(21)
        for jem in (False, True, False):
            token.has_jem = jem
            token.save(update_fields=["has_jem"])
            token.refresh_from_db()
            self.assertIsNone(coverage(token))
            start_history(token, token.articul_numbers, 30 if jem else 7, None, None)
            token.refresh_from_db()
            job = token.history_sync
            self.assertEqual(bool(job.report_id), jem)
            self.assertEqual(job.phase, "create" if jem else "history")
            self.assertEqual(job.articles, token.articul_numbers)
            self.assertEqual(job.start, timezone.localdate() - timedelta(days=30 if jem else 7))
            self.assertEqual(coverage(token)["eligible"], 21)

    def test_virtual_clock_real_limiter_and_durable_cursor(self):
        for size in (1, 100, 500, 1000, 1001, 1500, 1501, 2000):
            with self.subTest(size=size):
                self.visits.clear()
                token = self.token(size, seller=size)
                start_history(token, token.articul_numbers, 7, None, None)
                batches = [token.articul_numbers[:1000]] * 7
                if size > 1000:
                    batches.extend([token.articul_numbers[1000:]] * 7)
                for step in range(1, len(batches)):
                    self.assertEqual(len(self.visits), sum(map(len, batches[:step])))
                    self.assertEqual(advance(token.pk), "Not due")
                    self.now += timedelta(minutes=30)
                    self.assertFalse(reconcile_stale_token_sync(token))
                    tasks.continue_history.run(token.pk)
                job = HistorySync.objects.get(token=token)
                self.assertEqual((job.phase, job.checked, job.returned), ("done", size, size))
                self.assertEqual(self.visits, [nm for batch in batches for nm in batch])
                self.assertEqual(job.observed_days, size*7)
                self.assertEqual(Statics.objects.filter(token=token, total_clicks=0, total_basket=None).count(), size * 7)
                self.assertEqual(advance(token.pk), "Not due")

    def test_two_credentials_same_seller_empty_and_revocation(self):
        a,b = self.token(1),self.token(21,seq=2)
        start_history(a,a.articul_numbers,7,None,None)
        start_history(b,b.articul_numbers,7,None,None)
        self.assertEqual(self.visits, [1])
        self.assertEqual(HistorySync.objects.get(token=b).checked, 0)
        self.now += timedelta(minutes=30)
        self.post.side_effect = lambda *a, **k: Response({"data": {"products": []}})
        advance(b.pk)
        job = HistorySync.objects.get(token=b)
        self.assertEqual((job.checked,job.returned), (0,0))
        UserWBToken.objects.filter(pk=b.pk).update(is_active=False)
        self.now += timedelta(minutes=30)
        advance(b.pk)
        job.refresh_from_db()
        self.assertEqual(job.phase, "access")
        self.assertEqual(self.post.call_count, 2)

    def test_partial_does_not_replace_notes_or_unknown_fields_with_zero(self):
        a = self.token(1)
        Statics.objects.create(token=a,user=self.user,date=timezone.localdate()-timedelta(days=1),
            article_number_WB="1",comments="keep",total_clicks=4,total_basket=3,adv_expenses=5)
        start_history(a,a.articul_numbers,7,None,None)
        row = Statics.objects.get(token=a)
        self.assertEqual((row.comments,row.total_clicks,row.total_basket,row.adv_expenses),("keep",0,3,5))
        self.now += timedelta(minutes=30)
        self.post.side_effect = lambda *a, **k: Response({"data": {"products": []}})
        start_history(a,a.articul_numbers,7,None,None)
        row.refresh_from_db()
        self.assertEqual(row.total_basket,3)

    def test_rejection_and_malformed_are_not_empty_success(self):
        for status,phase in ((403,"access"),(200,"error")):
            token = self.token(status,seller=status)
            self.post.side_effect = lambda *a,**kw: Response({"detail":"invalid"},status)
            start_history(token,token.articul_numbers,7,None,None)
            self.assertEqual(HistorySync.objects.get(token=token).phase,phase)
            token.refresh_from_db()
            self.assertEqual(token.initial_sync_status,"failed")

    def test_empty_success_is_not_report_readiness(self):
        from accounts.models import ProductJourneyEvent
        a = self.token(1)
        self.post.side_effect = lambda *a, **k: Response({"data": {"products": []}})
        start_history(a, a.articul_numbers, 7, None, None)
        for _ in range(6):
            self.now += timedelta(minutes=30)
            advance(a.pk)
        self.assertEqual(HistorySync.objects.get(token=a).phase, "done")
        self.assertFalse(ProductJourneyEvent.objects.filter(event="sync_ready", user=self.user).exists())

    def test_trial_owner_loaded_via_organization_gets_first_report_and_expiry_stops_reads(self):
        from accounts.models import Subscription
        from catalog.services import sync_token_catalog
        self.user.is_staff = False
        self.user.save(update_fields=["is_staff"])
        Subscription.objects.create(user=self.user, plan="trial", is_active=True,
                                    end_date=self.now+timedelta(days=14))
        a = self.token(1)
        a.wb_api_token = synthetic(99, scopes=6)
        a.articles_synced_at = self.now
        a.save()
        sync_token_catalog(a)
        with patch.object(tasks, "get_product_cart_list_async_with_retry") as content:
            tasks.process_single_user_token.run(a.pk, 7)
            content.assert_not_awaited()
        self.assertEqual(self.visits, [1])
        for _ in range(6):
            self.now += timedelta(minutes=30)
            advance(a.pk)
        self.assertEqual(HistorySync.objects.get(token=a).phase, "done")
        a.refresh_from_db()
        self.assertEqual(a.initial_sync_status, "completed")
        self.now += timedelta(days=15)
        tasks.process_single_user_token.run(a.pk, 7)
        self.assertEqual(self.visits, [1]*7)
