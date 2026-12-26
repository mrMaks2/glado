from datetime import timedelta
from unittest.mock import Mock, patch

from accounts.models import Subscription
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from workspaces.services import get_or_create_personal_workspace

from .models import (
    SubscriptionExpiryNotice,
    SupportConversation,
    SupportMessage,
    SupportReadState,
    SupportTelegramDelivery,
)
from .tasks import (
    notify_expiring_subscriptions,
    send_pending_support_telegram_deliveries,
)


User = get_user_model()


class SupportChatApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="customer",
            email="customer@example.test",
            password="password",
        )
        self.other_user = User.objects.create_user(
            username="other",
            email="other@example.test",
            password="password",
        )
        self.superuser = User.objects.create_superuser(
            username="support",
            email="support@example.test",
            password="password",
        )
        get_or_create_personal_workspace(self.user)
        get_or_create_personal_workspace(self.other_user)
        self.client = APIClient()

    def authenticate(self, user):
        self.client.force_authenticate(user=user)

    @patch("support_chat.api.dispatch_support_telegram_delivery")
    def test_customer_creates_conversation_with_durable_telegram_delivery(
        self,
        dispatch_mock,
    ):
        self.authenticate(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                "/api/frontend/support/conversations/",
                {
                    "subject": "Не обновляются остатки",
                    "message": "Помогите проверить кабинет.",
                },
                format="json",
            )

        self.assertEqual(response.status_code, 201)
        conversation = SupportConversation.objects.get()
        message = conversation.messages.get()
        delivery = SupportTelegramDelivery.objects.get(message=message)
        self.assertEqual(conversation.requester, self.user)
        self.assertEqual(conversation.status, "waiting_support")
        self.assertEqual(message.author_role, "customer")
        self.assertEqual(delivery.status, "queued")
        dispatch_mock.assert_called_once_with(delivery.id)

    def test_customer_cannot_read_another_customers_conversation(self):
        conversation = SupportConversation.objects.create(
            requester=self.other_user,
            subject="Чужое обращение",
            status="waiting_support",
            last_message_at="2026-07-24T12:00:00Z",
        )
        self.authenticate(self.user)

        response = self.client.get(
            f"/api/frontend/support/conversations/{conversation.id}/messages/"
        )

        self.assertEqual(response.status_code, 404)

    def test_superuser_sees_all_conversations_and_can_reply(self):
        conversation = SupportConversation.objects.create(
            requester=self.user,
            subject="Вопрос по тарифу",
            status="waiting_support",
            last_message_at="2026-07-24T12:00:00Z",
        )
        SupportMessage.objects.create(
            conversation=conversation,
            sender=self.user,
            author_role="customer",
            body="Как сменить тариф?",
        )
        self.authenticate(self.superuser)

        listed = self.client.get("/api/frontend/support/conversations/")
        replied = self.client.post(
            f"/api/frontend/support/conversations/{conversation.id}/messages/",
            {"message": "Откройте раздел «Тариф и платежи»."},
            format="json",
        )

        self.assertEqual(listed.status_code, 200)
        self.assertTrue(listed.json()["is_support"])
        self.assertEqual(listed.json()["conversations"][0]["unread_count"], 1)
        self.assertEqual(replied.status_code, 201)
        conversation.refresh_from_db()
        self.assertEqual(conversation.status, "waiting_user")
        self.assertEqual(conversation.messages.last().author_role, "support")
        self.assertFalse(
            SupportTelegramDelivery.objects.filter(
                message=conversation.messages.last()
            ).exists()
        )

    def test_read_state_is_independent_for_each_superuser(self):
        second_superuser = User.objects.create_superuser(
            username="support-two",
            email="support-two@example.test",
            password="password",
        )
        conversation = SupportConversation.objects.create(
            requester=self.user,
            subject="Диагностика",
            status="waiting_support",
            last_message_at="2026-07-24T12:00:00Z",
        )
        message = SupportMessage.objects.create(
            conversation=conversation,
            sender=self.user,
            author_role="customer",
            body="Сообщение",
        )
        self.authenticate(self.superuser)

        response = self.client.get(
            f"/api/frontend/support/conversations/{conversation.id}/messages/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            SupportReadState.objects.get(
                conversation=conversation,
                user=self.superuser,
            ).last_read_message,
            message,
        )
        self.assertFalse(
            SupportReadState.objects.filter(
                conversation=conversation,
                user=second_superuser,
            ).exists()
        )

    def test_unread_summary_tracks_support_messages_for_customer(self):
        conversation = SupportConversation.objects.create(
            requester=self.user,
            subject="Unread reply",
            status="waiting_user",
            last_message_at="2026-07-24T12:00:00Z",
        )
        SupportMessage.objects.create(
            conversation=conversation,
            sender=self.superuser,
            author_role="support",
            body="Support reply",
        )
        self.authenticate(self.user)

        unread = self.client.get("/api/frontend/support/unread/")
        self.client.get(
            f"/api/frontend/support/conversations/{conversation.id}/messages/"
        )
        read = self.client.get("/api/frontend/support/unread/")

        self.assertEqual(unread.status_code, 200)
        self.assertTrue(unread.json()["has_unread"])
        self.assertEqual(read.status_code, 200)
        self.assertFalse(read.json()["has_unread"])

    def test_unread_summary_tracks_customer_messages_for_each_superuser(self):
        conversation = SupportConversation.objects.create(
            requester=self.user,
            subject="Unread customer message",
            status="waiting_support",
            last_message_at="2026-07-24T12:00:00Z",
        )
        SupportMessage.objects.create(
            conversation=conversation,
            sender=self.user,
            author_role="customer",
            body="Customer message",
        )
        self.authenticate(self.superuser)

        unread = self.client.get("/api/frontend/support/unread/")
        self.client.get(
            f"/api/frontend/support/conversations/{conversation.id}/messages/"
        )
        read = self.client.get("/api/frontend/support/unread/")

        self.assertTrue(unread.json()["has_unread"])
        self.assertFalse(read.json()["has_unread"])

    def test_customer_cannot_resolve_conversation(self):
        conversation = SupportConversation.objects.create(
            requester=self.user,
            subject="Вопрос",
            status="waiting_support",
            last_message_at="2026-07-24T12:00:00Z",
        )
        self.authenticate(self.user)

        response = self.client.patch(
            f"/api/frontend/support/conversations/{conversation.id}/",
            {"status": "resolved"},
            format="json",
        )

        self.assertEqual(response.status_code, 403)


