from django.shortcuts import render, redirect, get_object_or_404
from django.views import View
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.urls import reverse
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
import json
import uuid
import requests
import hashlib
from django.conf import settings
from django.utils import timezone
from datetime import timedelta
import logging

from .models import Payment as PaymentModel
from accounts.models import Subscription

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('payments.views')

class TBankPayment:
    """Класс для работы с API Т-Банка (Tinkoff)"""
    
    def __init__(self):
        self.terminal_key = settings.TBANK_TERMINAL_KEY
        self.password = settings.TBANK_PASSWORD
        # self.base_url = "https://rest-api-test.tinkoff.ru/v2"  # Тестовый
        self.base_url = "https://securepay.tinkoff.ru/v2"  # Продакшен
    
    def generate_token(self, params):
        """Генерация токена по точным правилам Т-Банка"""
        
        # 1. Собираем массив параметров корневого объекта
        token_params = []
        
        for key, value in params.items():
            # Берем только параметры корневого объекта (исключаем вложенные)
            if key not in ['DATA', 'Receipt', 'Shops'] and value is not None:
                token_params.append({key: str(value)})
        
        # 2. Добавляем пароль
        token_params.append({"Password": self.password})
        
        # 3. Сортируем массив по алфавиту по КЛЮЧУ
        token_params.sort(key=lambda x: list(x.keys())[0])
        
        # 4. Конкатенируем только ЗНАЧЕНИЯ пар в одну строку
        values_string = ''.join([list(item.values())[0] for item in token_params])
        
        # 5. Применяем SHA-256
        token = hashlib.sha256(values_string.encode('utf-8')).hexdigest()
        
        # Логирование для отладки
        logger.info("=== TOKEN GENERATION DEBUG ===")
        logger.info(f"Params for token: {token_params}")
        logger.info(f"Values string: '{values_string}'")
        logger.info(f"Generated token: {token}")
        
        return token
    
    def init_payment(self, amount, order_id, description, customer_key, success_url, fail_url, notification_url, user_email=None, user_phone=None):
        """Инициализация платежа с передачей чека"""
        amount_kopecks = int(amount * 100)
        
        # Базовые параметры платежа
        params = {
            "TerminalKey": self.terminal_key,
            "Amount": amount_kopecks,
            "OrderId": order_id,
            "Description": description,
            "CustomerKey": customer_key,
            "SuccessURL": success_url,
            "FailURL": fail_url,
            "NotificationURL": notification_url,
            "PayType": "O",  # Одностадийная оплата
            "Language": "ru",
        }
        
        # Добавляем параметр Receipt для чека
        receipt_data = self._build_receipt_data(amount_kopecks, description, user_email, user_phone)
        if receipt_data:
            params["Receipt"] = receipt_data
        
        # Генерация токена
        params["Token"] = self.generate_token(params)
        
        logger.info(f"DEBUG: Sending request to T-Bank with params: {params}")
        
        try:
            response = requests.post(
                f"{self.base_url}/Init",
                json=params,
                headers={'Content-Type': 'application/json'},
                timeout=30
            )
            logger.info(f"DEBUG: T-Bank response status: {response.status_code}")
            logger.info(f"DEBUG: T-Bank response content: {response.text}")
            
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"T-Bank API error: {e}")
            return None
    
    def _build_receipt_data(self, amount_kopecks, description, user_email, user_phone):
        """Формирует данные для чека по ФФД 1.2"""
        
        # Проверяем, что указан email или телефон
        if not user_email and not user_phone:
            logger.warning("No email or phone provided for receipt")
            return None
        
        receipt = {
            "FfdVersion": "1.2",  # Версия ФФД
            "Taxation": "usn_income",  # Упрощенная СН (доходы)
            "Items": [
                {
                    "Name": description,
                    "Price": amount_kopecks,  # Цена за единицу в копейках
                    "Quantity": 1.00,  # Количество
                    "Amount": amount_kopecks,  # Сумма в копейках
                    "PaymentMethod": "full_payment",  # Метод расчета
                    "PaymentObject": "service",  # Предмет расчета
                    "Tax": "none",  # Налог не предусмотрен
                    "MeasurementUnit": "шт.",  # Единица измерения
                }
            ],
            "Payments": {
                "Electronic": amount_kopecks,  # Безналичная оплата
            }
        }
        
        # Добавляем email или телефон
        if user_email:
            receipt["Email"] = user_email
        elif user_phone:
            receipt["Phone"] = user_phone
        
        return receipt
    
    def get_payment_status(self, payment_id):
        """Получение статуса платежа"""
        params = {
            "TerminalKey": self.terminal_key,
            "PaymentId": payment_id,
        }
        
        # Генерация токена
        params["Token"] = self.generate_token(params)
        
        try:
            response = requests.post(
                f"{self.base_url}/GetState",
                json=params,
                headers={'Content-Type': 'application/json'},
                timeout=30
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"T-Bank status check error: {e}")
            return None
    
    def cancel_payment(self, payment_id):
        """Отмена платежа"""
        params = {
            "TerminalKey": self.terminal_key,
            "PaymentId": payment_id,
        }
        
        # Генерация токена
        params["Token"] = self.generate_token(params)
        
        try:
            response = requests.post(
                f"{self.base_url}/Cancel",
                json=params,
                headers={'Content-Type': 'application/json'},
                timeout=30
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"T-Bank cancel error: {e}")
            return None

