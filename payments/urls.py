from django.urls import path
from . import views

app_name = 'payments'

urlpatterns = [
    path('return/<int:payment_id>/', views.PaymentReturnView.as_view(), name='payment_return'),
    path('webhook/tbank/', views.TBankWebhookView.as_view(), name='tbank_webhook'),
]
