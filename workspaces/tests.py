from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import UserProfile
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog

from .automation import AutomationBlocked, ensure_automation_allowed
from .models import AutomationPolicy, AutomationRun, Notification, NotificationDelivery
from .services import get_or_create_personal_workspace
from .tasks import scan_operational_alerts, send_pending_notification_deliveries


User = get_user_model()


class NotificationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="workspace-user", email="owner@example.test")
        UserProfile.objects.create(user=self.user)
        self.workspace = get_or_create_personal_workspace(self.user)

    def test_delivery_rows_are_created_only_for_external_channels(self):
        notification = Notification.objects.create(
            workspace=self.workspace,
            user=self.user,
            kind="test",
            title="Проверка",
            message="Сообщение",
            channels=["in_app", "email", "telegram"],
            metadata={"telegram_chat_id": "12345"},
        )

        deliveries = {item.channel: item.destination for item in notification.deliveries.all()}
        self.assertEqual(deliveries, {"email": "owner@example.test", "telegram": "12345"})

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_pending_email_delivery_is_sent_idempotently(self):
        notification = Notification.objects.create(
            workspace=self.workspace,
            user=self.user,
            kind="email-test",
            title="Проверка email",
            message="Сообщение",
            channels=["email"],
        )

        first = send_pending_notification_deliveries()
        second = send_pending_notification_deliveries()

        delivery = NotificationDelivery.objects.get(notification=notification, channel="email")
        self.assertEqual(delivery.status, "sent")
        self.assertEqual(first["sent"], 1)
        self.assertEqual(second["processed"], 0)


class OperationalSafetyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="automation-owner", email="owner@example.test")
        UserProfile.objects.create(user=self.user)
        self.workspace = get_or_create_personal_workspace(self.user)
        self.token = UserWBToken.objects.create(
            user=self.user,
            token_name="Основной",
            wb_api_token="demo-wb-token-safety",
            articul_numbers=["10001"],
            articles_synced_at=timezone.now() - timedelta(hours=3),
        )
        self.cabinet = sync_token_catalog(self.token)
        self.policy = AutomationPolicy.objects.create(
            workspace=self.workspace,
            cabinet=self.cabinet,
            automation_type="repricer",
            kill_switch=True,
        )

    def test_kill_switch_blocks_real_changes_but_allows_preview(self):
        ensure_automation_allowed(self.policy, dry_run=True)
        with self.assertRaisesMessage(AutomationBlocked, "Глобальный стоп"):
            ensure_automation_allowed(self.policy, dry_run=False)

    def test_stale_cabinet_alert_is_created_once(self):
        first = scan_operational_alerts()
        second = scan_operational_alerts()

        self.assertEqual(first["created"], 1)
        self.assertEqual(second["created"], 0)
        self.assertEqual(Notification.objects.filter(kind=f"cabinet_stale_{self.cabinet.id}").count(), 1)

    def test_step_and_value_limits_block_real_change(self):
        self.policy.kill_switch = False
        self.policy.min_value = 100
        self.policy.max_value = 200
        self.policy.max_step_percent = 5
        self.policy.save()

        with self.assertRaisesMessage(AutomationBlocked, "минимального лимита"):
            ensure_automation_allowed(self.policy, dry_run=False, target_values=[99])
        with self.assertRaisesMessage(AutomationBlocked, "максимально допустимый шаг"):
            ensure_automation_allowed(self.policy, dry_run=False, change_percent=6, target_values=[150])

    def test_daily_limit_includes_already_applied_changes(self):
        self.policy.kill_switch = False
        self.policy.max_step_percent = 20
        self.policy.max_daily_change_percent = 10
        self.policy.anomaly_threshold_percent = 50
        self.policy.confirmation_threshold_percent = 50
        self.policy.save()
        AutomationRun.objects.create(
            policy=self.policy,
            entity_id="10001",
            before={"price": 100},
            after={"price": 106},
            status="applied",
        )

        with self.assertRaisesMessage(AutomationBlocked, "суточного лимита"):
            ensure_automation_allowed(
                self.policy,
                dry_run=False,
                change_percent=5,
                entity_changes=[{"entity_id": "10001", "percent": 5}],
            )

    def test_anomaly_enables_kill_switch(self):
        self.policy.kill_switch = False
        self.policy.anomaly_threshold_percent = 25
        self.policy.save()

        with self.assertRaisesMessage(AutomationBlocked, "аварийно остановлена"):
            ensure_automation_allowed(self.policy, dry_run=False, change_percent=30)

        self.policy.refresh_from_db()
        self.assertTrue(self.policy.kill_switch)
