import hashlib
import hmac
import json
import logging
from decimal import Decimal
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .models import Payment as PaymentModel
from .models import PaymentNotification
from .services import activate_subscription, apply_refund

logger = logging.getLogger(__name__)


class TBankPayment:
    """Клиент API интернет-эквайринга Т-Банка."""

    def __init__(self):
        self.terminal_key = settings.TBANK_TERMINAL_KEY
        self.password = settings.TBANK_PASSWORD
        self.base_url = "https://securepay.tinkoff.ru/v2"

    def generate_token(self, params):
        token_params = [
            {key: str(value).lower() if isinstance(value, bool) else str(value)}
            for key, value in params.items()
            if key not in {"Token", "DATA", "Receipt", "Shops"} and value is not None and not isinstance(value, (dict, list))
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
            "Taxation": settings.TBANK_RECEIPT_TAXATION,
            "Items": [
                {
                    "Name": description,
                    "Price": amount_kopecks,
                    "Quantity": 1.0,
                    "Amount": amount_kopecks,
                    "PaymentMethod": "full_payment",
                    "PaymentObject": "service",
                    "Tax": settings.TBANK_RECEIPT_TAX,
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


class PaymentReturnView(View):
    """Проверяет платеж и возвращает браузер на отдельный frontend."""

    def get(self, request, payment_id):
        payment = get_object_or_404(PaymentModel, id=payment_id)
        result = TBankPayment().get_payment_status(payment.tbank_payment_id)
        frontend_status = "error"

        if result and result.get("Success"):
            tbank_status = result.get("Status", "")
            if tbank_status == "CONFIRMED":
                with transaction.atomic():
                    locked_payment = PaymentModel.objects.select_for_update().get(
                        id=payment.id
                    )
                    if int(result.get("Amount", -1)) != int(locked_payment.amount * 100):
                        return redirect(f"{settings.FRONTEND_URL.rstrip('/')}/payments?payment_status=error")
                    result_payment = activate_subscription(locked_payment)
                frontend_status = "success" if result_payment.entitlement_applied_at and not result_payment.entitlement_revoked_at else "pending"
            else:
                # Polling can race a newer webhook; never regress a granted or
                # refunded payment to an earlier bank status.
                PaymentModel.objects.filter(
                    pk=payment.pk, entitlement_applied_at__isnull=True,
                    refunded_amount=0,
                ).update(status=tbank_status or payment.status)
                if tbank_status in {"NEW", "FORM_SHOWED", "PREAUTHORIZING", "AUTHORIZING", "AUTHORIZED"}:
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
            if len(request.body) > 65536:
                return HttpResponse(status=413)
            event = json.loads(request.body)
            if not isinstance(event, dict):
                return HttpResponse(status=400)
            required = {
                "TerminalKey",
                "OrderId",
                "Success",
                "Status",
                "PaymentId",
                "Token",
                "Amount",
            }
            if not required.issubset(event):
                return HttpResponse(status=400)
            if event["TerminalKey"] != settings.TBANK_TERMINAL_KEY:
                return HttpResponse(status=400)
            if not self._verify_token(event):
                return HttpResponse(status=400)

            # Require whole kopecks, never truncate a fractional signed value.
            amount = event["Amount"]
            if type(amount) is not int or not 0 <= amount <= 2**63 - 1:
                return HttpResponse(status=400)
            with transaction.atomic():
                payment = PaymentModel.objects.select_for_update().get(
                    tbank_payment_id=str(event['PaymentId']), tbank_order_id=str(event['OrderId']))
                # Store only a digest and monetary/status facts, never PAN,
                # signature, terminal credentials or raw bank payloads.
                safe = {key: value for key, value in event.items() if key != 'Token'}
                fingerprint = hashlib.sha256(json.dumps(safe, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                PaymentNotification.objects.get_or_create(payment=payment, fingerprint=fingerprint,
                    defaults={'bank_status': str(event['Status'])[:32], 'amount_kopecks': int(event['Amount'])})
                if event["Success"] is True and event["Status"] == "CONFIRMED":
                    self._handle_success(event)
                elif event["Success"] is True and event["Status"] in {"PARTIAL_REFUNDED", "REFUNDED", "REVERSED"}:
                    self._handle_refund(event)
            return HttpResponse("OK", content_type="text/plain")
        except PaymentModel.DoesNotExist:
            # Ask the bank to retry if Init and notification crossed in flight.
            return HttpResponse(status=503)
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Invalid T-Bank webhook: %s", exc)
            return HttpResponse(status=400)

    @staticmethod
    def _verify_token(event):
        signed_data = event.copy()
        received_token = signed_data.pop("Token", None)
        expected_token = TBankPayment().generate_token(signed_data)
        return isinstance(received_token, str) and hmac.compare_digest(received_token, expected_token)

    @staticmethod
    def _handle_success(event):
        try:
            with transaction.atomic():
                payment = PaymentModel.objects.select_for_update().get(
                    tbank_payment_id=event["PaymentId"],
                    tbank_order_id=event["OrderId"],
                )
                if int(event['Amount']) != int(payment.amount * 100):
                    raise ValueError('Bank amount differs from the accepted quote')
                activate_subscription(payment)
        except PaymentModel.DoesNotExist:
            logger.error("Payment %s was not found", event["PaymentId"])

    @staticmethod
    def _handle_refund(event):
        try:
            with transaction.atomic():
                payment = PaymentModel.objects.select_for_update().get(
                    tbank_payment_id=event["PaymentId"],
                    tbank_order_id=event["OrderId"],
                )
                if payment.status in {'REFUNDED', 'REVERSED'}:
                    return
                if event['Status'] in {'REFUNDED', 'REVERSED'}:
                    apply_refund(payment, payment.amount)
                    return
                mode = getattr(settings, 'TBANK_PARTIAL_REFUND_AMOUNT_MODE', 'unverified')
                amount = Decimal(int(event['Amount'])) / 100
                if mode == 'remaining':
                    amount = payment.amount - amount
                elif mode != 'cumulative':
                    payment.status = 'PARTIAL_REFUNDED'
                    payment.reconciliation_reason = 'partial_refund_contract_unverified'
                    payment.save(update_fields=['status', 'reconciliation_reason', 'updated_at'])
                    return
                if not 0 < amount < payment.amount:
                    raise ValueError('Invalid partial refund total')
                apply_refund(payment, amount)
        except PaymentModel.DoesNotExist:
            logger.error("Refunded payment %s was not found", event["PaymentId"])
