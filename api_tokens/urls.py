from django.urls import path

from api_tokens.views import api_token_wb_register, token_success_view, delete_token, update_token

urlpatterns = [
    path('api_token_register/', api_token_wb_register, name='api_token_register'),
    path('api-token/success/', token_success_view, name='token_success'),
    path('delete-token/<int:token_id>/', delete_token, name='delete_token'),
    path('update-token/<int:token_id>/', update_token, name='update_token'), 
]