class SubscriptionPlansView(LoginRequiredMixin, View):
    """Страница с выбором тарифов"""
    def get(self, request):
        plans = PaymentModel.SUBSCRIPTION_PLANS
        return render(request, 'payments/plans.html', {'plans': plans})

class CreatePaymentView(LoginRequiredMixin, View):
    """Создание платежа через Т-Банк"""
    def post(self, request):
        plan_type = request.POST.get('plan_type')
        
        if plan_type not in PaymentModel.SUBSCRIPTION_PLANS:
            messages.error(request, 'Неверный тип подписки')
            return redirect('payments:subscription_plans')
        
        plan = PaymentModel.SUBSCRIPTION_PLANS[plan_type]
        
        # Создаем запись о платеже в базе
        payment = PaymentModel.objects.create(
            user=request.user,
            amount=plan['amount'],
            subscription_plan=plan_type,
            status='NEW'
        )
        
        # Создаем платеж в Т-Банке
        tbank = TBankPayment()
        order_id = f"order_{payment.id}_{uuid.uuid4().hex[:8]}"
        customer_key = str(request.user.id)
        
        # Получаем email пользователя для чека
        user_email = request.user.email
        
        payment_data = tbank.init_payment(
            amount=plan['amount'],
            order_id=order_id,
            description=f"Подписка {plan['name']} на 30 дней",
            customer_key=customer_key,
            success_url=request.build_absolute_uri(
                reverse('payments:payment_return', kwargs={'payment_id': payment.id})
            ),
            fail_url=request.build_absolute_uri(
                reverse('payments:payment_return', kwargs={'payment_id': payment.id})
            ),
            notification_url=request.build_absolute_uri(
                reverse('payments:tbank_webhook')
            ),
            user_email=user_email  # Передаем email для чека
        )
        
        if not payment_data or not payment_data.get('Success'):
            payment.status = 'AUTH_FAIL'
            payment.save()
            error_message = payment_data.get('Message', 'Ошибка при создании платежа') if payment_data else 'Не удалось подключиться к платежному шлюзу'
            messages.error(request, f'{error_message}. Попробуйте позже.')
            return redirect('payments:subscription_plans')
        
        # Сохраняем данные платежа
        payment.tbank_payment_id = payment_data['PaymentId']
        payment.tbank_order_id = order_id
        payment.payment_url = payment_data.get('PaymentURL', '')
        payment.status = payment_data.get('Status', 'NEW')
        payment.save()
        
        # Перенаправляем на страницу оплаты
        if payment.payment_url:
            return redirect(payment.payment_url)
        else:
            messages.error(request, 'Не удалось получить ссылку для оплаты')
            return redirect('payments:subscription_plans')

class PaymentReturnView(LoginRequiredMixin, View):
    """Обработка возврата после оплаты"""
    def get(self, request, payment_id):
        payment = get_object_or_404(PaymentModel, id=payment_id, user=request.user)
        
        # Проверяем статус платежа в Т-Банке
        tbank = TBankPayment()
        payment_status = tbank.get_payment_status(payment.tbank_payment_id)
        
        context = {'payment': payment}
        
        if payment_status and payment_status.get('Success'):
            status = payment_status.get('Status')
            
            # Обновляем статус платежа
            payment.status = status
            payment.save()
            
            if status == 'CONFIRMED':
                self.activate_subscription(request.user, payment)
                messages.success(request, 'Подписка успешно активирована!')
            elif status == 'AUTHORIZED':
                self.activate_subscription(request.user, payment)
                messages.success(request, 'Подписка успешно активирована!')
            elif status in ['NEW', 'FORM_SHOWED']:
                messages.warning(request, 'Платеж ожидает оплаты')
            elif status in ['CANCELED', 'REJECTED', 'AUTH_FAIL']:
                messages.error(request, 'Платеж отменен или отклонен')
            else:
                messages.info(request, f'Статус платежа: {status}')
        else:
            error_code = payment_status.get('ErrorCode', 'Unknown') if payment_status else 'ConnectionError'
            messages.error(request, f'Не удалось проверить статус платежа. Код ошибки: {error_code}')
        
        return render(request, 'payments/payment_return.html', context)
    
    def activate_subscription(self, user, payment):
        """Активирует подписку пользователя"""
        # Обновляем статус платежа
        payment.status = 'succeeded'  # Для совместимости
        payment.save()
        
        # Получаем длительность подписки
        plan = PaymentModel.SUBSCRIPTION_PLANS[payment.subscription_plan]
        end_date = timezone.now() + timedelta(days=plan['duration_days'])
        
        # Создаем или обновляем подписку
        subscription, created = Subscription.objects.get_or_create(
            user=user,
            defaults={
                'plan': payment.subscription_plan,
                'end_date': end_date,
                'is_active': True
            }
        )
        
        if not created:
            subscription.plan = payment.subscription_plan
            subscription.end_date = end_date
            subscription.is_active = True
            subscription.save()
        
        # Обновляем профиль пользователя
        profile = user.profile
        profile.subscription_plan = payment.subscription_plan
        profile.subscription_end = end_date
        profile.save()

