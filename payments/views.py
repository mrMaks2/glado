import hashlib
import json
import logging
from datetime import timedelta
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from accounts.models import Subscription

from .models import Payment as PaymentModel

logger = logging.getLogger(__name__)


class TBankPayment:
    """Клиент API интернет-эквайринга Т-Банка."""

    def __init__(self):
        self.terminal_key = settings.TBANK_TERMINAL_KEY
        self.password = settings.TBANK_PASSWORD
        self.base_url = "https://securepay.tinkoff.ru/v2"

    def generate_token(self, params):
        token_params = [
            {key: str(value)}
            for key, value in params.items()
            if key not in {"DATA", "Receipt", "Shops"} and value is not None
        ]
        token_params.append({"Password": self.password})
        token_params.sort(key=lambda item: next(iter(item)))
        values = "".join(next(iter(item.values())) for item in token_params)
        return hashlib.sha256(values.encode("utf-8")).hexdigest()

    def init_payment(
        self,
        amount,
        order_id,
        description,
        customer_key,
        success_url,
        fail_url,
        notification_url,
        user_email=None,
        user_phone=None,
    ):
        amount_kopecks = int(amount * 100)
        params = {
            "TerminalKey": self.terminal_key,
            "Amount": amount_kopecks,
            "OrderId": order_id,
            "Description": description,
            "CustomerKey": customer_key,
            "SuccessURL": success_url,
            "FailURL": fail_url,
            "NotificationURL": notification_url,
            "PayType": "O",
            "Language": "ru",
        }
        receipt = self._build_receipt_data(
            amount_kopecks,
            description,
            user_email,
            user_phone,
        )
        if receipt:
            params["Receipt"] = receipt
        params["Token"] = self.generate_token(params)
        return self._post("Init", params)

    def _build_receipt_data(
        self,
        amount_kopecks,
        description,
        user_email,
        user_phone,
    ):
        if not user_email and not user_phone:
            logger.warning("Email or phone is required to create a receipt")
            return None

        receipt = {
            "FfdVersion": "1.2",
            "Taxation": "usn_income",
            "Items": [
                {
                    "Name": description,
                    "Price": amount_kopecks,
                    "Quantity": 1.0,
                    "Amount": amount_kopecks,
                    "PaymentMethod": "full_payment",
                    "PaymentObject": "service",
                    "Tax": "none",
                    "MeasurementUnit": "шт.",
                }
            ],
            "Payments": {"Electronic": amount_kopecks},
        }
        if user_email:
            receipt["Email"] = user_email
        else:
            receipt["Phone"] = user_phone
        return receipt

    def get_payment_status(self, payment_id):
        params = {
            "TerminalKey": self.terminal_key,
            "PaymentId": payment_id,
        }
        params["Token"] = self.generate_token(params)
        return self._post("GetState", params)

    def cancel_payment(self, payment_id):
        params = {
            "TerminalKey": self.terminal_key,
            "PaymentId": payment_id,
        }
        params["Token"] = self.generate_token(params)
        return self._post("Cancel", params)

    def _post(self, method, params):
        try:
            response = requests.post(
                f"{self.base_url}/{method}",
                json=params,
                headers={"Content-Type": "application/json"},
                timeout=30,
            )
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            logger.error("T-Bank %s request failed: %s", method, exc)
            return None


def activate_subscription(payment):
    """Идемпотентно активирует подписку для подтвержденного платежа."""
    if payment.status == "succeeded":
        return

    plan = PaymentModel.SUBSCRIPTION_PLANS[payment.subscription_plan]
    end_date = timezone.now() + timedelta(days=plan["duration_days"])

    payment.status = "succeeded"
    payment.save(update_fields=["status", "updated_at"])

    subscription, created = Subscription.objects.get_or_create(
        user=payment.user,
        defaults={
            "plan": payment.subscription_plan,
            "end_date": end_date,
            "is_active": True,
        },
    )
    if not created:
        subscription.plan = payment.subscription_plan
        subscription.end_date = end_date
        subscription.is_active = True
        subscription.save(update_fields=["plan", "end_date", "is_active"])

    profile = payment.user.profile
    profile.subscription_plan = payment.subscription_plan
    profile.subscription_end = end_date
    profile.save(update_fields=["subscription_plan", "subscription_end"])


class PaymentReturnView(View):
    """Проверяет платеж и возвращает браузер на отдельный frontend."""

    def get(self, request, payment_id):
        payment = get_object_or_404(PaymentModel, id=payment_id)
        result = TBankPayment().get_payment_status(payment.tbank_payment_id)
        frontend_status = "error"

        if result and result.get("Success"):
            tbank_status = result.get("Status", "")
            if tbank_status in {"CONFIRMED", "AUTHORIZED"}:
                with transaction.atomic():
                    locked_payment = PaymentModel.objects.select_for_update().get(
                        id=payment.id
                    )
                    activate_subscription(locked_payment)
                frontend_status = "success"
            else:
                payment.status = tbank_status or payment.status
                payment.save(update_fields=["status", "updated_at"])
                if tbank_status in {"NEW", "FORM_SHOWED", "PREAUTHORIZING", "AUTHORIZING"}:
                    frontend_status = "pending"
                elif tbank_status in {"CANCELED", "REJECTED", "AUTH_FAIL"}:
                    frontend_status = "failed"

        query = urlencode(
            {
                "payment_status": frontend_status,
                "payment_id": payment.id,
            }
        )
        return redirect(f"{settings.FRONTEND_URL.rstrip('/')}/payments?{query}")


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(require_http_methods(["POST"]), name="dispatch")
class TBankWebhookView(View):
    """Принимает подписанные уведомления об оплате от Т-Банка."""

    def post(self, request):
        try:
            event = json.loads(request.body)
            required = {
                "TerminalKey",
                "OrderId",
                "Success",
                "Status",
                "PaymentId",
                "Token",
            }
            if not required.issubset(event):
                return HttpResponse(status=400)
            if event["TerminalKey"] != settings.TBANK_TERMINAL_KEY:
                return HttpResponse(status=400)
            if not self._verify_token(event):
                return HttpResponse(status=400)

            if event["Success"] and event["Status"] in {"CONFIRMED", "AUTHORIZED"}:
                self._handle_success(event)
            return HttpResponse("OK", content_type="text/plain")
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Invalid T-Bank webhook: %s", exc)
            return HttpResponse(status=400)

    @staticmethod
    def _verify_token(event):
        signed_data = event.copy()
        received_token = signed_data.pop("Token", None)
        expected_token = TBankPayment().generate_token(signed_data)
        return received_token == expected_token

    @staticmethod
    def _handle_success(event):
        try:
            with transaction.atomic():
                payment = PaymentModel.objects.select_for_update().get(
                    tbank_payment_id=event["PaymentId"],
                    tbank_order_id=event["OrderId"],
                )
                activate_subscription(payment)
        except PaymentModel.DoesNotExist:
            logger.error("Payment %s was not found", event["PaymentId"])
