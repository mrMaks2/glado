from django.urls import path
from . import views

app_name = 'payments'

urlpatterns = [
    path('plans/', views.SubscriptionPlansView.as_view(), name='subscription_plans'),
    path('create/', views.CreatePaymentView.as_view(), name='create_payment'),
    path('return/<int:payment_id>/', views.PaymentReturnView.as_view(), name='payment_return'),
    path('webhook/', views.YookassaWebhookView.as_view(), name='yookassa_webhook'),
    path('profile/', views.UserProfileView.as_view(), name='user_profile'),
    path('delete/<int:payment_id>/', views.DeletePaymentView.as_view(), name='delete_payment'),
]