from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import ABTest
from .services import ab_test_usage, process_test, processing_lock
from .test_shared_limits import SharedLimitFixtures


class StopTestCases(SharedLimitFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.seed(self.tokens[0], 1)
        self.test = ABTest.objects.get()
        self.a = self.test.variants.create(name="A", position=1)
        self.b = self.test.variants.create(name="B", position=2)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def action(self, action, **data):
        return self.client.post(f"/api/frontend/tools/ab-tests/{self.test.pk}/actions/",
                                {"action": action, **data}, format="json")

    @patch("ab_tests.services.wb_request_logged")
    def test_stop_freezes_report_without_changing_gallery(self, wb):
        now = timezone.now()
        self.test.next_action_at = now
        self.test.final_action = "winner"
        self.test.save()
        self.test.intervals.create(variant=self.a, status="valid", views_delta=100, is_valid=True,
                                   started_at=now - timedelta(minutes=40), ended_at=now - timedelta(minutes=10))
        interval = self.test.intervals.create(variant=self.b, sequence_number=2, views_delta=40,
                                             started_at=now - timedelta(minutes=10))
        response = self.action("stop")
        self.assertEqual(response.status_code, 200, response.content)
        report = response.json()["test"]
        self.assertTrue(report["archived_at"])
        self.assertTrue(report["stopped_early"])
        self.assertIsNone(report["next_action_at"])
        self.assertIsNone(report["comparison"]["winner"])
        self.assertEqual(len(report["intervals"]), 2)
        self.assertEqual(ab_test_usage(self.owner)["used"], 0)
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        interval.refresh_from_db()
        self.assertEqual((self.a.total_views, self.b.total_views), (100, 0))
        self.assertFalse(interval.included_in_totals)
        self.assertEqual(process_test(self.test.pk)["skipped"], "inactive")
        for action in ("stop", "cancel", "complete", "resume", "exclude_variant", "include_interval"):
            self.assertEqual(self.action(action).status_code, 409)
        wb.assert_not_called()

    def test_busy_or_paused(self):
        with processing_lock(self.test.pk):
            self.assertEqual(self.action("stop").status_code, 409)
        self.test.status = ABTest.STATUS_PAUSED
        self.test.current_variant = self.a
        self.test.save()
        self.assertEqual(self.action("exclude_variant", variant_id=self.a.pk).status_code, 400)
        self.test.variants.create(name="C", position=3)
        response = self.action("exclude_variant", variant_id=self.a.pk)
        self.assertEqual(response.status_code, 200, response.content)
        self.test.refresh_from_db()
        self.assertEqual(self.test.status, ABTest.STATUS_PAUSED)
        self.assertEqual(self.test.current_variant, self.b)
        self.assertEqual(self.action("stop").status_code, 200)

    @patch("ab_tests.services.upload_variant_image")
    def test_completed_unarchived_can_install_but_cannot_rotate(self, upload):
        self.test.status = ABTest.STATUS_COMPLETED
        self.test.save()
        self.assertEqual(self.action("exclude_variant", variant_id=self.a.pk).status_code, 409)
        result = self.action("install_variant", variant_id=self.a.pk)
        self.assertEqual(result.status_code, 200, result.content)
        upload.assert_called_once_with(self.test, self.a)
        self.assertEqual(result.json()["test"]["status"], "completed")