class SupportTelegramTaskTests(TestCase):
    @override_settings(
        TELEGRAM_BOT_TOKEN="bot-token",
        TELEGRAM_SUPPORT_CHAT_ID="-100123456",
        FRONTEND_URL="https://stg.glado.systems",
    )
    @patch("support_chat.tasks.requests.post")
    def test_pending_delivery_is_sent_once_with_support_link(self, post_mock):
        post_mock.return_value = Mock()
        post_mock.return_value.raise_for_status.return_value = None
        user = User.objects.create_user(
            username="telegram-customer",
            email="telegram@example.test",
        )
        workspace = get_or_create_personal_workspace(user)
        conversation = SupportConversation.objects.create(
            requester=user,
            workspace=workspace,
            subject="Ошибка синхронизации",
            status="waiting_support",
            last_message_at="2026-07-24T12:00:00Z",
        )
        message = SupportMessage.objects.create(
            conversation=conversation,
            sender=user,
            author_role="customer",
            body="Данные не обновляются.",
        )
        delivery = SupportTelegramDelivery.objects.create(message=message)

        first = send_pending_support_telegram_deliveries()
        second = send_pending_support_telegram_deliveries()

        delivery.refresh_from_db()
        self.assertEqual(delivery.status, "sent")
        self.assertEqual(first["sent"], 1)
        self.assertEqual(second["sent"], 0)
        self.assertEqual(post_mock.call_count, 1)
        payload = post_mock.call_args.kwargs["json"]
        self.assertEqual(payload["chat_id"], "-100123456")
        self.assertEqual(
            payload["reply_markup"]["inline_keyboard"][0][0]["url"],
            "https://stg.glado.systems/support",
        )
        import json
        encoded = json.dumps(payload, ensure_ascii=False)
        for private_value in (user.email, user.username, conversation.subject, message.body, "conversation="):
            self.assertNotIn(private_value, encoded)


class SubscriptionExpiryNotificationTaskTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="billing-owner",
            email="billing-owner@example.test",
            password="password",
        )
        self.workspace = get_or_create_personal_workspace(self.owner)
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    @override_settings(SUBSCRIPTION_EXPIRY_NOTICE_DAYS=5)
    def test_creates_one_unread_support_message_for_expiring_subscription(self):
        now = timezone.now().replace(microsecond=0)
        subscription = Subscription.objects.create(
            user=self.owner,
            plan="beginner",
            end_date=now + timedelta(days=5),
            is_active=True,
        )

        with patch("support_chat.tasks.timezone.now", return_value=now):
            first = notify_expiring_subscriptions()
            second = notify_expiring_subscriptions()

        self.assertEqual(first["created"], 1)
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["already_sent"], 1)
        self.assertEqual(SubscriptionExpiryNotice.objects.count(), 1)
        notice = SubscriptionExpiryNotice.objects.select_related(
            "conversation",
            "message",
        ).get(subscription=subscription)
        self.assertEqual(notice.organization, self.workspace.organization)
        self.assertEqual(notice.conversation.requester, self.owner)
        self.assertEqual(notice.conversation.workspace, self.workspace)
        self.assertEqual(notice.conversation.status, "waiting_user")
        self.assertEqual(notice.message.author_role, "support")
        self.assertIsNone(notice.message.sender)
        self.assertIn("заканчивается через 5 дней", notice.message.body)
        self.assertIn("Тариф и платежи", notice.message.body)

        unread = self.client.get("/api/frontend/support/unread/")
        messages = self.client.get(
            f"/api/frontend/support/conversations/{notice.conversation_id}/messages/"
        )

        self.assertTrue(unread.json()["has_unread"])
        self.assertEqual(
            messages.json()["messages"][0]["sender"]["name"],
            "Поддержка GlaDO",
        )

    @override_settings(SUBSCRIPTION_EXPIRY_NOTICE_DAYS=5)
    def test_ignores_subscriptions_outside_active_notice_window(self):
        now = timezone.now().replace(microsecond=0)
        Subscription.objects.create(
            user=self.owner,
            plan="advanced",
            end_date=now + timedelta(days=6),
            is_active=True,
        )

        with patch("support_chat.tasks.timezone.now", return_value=now):
            result = notify_expiring_subscriptions()

        self.assertEqual(result["subscriptions"], 0)
        self.assertEqual(result["created"], 0)
        self.assertFalse(SupportConversation.objects.exists())

    @override_settings(SUBSCRIPTION_EXPIRY_NOTICE_DAYS=5)
    def test_new_billing_period_can_receive_a_new_notice(self):
        now = timezone.now().replace(microsecond=0)
        subscription = Subscription.objects.create(
            user=self.owner,
            plan="advanced",
            end_date=now + timedelta(days=4),
            is_active=True,
        )

        with patch("support_chat.tasks.timezone.now", return_value=now):
            notify_expiring_subscriptions()

        renewed_now = now + timedelta(days=30)
        subscription.end_date = renewed_now + timedelta(days=5)
        subscription.save(update_fields=["end_date", "updated_at"])
        with patch("support_chat.tasks.timezone.now", return_value=renewed_now):
            result = notify_expiring_subscriptions()

        self.assertEqual(result["created"], 1)
        self.assertEqual(SubscriptionExpiryNotice.objects.count(), 2)
