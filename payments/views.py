from django.shortcuts import render, redirect, get_object_or_404
from django.views import View
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.urls import reverse
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
import json
import uuid
from yookassa import Payment, Configuration
from django.conf import settings
from django.utils import timezone
from datetime import timedelta

from .models import Payment as PaymentModel
from accounts.models import UserProfile, Subscription

# Настраиваем ЮKassa
Configuration.account_id = settings.YOOKASSA_SHOP_ID
Configuration.secret_key = settings.YOOKASSA_SECRET_KEY

class SubscriptionPlansView(LoginRequiredMixin, View):
    """Страница с выбором тарифов"""
    def get(self, request):
        plans = PaymentModel.SUBSCRIPTION_PLANS
        return render(request, 'payments/plans.html', {'plans': plans})

class CreatePaymentView(LoginRequiredMixin, View):
    """Создание платежа"""
    def post(self, request):
        plan_type = request.POST.get('plan_type')
        
        if plan_type not in PaymentModel.SUBSCRIPTION_PLANS:
            messages.error(request, 'Неверный тип подписки')
            return redirect('subscription_plans')
        
        plan = PaymentModel.SUBSCRIPTION_PLANS[plan_type]
        
        # Создаем запись о платеже в базе
        payment = PaymentModel.objects.create(
            user=request.user,
            amount=plan['amount'],
            subscription_plan=plan_type,
            status='pending'
        )
        
        # Создаем платеж в ЮKassa
        idempotence_key = str(uuid.uuid4())
        
        payment_response = Payment.create({
            "amount": {
                "value": f"{plan['amount']:.2f}",
                "currency": "RUB"
            },
            "confirmation": {
                "type": "redirect",
                "return_url": request.build_absolute_uri(
                    reverse('payments:payment_return', kwargs={'payment_id': payment.id})
                )
            },
            "capture": True,
            "description": f"Подписка {plan['name']} на 30 дней",
            "metadata": {
                "user_id": request.user.id,
                "payment_id": payment.id,
                "plan_type": plan_type
            }
        }, idempotence_key)
        
        # Сохраняем ID платежа из ЮKassa
        payment.yookassa_id = payment_response.id
        payment.save()
        
        # Перенаправляем на страницу оплаты
        return redirect(payment_response.confirmation.confirmation_url)

class PaymentReturnView(LoginRequiredMixin, View):
    """Обработка возврата после оплаты"""
    def get(self, request, payment_id):
        payment = get_object_or_404(PaymentModel, id=payment_id, user=request.user)
        
        # Получаем актуальный статус платежа
        yookassa_payment = Payment.find_one(payment.yookassa_id)
        
        context = {'payment': payment}
        
        if yookassa_payment.status == 'succeeded':
            self.activate_subscription(request.user, payment)
            messages.success(request, 'Подписка успешно активирована!')
        else:
            messages.warning(request, 'Платеж не завершен')
        
        return render(request, 'payments/payment_return.html', context)
    
    def activate_subscription(self, user, payment):
        """Активирует подписку пользователя"""
        # Обновляем статус платежа
        payment.status = 'succeeded'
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
class YookassaWebhookView(View):
    """Webhook для уведомлений от ЮKassa"""
    def post(self, request):
        try:
            event_json = json.loads(request.body)
            payment_object = event_json['object']
            
            if event_json['event'] == 'payment.succeeded':
                self.handle_successful_payment(payment_object)
            
            return HttpResponse(status=200)
        except Exception as e:
            print(f"Webhook error: {e}")
            return HttpResponse(status=400)
    
    def handle_successful_payment(self, payment_object):
        """Обрабатывает успешный платеж"""
        yookassa_id = payment_object['id']
        metadata = payment_object.get('metadata', {})
        
        try:
            payment = PaymentModel.objects.get(yookassa_id=yookassa_id)
            if payment.status != 'succeeded':
                payment.status = 'succeeded'
                payment.save()
                
                # Активируем подписку
                self.activate_subscription_from_payment(payment)
        except PaymentModel.DoesNotExist:
            # Если платеж не найден, создаем новый
            user_id = metadata.get('user_id')
            plan_type = metadata.get('plan_type')
            
            if user_id and plan_type:
                from django.contrib.auth import get_user_model
                User = get_user_model()
                
                try:
                    user = User.objects.get(id=user_id)
                    plan = PaymentModel.SUBSCRIPTION_PLANS.get(plan_type)
                    
                    if plan:
                        payment = PaymentModel.objects.create(
                            user=user,
                            amount=plan['amount'],
                            subscription_plan=plan_type,
                            status='succeeded',
                            yookassa_id=yookassa_id
                        )
                        self.activate_subscription_from_payment(payment)
                except User.DoesNotExist:
                    pass
    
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
            # Если есть ID в ЮKassa, пытаемся отменить платеж там
            if payment.yookassa_id:
                try:
                    yookassa_payment = Payment.find_one(payment.yookassa_id)
                    if yookassa_payment.status == 'pending':
                        # Отменяем платеж в ЮKassa
                        Payment.cancel(payment.yookassa_id)
                except Exception as e:
                    # Если не удалось отменить в ЮKassa, все равно удаляем локально
                    print(f"Error canceling YooKassa payment: {e}")
            
            # Удаляем платеж из базы данных
            payment.delete()
            messages.success(request, 'Платеж успешно удален.')
            
        except Exception as e:
            messages.error(request, f'Ошибка при удалении платежа: {str(e)}')
        
        return redirect('payments:user_profile')