from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Subscription, UserProfile
from api_tokens.models import UserWBToken
from catalog.services import sync_token_catalog

from .automation import AutomationBlocked, ensure_automation_allowed
from .models import (
    AutomationPolicy,
    AutomationRun,
    Membership,
    Notification,
    NotificationDelivery,
    WorkspaceInvitation,
    WorkspaceTask,
)
from .services import claim_pending_workspace_invitations, get_or_create_personal_workspace
from .tasks import scan_operational_alerts, send_pending_notification_deliveries


User = get_user_model()


class WorkspaceSwitcherTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="multi-workspace", email="multi@example.test")
        UserProfile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.personal_workspace = get_or_create_personal_workspace(self.user)
        self.personal_token = UserWBToken.objects.create(
            user=self.user,
            token_name="Личный кабинет",
            wb_api_token="demo-wb-token-personal-workspace",
            articul_numbers=["10001"],
        )
        sync_token_catalog(self.personal_token)

        self.team_owner = User.objects.create_user(username="team-owner", email="team@example.test")
        UserProfile.objects.create(user=self.team_owner, email_verified_at=timezone.now())
        self.team_workspace = get_or_create_personal_workspace(self.team_owner)
        self.team_token = UserWBToken.objects.create(
            user=self.team_owner,
            token_name="Командный кабинет",
            wb_api_token="demo-wb-token-team-workspace",
            articul_numbers=["20002"],
        )
        sync_token_catalog(self.team_token)
        Membership.objects.create(
            workspace=self.team_workspace,
            user=self.user,
            role="analyst",
            invited_by=self.team_owner,
        )

        access_token = str(RefreshToken.for_user(self.user).access_token)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")

    def test_bootstrap_lists_desktops_and_scopes_tokens_to_active_workspace(self):
        response = self.client.get("/api/frontend/bootstrap/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["workspaces"]["can_switch"])
        self.assertEqual(len(payload["workspaces"]["items"]), 2)
        self.assertEqual(payload["workspaces"]["active_id"], self.team_workspace.id)
        self.assertEqual([item["token_name"] for item in payload["tokens"]["active"]], ["Командный кабинет"])

    def test_bootstrap_exposes_the_active_organization_plan_for_an_invited_member(self):
        Subscription.objects.create(
            user=self.user,
            plan="trial",
            is_active=True,
            end_date=timezone.now() + timedelta(days=7),
        )
        Subscription.objects.create(
            user=self.team_owner,
            plan="advanced",
            is_active=True,
            end_date=timezone.now() + timedelta(days=30),
        )

        response = self.client.get("/api/frontend/bootstrap/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["workspaces"]["active_id"], self.team_workspace.id)
        self.assertEqual(payload["user"]["subscription"]["plan"], "trial")
        self.assertEqual(payload["user"]["entitlements"]["plan"], "advanced")
        self.assertEqual(payload["user"]["entitlements"]["reason"], "workspace_subscription")

    def test_switch_persists_in_session_and_changes_visible_tokens(self):
        switched = self.client.post(
            "/api/frontend/workspaces/",
            {"workspace_id": self.personal_workspace.id},
            format="json",
        )
        refreshed = self.client.get("/api/frontend/bootstrap/")

        self.assertEqual(switched.status_code, 200)
        self.assertEqual(switched.json()["workspaces"]["active_id"], self.personal_workspace.id)
        self.assertEqual(refreshed.json()["workspaces"]["active_id"], self.personal_workspace.id)
        self.assertEqual([item["token_name"] for item in refreshed.json()["tokens"]["active"]], ["Личный кабинет"])

    def test_cannot_switch_to_workspace_without_membership(self):
        outsider = User.objects.create_user(username="outsider", email="outsider@example.test")
        UserProfile.objects.create(user=outsider)
        outsider_workspace = get_or_create_personal_workspace(outsider)

        response = self.client.post(
            "/api/frontend/workspaces/",
            {"workspace_id": outsider_workspace.id},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "forbidden")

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
        self.assertEqual(len(mail.outbox), 1)
        html_body = mail.outbox[0].alternatives[0].content
        self.assertIn("Проверка email", html_body)
        self.assertIn("Сообщение", html_body)
        self.assertIn("Открыть в GlaDO", html_body)
        self.assertIn("/brand/glado-symbol.png", html_body)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    @patch("workspaces.tasks.send_branded_email", side_effect=OSError("mail unavailable"))
    def test_failed_email_delivery_is_retried(self, send_mock):
        notification = Notification.objects.create(
            workspace=self.workspace,
            user=self.user,
            kind="email-retry-test",
            title="Повторная отправка",
            message="Сообщение",
            channels=["email"],
        )
        delivery = notification.deliveries.get(channel="email")

        first = send_pending_notification_deliveries(delivery_ids=[delivery.id])
        delivery.refresh_from_db()

        self.assertEqual(first["sent"], 0)
        self.assertEqual(delivery.status, "error")
        self.assertEqual(delivery.attempts, 1)

        send_mock.side_effect = None
        second = send_pending_notification_deliveries(delivery_ids=[delivery.id])
        delivery.refresh_from_db()

        self.assertEqual(second["sent"], 1)
        self.assertEqual(delivery.status, "sent")
        self.assertEqual(delivery.attempts, 2)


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
        self.cabinet.last_synced_at = timezone.now() - timedelta(hours=49)
        self.cabinet.save(update_fields=["last_synced_at"])
        first = scan_operational_alerts()
        second = scan_operational_alerts()

        self.assertEqual(first["created"], 1)
        self.assertEqual(second["created"], 0)
        self.assertEqual(Notification.objects.filter(kind=f"cabinet_stale_{self.cabinet.id}").count(), 1)

    def test_existing_two_hour_alert_is_updated_to_current_rule(self):
        self.cabinet.last_synced_at = timezone.now() - timedelta(hours=49)
        self.cabinet.save(update_fields=["last_synced_at"])
        alert = Notification.objects.create(
            workspace=self.workspace,
            user=self.user,
            kind=f"cabinet_stale_{self.cabinet.id}",
            title="Старое название",
            message="Успешной синхронизации не было более двух часов.",
            severity="warning",
            action_url="/tokens",
            metadata={"cabinet_id": self.cabinet.id},
        )

        result = scan_operational_alerts()

        alert.refresh_from_db()
        self.assertEqual(result["created"], 0)
        self.assertEqual(alert.title, f"Данные кабинета «{self.cabinet.name}» устарели")
        self.assertIn("Успешной синхронизации не было 49 ч.", alert.message)
        self.assertEqual(alert.metadata["last_synced_at"], self.cabinet.last_synced_at.isoformat())
        self.assertEqual(alert.metadata["elapsed_hours"], 49)
        self.assertEqual(alert.metadata["token_id"], self.token.id)

    def test_existing_two_hour_alert_is_resolved_when_sync_is_newer_than_48_hours(self):
        self.cabinet.last_synced_at = timezone.now() - timedelta(hours=24)
        self.cabinet.save(update_fields=["last_synced_at"])
        alert = Notification.objects.create(
            workspace=self.workspace,
            user=self.user,
            kind=f"cabinet_stale_{self.cabinet.id}",
            title=f"Данные кабинета «{self.cabinet.name}» устарели",
            message="Успешной синхронизации не было более двух часов.",
            severity="warning",
        )

        scan_operational_alerts()

        alert.refresh_from_db()
        self.assertEqual(alert.status, "resolved")
        self.assertIsNotNone(alert.resolved_at)

    def test_cabinet_is_not_stale_before_48_hours_and_alert_resolves_after_sync(self):
        self.cabinet.last_synced_at = timezone.now() - timedelta(hours=47, minutes=59)
        self.cabinet.save(update_fields=["last_synced_at"])

        result = scan_operational_alerts()

        self.assertEqual(result["created"], 0)
        self.assertFalse(Notification.objects.filter(kind=f"cabinet_stale_{self.cabinet.id}").exists())

        self.cabinet.last_synced_at = timezone.now() - timedelta(hours=49)
        self.cabinet.save(update_fields=["last_synced_at"])
        scan_operational_alerts()
        self.cabinet.last_synced_at = timezone.now()
        self.cabinet.save(update_fields=["last_synced_at"])
        scan_operational_alerts()

        alert = Notification.objects.get(kind=f"cabinet_stale_{self.cabinet.id}")
        self.assertEqual(alert.status, "resolved")

    def test_cabinet_becomes_stale_at_48_hours(self):
        self.cabinet.last_synced_at = timezone.now() - timedelta(hours=48)
        self.cabinet.save(update_fields=["last_synced_at"])

        result = scan_operational_alerts()

        self.assertEqual(result["created"], 1)
        self.assertTrue(Notification.objects.filter(kind=f"cabinet_stale_{self.cabinet.id}").exists())

    def test_recent_never_synced_cabinet_is_not_reported_as_stale(self):
        self.cabinet.last_synced_at = None
        self.cabinet.save(update_fields=["last_synced_at"])

        result = scan_operational_alerts()

        self.assertEqual(result["created"], 0)
        self.assertFalse(Notification.objects.filter(kind=f"cabinet_stale_{self.cabinet.id}").exists())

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


class WorkspaceManagementApiTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="team-owner",
            email="owner-team@example.test",
            password="Strong-pass-739!",
            is_superuser=True,
            is_staff=True,
        )
        UserProfile.objects.create(user=self.owner, email_verified_at=timezone.now())
        self.workspace = get_or_create_personal_workspace(self.owner)
        self.member = User.objects.create_user(
            username="team-member",
            email="member-team@example.test",
            password="Strong-pass-739!",
            is_staff=True,
        )
        UserProfile.objects.create(user=self.member, email_verified_at=timezone.now())
        self.member_membership = Membership.objects.create(
            workspace=self.workspace,
            user=self.member,
            role="analyst",
            invited_by=self.owner,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def test_product_actions_keep_article_and_required_token(self):
        article_id = "1194994295"
        token = UserWBToken.objects.create(
            user=self.owner,
            token_name="Товар для быстрых действий",
            wb_api_token="product-action-token",
            articul_numbers=[article_id],
            articles_synced_at=timezone.now(),
        )
        cabinet = sync_token_catalog(token)

        response = self.client.get(f"/api/frontend/products/{article_id}/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload["product"]["cabinets"],
            [{"id": cabinet.id, "token_id": token.id, "name": cabinet.name}],
        )
        from urllib.parse import parse_qs, urlsplit
        actions = {item["label"]: urlsplit(item["url"]) for item in payload["actions"]}
        self.assertEqual({name: parsed.path for name, parsed in actions.items()}, {
            "Воронка": "/statistics", "SEO": "/search-seo", "A/B-тест": "/ab-tests",
            "Карточка": "/product-cards", "Репрайсер": "/repricer", "Автобиддер": "/autobidder",
            "Экономика": "/unit-economics", "Заметки": "/rabochka", "Остатки": "/leftovers",
        })
        from datetime import timedelta
        for action in actions.values():
            self.assertEqual(parse_qs(action.query), {
                "article": [str(article_id)], "cabinet": [str(token.pk)],
                "workspace": [str(cabinet.workspace_id)], "period": ["7"],
                "date_from": [str(timezone.localdate() - timedelta(days=7))],
                "date_to": [str(timezone.localdate() - timedelta(days=1))],
            })

    def test_owner_can_create_update_and_delete_task(self):
        response = self.client.post(
            "/api/frontend/workspace/tasks/",
            {
                "title": "Проверить рекламу",
                "description": "Сверить ДРР по артикулам",
                "priority": "high",
                "assignee_id": self.member.id,
                "due_date": timezone.localdate().isoformat(),
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        task_id = response.json()["task"]["id"]
        self.assertEqual(WorkspaceTask.objects.get(pk=task_id).assignee, self.member)

        changed = self.client.patch(
            f"/api/frontend/workspace/tasks/{task_id}/",
            {"status": "done"},
            format="json",
        )
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()["task"]["status"], "done")
        self.assertIsNotNone(WorkspaceTask.objects.get(pk=task_id).completed_at)

        deleted = self.client.delete(f"/api/frontend/workspace/tasks/{task_id}/")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(WorkspaceTask.objects.filter(pk=task_id).exists())
        self.assertEqual(self.workspace.audit_events.filter(entity_type="workspace_task").count(), 3)

    def test_team_role_can_be_changed_and_member_removed(self):
        changed = self.client.patch(
            f"/api/frontend/workspace/members/{self.member_membership.id}/",
            {"role": "content_manager"},
            format="json",
        )
        self.assertEqual(changed.status_code, 200)
        self.member_membership.refresh_from_db()
        self.assertEqual(self.member_membership.role, "content_manager")

        removed = self.client.delete(f"/api/frontend/workspace/members/{self.member_membership.id}/")
        self.assertEqual(removed.status_code, 200)
        self.member_membership.refresh_from_db()
        self.assertFalse(self.member_membership.is_active)

    def test_registered_member_has_a_non_empty_name_and_matching_automatic_avatar(self):
        self.member.username = ""
        self.member.first_name = ""
        self.member.last_name = ""
        self.member.save(update_fields=["username", "first_name", "last_name"])

        response = self.client.get("/api/frontend/workspace/")

        self.assertEqual(response.status_code, 200)
        member = next(
            item for item in response.json()["members"] if item["user_id"] == self.member.id
        )
        self.assertEqual(member["name"], "member-team")
        self.assertEqual(member["avatar_initial"], "U")

    def test_unknown_email_creates_pending_invitation_instead_of_error(self):
        response = self.client.post(
            "/api/frontend/workspace/",
            {"email": "Future.Member@Example.Test", "role": "ads_manager"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        invitation = WorkspaceInvitation.objects.get(
            workspace=self.workspace,
            email="future.member@example.test",
        )
        self.assertEqual(invitation.role, "ads_manager")
        self.assertEqual(response.json()["invitation_result"]["status"], "pending")
        self.assertEqual(response.json()["pending_invitations"][0]["email"], invitation.email)
        self.assertEqual(response.json()["permissions"]["pending_invitations_count"], 1)

    @override_settings(WORKSPACE_TEAM_HARD_LIMIT=3)
    def test_team_limit_counts_owner_members_and_pending_invitations(self):
        first = self.client.post(
            "/api/frontend/workspace/",
            {"email": "reserved-seat@example.test", "role": "viewer"},
            format="json",
        )
        overflow = self.client.post(
            "/api/frontend/workspace/",
            {"email": "overflow-seat@example.test", "role": "viewer"},
            format="json",
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(overflow.status_code, 409)
        self.assertEqual(overflow.json()["code"], "team_members_limit")
        self.assertEqual(overflow.json()["team_seats_used"], 3)
        self.assertEqual(overflow.json()["team_members_limit"], 3)
        self.assertFalse(
            WorkspaceInvitation.objects.filter(email="overflow-seat@example.test").exists()
        )

    @override_settings(WORKSPACE_TEAM_HARD_LIMIT=3)
    def test_reserved_invitation_can_be_accepted_at_the_limit(self):
        invited = User.objects.create_user(
            username="reserved-user",
            email="reserved-user@example.test",
            password="Strong-pass-739!",
        )
        UserProfile.objects.create(user=invited, email_verified_at=timezone.now())
        invitation = WorkspaceInvitation.objects.create(
            workspace=self.workspace,
            email=invited.email,
            role="viewer",
            invited_by=self.owner,
        )

        accepted = claim_pending_workspace_invitations(invited)

        invitation.refresh_from_db()
        self.assertEqual(len(accepted), 1)
        self.assertFalse(invitation.is_active)
        self.assertTrue(
            Membership.objects.filter(
                workspace=self.workspace,
                user=invited,
                is_active=True,
            ).exists()
        )

    @override_settings(WORKSPACE_TEAM_HARD_LIMIT=2)
    def test_legacy_overbooked_invitation_is_not_accepted(self):
        invited = User.objects.create_user(
            username="overbooked-user",
            email="overbooked-user@example.test",
            password="Strong-pass-739!",
        )
        UserProfile.objects.create(user=invited, email_verified_at=timezone.now())
        invitation = WorkspaceInvitation.objects.create(
            workspace=self.workspace,
            email=invited.email,
            role="viewer",
            invited_by=self.owner,
        )

        accepted = claim_pending_workspace_invitations(invited)

        invitation.refresh_from_db()
        self.assertEqual(accepted, [])
        self.assertTrue(invitation.is_active)
        self.assertFalse(
            Membership.objects.filter(
                workspace=self.workspace,
                user=invited,
                is_active=True,
            ).exists()
        )

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        FRONTEND_URL="https://frontend.example.test",
    )
    @patch("workspaces.tasks.send_pending_notification_deliveries.delay")
    def test_pending_invitation_queues_and_sends_branded_email(self, dispatch_mock):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                "/api/frontend/workspace/",
                {"email": "invitee@example.test", "role": "content_manager"},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["invitation_result"]["email_queued"])
        invitation = WorkspaceInvitation.objects.get(email="invitee@example.test")
        delivery = NotificationDelivery.objects.get(
            notification__kind="workspace_invitation_email",
            destination=invitation.email,
        )
        dispatch_mock.assert_called_once_with(delivery_ids=[delivery.id])

        result = send_pending_notification_deliveries(delivery_ids=[delivery.id])

        delivery.refresh_from_db()
        self.assertEqual(result["sent"], 1)
        self.assertEqual(delivery.status, "sent")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertIn(self.workspace.name, message.subject)
        self.assertEqual(message.to, ["invitee@example.test"])
        self.assertIn(
            "https://frontend.example.test/register?email=invitee%40example.test",
            message.body,
        )
        html_body = message.alternatives[0].content
        self.assertIn("Вас пригласили в GlaDO", html_body)
        self.assertIn("Принять приглашение", html_body)
        self.assertIn("Контент-менеджер", html_body)
        self.assertIn("/brand/glado-symbol.png", html_body)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        FRONTEND_URL="https://frontend.example.test",
    )
    def test_reinviting_replaces_an_unsent_email_with_the_current_role(self):
        first = self.client.post(
            "/api/frontend/workspace/",
            {"email": "repeat@example.test", "role": "viewer"},
            format="json",
        )
        second = self.client.post(
            "/api/frontend/workspace/",
            {"email": "repeat@example.test", "role": "ads_manager"},
            format="json",
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        deliveries = list(
            NotificationDelivery.objects.filter(destination="repeat@example.test").order_by("id")
        )
        self.assertEqual([item.status for item in deliveries], ["skipped", "queued"])

        result = send_pending_notification_deliveries()

        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Менеджер рекламы", mail.outbox[0].alternatives[0].content)

    @patch(
        "workspaces.tasks.send_pending_notification_deliveries.delay",
        side_effect=RuntimeError("broker unavailable"),
    )
    def test_invitation_stays_queued_when_immediate_dispatch_is_unavailable(self, _dispatch_mock):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                "/api/frontend/workspace/",
                {"email": "queued@example.test", "role": "viewer"},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        delivery = NotificationDelivery.objects.get(destination="queued@example.test")
        self.assertEqual(delivery.status, "queued")
        self.assertEqual(delivery.attempts, 0)

    def test_registered_user_is_redirected_from_empty_personal_workspace_to_invited_team(self):
        user = User.objects.create_user(
            username="existing-worker",
            email="existing-worker@example.test",
            password="Strong-pass-739!",
        )
        UserProfile.objects.create(user=user, email_verified_at=timezone.now())
        personal_workspace = get_or_create_personal_workspace(user)

        response = self.client.post(
            "/api/frontend/workspace/",
            {"email": user.email, "role": "analyst"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["invitation_result"]["status"], "member")
        self.assertNotEqual(personal_workspace, self.workspace)
        self.assertEqual(get_or_create_personal_workspace(user), self.workspace)

    def test_pending_invitation_can_be_updated_and_cancelled(self):
        invitation = WorkspaceInvitation.objects.create(
            workspace=self.workspace,
            email="pending@example.test",
            role="viewer",
            invited_by=self.owner,
        )

        changed = self.client.patch(
            f"/api/frontend/workspace/invitations/{invitation.id}/",
            {"role": "content_manager"},
            format="json",
        )
        self.assertEqual(changed.status_code, 200)
        invitation.refresh_from_db()
        self.assertEqual(invitation.role, "content_manager")

        cancelled = self.client.delete(f"/api/frontend/workspace/invitations/{invitation.id}/")
        self.assertEqual(cancelled.status_code, 200)
        invitation.refresh_from_db()
        self.assertFalse(invitation.is_active)
        self.assertEqual(cancelled.json()["pending_invitations"], [])

    def test_viewer_cannot_create_or_change_tasks(self):
        task = WorkspaceTask.objects.create(
            workspace=self.workspace,
            title="Только чтение",
            created_by=self.owner,
            assignee=self.member,
        )
        self.member_membership.role = "viewer"
        self.member_membership.save(update_fields=["role"])
        self.client.force_authenticate(self.member)

        created = self.client.post(
            "/api/frontend/workspace/tasks/",
            {"title": "Нельзя создать"},
            format="json",
        )
        changed = self.client.patch(
            f"/api/frontend/workspace/tasks/{task.id}/",
            {"status": "done"},
            format="json",
        )

        self.assertEqual(created.status_code, 403)
        self.assertEqual(changed.status_code, 403)

    def test_workspace_returns_and_resolves_operational_alerts(self):
        alert = Notification.objects.create(
            workspace=self.workspace,
            user=self.owner,
            kind="manual-check",
            title="Проверить кабинет",
            message="Нужна проверка синхронизации",
            severity="warning",
        )

        workspace_response = self.client.get("/api/frontend/workspace/")
        self.assertEqual(workspace_response.status_code, 200)
        self.assertEqual(workspace_response.json()["alerts"][0]["id"], alert.id)

        resolved = self.client.patch(
            f"/api/frontend/workspace/alerts/{alert.id}/",
            {"status": "resolved"},
            format="json",
        )

        self.assertEqual(resolved.status_code, 200)
        alert.refresh_from_db()
        self.assertEqual(alert.status, "resolved")
        self.assertIsNotNone(alert.resolved_at)
        self.assertEqual(resolved.json()["alerts"], [])

    def test_dashboard_refresh_recalculates_operational_alerts_immediately(self):
        token = UserWBToken.objects.create(
            user=self.owner,
            token_name="Dashboard cabinet",
            wb_api_token="dashboard-alert-refresh-token",
            articul_numbers=["10001"],
            articles_synced_at=timezone.now(),
            initial_sync_status="completed",
        )
        cabinet = sync_token_catalog(token)
        cabinet.last_synced_at = timezone.now() - timedelta(hours=49)
        cabinet.save(update_fields=["last_synced_at"])
        kind = f"cabinet_stale_{cabinet.id}"

        workspace_response = self.client.get("/api/frontend/workspace/")
        stale_response = self.client.get("/api/frontend/dashboard/")

        self.assertEqual(workspace_response.status_code, 200)
        workspace_alert = next(item for item in workspace_response.json()["alerts"] if item["kind"] == kind)
        self.assertIn("49 ч", workspace_alert["message"])
        self.assertEqual(workspace_alert["token_id"], token.id)
        self.assertTrue(workspace_alert["can_sync_missing"])
        self.assertFalse(workspace_alert["can_resolve"])
        self.assertEqual(stale_response.status_code, 200)
        self.assertTrue(any(item["kind"] == kind for item in stale_response.json()["attention"]))
        self.assertFalse(Notification.objects.filter(workspace=self.workspace, kind=kind).exists())

        scan_operational_alerts()
        alert = Notification.objects.get(workspace=self.workspace, kind=kind)

        cabinet.last_synced_at = timezone.now()
        cabinet.save(update_fields=["last_synced_at"])
        fresh_response = self.client.get("/api/frontend/dashboard/")

        self.assertEqual(fresh_response.status_code, 200)
        self.assertFalse(any(item["kind"] == kind for item in fresh_response.json()["attention"]))
        alert.refresh_from_db()
        self.assertEqual(alert.status, "new")
        self.assertIsNone(alert.resolved_at)