@method_decorator(csrf_exempt, name='dispatch')
class TBankWebhookView(View):
    """Webhook для уведомлений от Т-Банка"""
    
    def post(self, request):
        try:
            event_json = json.loads(request.body)
            
            # Проверяем обязательные поля
            required_fields = ['TerminalKey', 'OrderId', 'Success', 'Status', 'PaymentId', 'Token']
            if not all(key in event_json for key in required_fields):
                return HttpResponse(status=400)
            
            # Проверяем TerminalKey
            if event_json['TerminalKey'] != settings.TBANK_TERMINAL_KEY:
                return HttpResponse(status=400)
            
            # Проверяем токен webhook
            if not self.verify_webhook_token(event_json):
                return HttpResponse(status=400)
            
            # Обрабатываем успешный платеж
            if event_json['Success'] and event_json['Status'] in ['CONFIRMED', 'AUTHORIZED']:
                self.handle_successful_payment(event_json)
            
            return HttpResponse(status=200)
            
        except Exception as e:
            logger.info(f"T-Bank webhook error: {e}")
            return HttpResponse(status=400)
    
    def verify_webhook_token(self, event_data):
        """Проверяет токен webhook уведомления"""
        # Создаем копию данных без токена для проверки
        verify_data = event_data.copy()
        received_token = verify_data.pop('Token', None)
        
        # Генерируем ожидаемый токен по тем же правилам
        tbank = TBankPayment()
        expected_token = tbank.generate_token(verify_data)
        
        return received_token == expected_token
    
    def handle_successful_payment(self, event_data):
        """Обрабатывает успешный платеж"""
        payment_id = event_data['PaymentId']
        order_id = event_data['OrderId']
        
        try:
            payment = PaymentModel.objects.get(
                tbank_payment_id=payment_id,
                tbank_order_id=order_id
            )
            
            if payment.status not in ['succeeded', 'CONFIRMED', 'AUTHORIZED']:
                payment.status = 'succeeded'
                payment.save()
                self.activate_subscription_from_payment(payment)
                logger.info(f"Subscription activated for payment {payment_id}")
                
        except PaymentModel.DoesNotExist:
            logger.info(f"Payment not found: {payment_id}, order: {order_id}")
    
    def activate_subscription_from_payment(self, payment):
        """Активирует подписку на основе платежа"""
        plan = PaymentModel.SUBSCRIPTION_PLANS[payment.subscription_plan]
        end_date = timezone.now() + timedelta(days=plan['duration_days'])
        
        subscription, created = Subscription.objects.get_or_create(
            user=payment.user,
            defaults={
                'plan': payment.subscription_plan,
                'end_date': end_date,
                'is_active': True
            }
        )
        
        if not created:
            subscription.plan = payment.subscription_plan
            subscription.end_date = end_date
            subscription.is_active = True
            subscription.save()
        
        # Обновляем профиль
        profile = payment.user.profile
        profile.subscription_plan = payment.subscription_plan
        profile.subscription_end = end_date
        profile.save()

class UserProfileView(LoginRequiredMixin, View):
    """Профиль пользователя с информацией о подписке"""
    def get(self, request):
        user = request.user
        subscription = getattr(user, 'subscription', None)
        payments = user.payments.all()[:10]  # Последние 10 платежей
        
        context = {
            'user': user,
            'subscription': subscription,
            'payments': payments,
        }
        return render(request, 'payments/profile.html', context)

class DeletePaymentView(LoginRequiredMixin, View):
    """Удаление платежа"""
    def post(self, request, payment_id):
        payment = get_object_or_404(PaymentModel, id=payment_id, user=request.user)
        
        # Проверяем, можно ли удалить платеж
        if not payment.can_be_deleted():
            messages.error(request, 'Невозможно удалить этот платеж. Возможно, он уже оплачен.')
            return redirect('payments:user_profile')
        
        try:
            # Если есть ID в Т-Банке, пытаемся отменить платеж там
            if payment.tbank_payment_id:
                try:
                    tbank = TBankPayment()
                    cancel_result = tbank.cancel_payment(payment.tbank_payment_id)
                    
                    if cancel_result and cancel_result.get('Success'):
                        messages.info(request, 'Платеж отменен в Т-Банке')
                    else:
                        messages.warning(request, 'Не удалось отменить платеж в Т-Банке, но он удален локально')
                        
                except Exception as e:
                    logger.info(f"Error canceling T-Bank payment: {e}")
                    messages.warning(request, 'Ошибка при отмене платежа в Т-Банке, но он удален локально')
            
            # Удаляем платеж из базы данных
            payment.delete()
            messages.success(request, 'Платеж успешно удален.')
            
        except Exception as e:
            messages.error(request, f'Ошибка при удалении платежа: {str(e)}')
        
        return redirect('payments:user_profile')