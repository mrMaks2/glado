from django.urls import path

from accounts.views import login_view, logout_view, registration_view, api_token_wb_register, token_success_view

urlpatterns = [
    path('login/', login_view, name='login'),
    path('logout/', logout_view, name='logout'),
    path('registration_view/', registration_view, name='registration_view'),
    path('register/', registration_view, name='register'),
    path('api_token_register/', api_token_wb_register, name='api_token_register'),
    path('api-token/success/', token_success_view, name='token_success'),
]