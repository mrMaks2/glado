from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView, TokenVerifyView

from . import frontend_api

app_name = "frontend_api"

urlpatterns = [
    path("bootstrap/", frontend_api.bootstrap, name="bootstrap"),
    path("auth/login/", frontend_api.login_api, name="login"),
    path("auth/register/", frontend_api.register_api, name="register"),
    path("auth/logout/", frontend_api.logout_api, name="logout"),
    path("auth/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("auth/token/verify/", TokenVerifyView.as_view(), name="token_verify"),
    path("theme/", frontend_api.theme_api, name="theme"),
    path("tokens/", frontend_api.tokens_api, name="tokens"),
    path("tokens/<int:token_id>/", frontend_api.token_detail_api, name="token_detail"),
    path("articles/", frontend_api.articles_api, name="articles"),
    path("statistics/", frontend_api.statistics_api, name="statistics"),
    path("rabochka/", frontend_api.rabochka_api, name="rabochka"),
    path("rabochka/comment/", frontend_api.rabochka_comment_api, name="rabochka_comment"),
    path("leftovers/report/", frontend_api.leftovers_report_api, name="leftovers_report"),
    path("leftovers/tasks/<str:task_id>/", frontend_api.leftovers_task_api, name="leftovers_task"),
    path("leftovers/clear-session/", frontend_api.leftovers_clear_session_api, name="leftovers_clear_session"),
    path("product-cards/search/", frontend_api.product_card_search_api, name="product_card_search"),
    path("product-cards/update/", frontend_api.product_card_update_api, name="product_card_update"),
    path("product-cards/upload/", frontend_api.product_card_upload_api, name="product_card_upload"),
    path("product-cards/reorder/", frontend_api.product_card_reorder_api, name="product_card_reorder"),
    path("payments/profile/", frontend_api.payments_profile_api, name="payments_profile"),
    path("payments/create/", frontend_api.create_payment_api, name="create_payment"),
    path("payments/<int:payment_id>/", frontend_api.delete_payment_api, name="delete_payment"),
    path("traffic/stats/", frontend_api.traffic_stats_frontend_api, name="traffic_stats"),
    path("traffic/realtime/", frontend_api.realtime_traffic_frontend_api, name="traffic_realtime"),
]
