from django.urls import path
from rest_framework_simplejwt.views import TokenVerifyView

from feedback_tools import views as feedback_views
from price_tools import views as price_views
from search_tools import views as search_views
from unit_economics import views as unit_views
from promotion_tools import views as promotion_views
from ab_tests import views as ab_test_views
from workspaces import api as workspace_views
from support_chat import api as support_views
from leftovers import planning_api
from unit_economics import strategy_api
from unit_economics import financial_api
from leftovers import procurement_api
from unit_economics import action_plan_api

from . import frontend_api
from accounts.cost_api import resource_cost_report
from accounts.journey_api import journey_event, web_vital

app_name = "frontend_api"

urlpatterns = [
    path("legal/", frontend_api.legal_documents_api, name="legal_documents"),
    path("journey/events/", journey_event, name="journey_event"),
    path("journey/vitals/", web_vital, name="web_vital"),
    path("admin/resource-costs/", resource_cost_report, name="resource_costs"),
    path("tools/commercial-plans/", action_plan_api.action_plans_api, name="commercial_plans"),
    path("leftovers/procurement/", procurement_api.procurement_api, name="procurement"),
    path("tools/unit-economics/financial-reports/", financial_api.financial_report_api, name="financial_reports"),
    path("tools/unit-economics/strategies/", strategy_api.product_strategy_api, name="product_strategy"),
    path("leftovers/purchase-plan/", planning_api.purchase_plan_api, name="purchase_plan"),
    path("bootstrap/", frontend_api.bootstrap, name="bootstrap"),
    path("dashboard/", workspace_views.dashboard_api, name="dashboard"),
    path("products/<str:article_id>/", workspace_views.product_detail_api, name="product_detail"),
    path("workspace/", workspace_views.workspace_api, name="workspace"),
    path("workspaces/", workspace_views.workspace_switcher_api, name="workspace_switcher"),
    path("workspace/members/<int:membership_id>/", workspace_views.workspace_member_detail_api, name="workspace_member_detail"),
    path("workspace/invitations/<int:invitation_id>/", workspace_views.workspace_invitation_detail_api, name="workspace_invitation_detail"),
    path("workspace/tasks/", workspace_views.workspace_tasks_api, name="workspace_tasks"),
    path("workspace/tasks/<int:task_id>/", workspace_views.workspace_task_detail_api, name="workspace_task_detail"),
    path("workspace/alerts/<int:notification_id>/", workspace_views.workspace_alert_detail_api, name="workspace_alert_detail"),
    path("support/conversations/", support_views.conversations_api, name="support_conversations"),
    path("support/unread/", support_views.unread_summary_api, name="support_unread_summary"),
    path(
        "support/conversations/<int:conversation_id>/",
        support_views.conversation_detail_api,
        name="support_conversation_detail",
    ),
    path(
        "support/conversations/<int:conversation_id>/messages/",
        support_views.conversation_messages_api,
        name="support_conversation_messages",
    ),
    path("automations/policies/", workspace_views.automation_policies_api, name="automation_policies"),
    path("auth/login/", frontend_api.login_api, name="login"),
    path("auth/register/", frontend_api.register_api, name="register"),
    path("auth/email/verify/", frontend_api.verify_email_api, name="verify_email"),
    path("auth/email/resend/", frontend_api.resend_email_verification_api, name="resend_email_verification"),
    path("auth/password-reset/request/", frontend_api.password_reset_request_api, name="password_reset_request"),
    path("auth/password-reset/confirm/", frontend_api.password_reset_confirm_api, name="password_reset_confirm"),
    path("auth/accounts/", frontend_api.connected_accounts_api, name="connected_accounts"),
    path("auth/accounts/switch/", frontend_api.switch_account_api, name="switch_account"),
    path("auth/accounts/logout/", frontend_api.logout_account_api, name="logout_account"),
    path("auth/logout/", frontend_api.logout_api, name="logout"),
    path("auth/token/refresh/", frontend_api.refresh_token_api, name="token_refresh"),
    path("auth/token/verify/", TokenVerifyView.as_view(), name="token_verify"),
    path("theme/", frontend_api.theme_api, name="theme"),
    path("profile/", frontend_api.profile_api, name="profile"),
    path(
        "profile/email/verification/",
        frontend_api.profile_email_verification_api,
        name="profile_email_verification",
    ),
    path("profile/password/", frontend_api.profile_password_api, name="profile_password"),
    path("tokens/check/", frontend_api.token_check_api, name="token_check"),
    path("tokens/", frontend_api.tokens_api, name="tokens"),
    path("tokens/<int:token_id>/", frontend_api.token_detail_api, name="token_detail"),
    path("tokens/<int:token_id>/restore/", frontend_api.token_restore_api, name="token_restore"),
    path("tokens/<int:token_id>/sync-missing/", frontend_api.token_sync_missing_api, name="token_sync_missing"),
    path("articles/", frontend_api.articles_api, name="articles"),
    path("statistics/", frontend_api.statistics_api, name="statistics"),
    path("rabochka/", frontend_api.rabochka_api, name="rabochka"),
    path("rabochka/comment/", frontend_api.rabochka_comment_api, name="rabochka_comment"),
    path("leftovers/report/", frontend_api.leftovers_report_api, name="leftovers_report"),
    path("leftovers/tasks/<str:task_id>/", frontend_api.leftovers_task_api, name="leftovers_task"),
    path("leftovers/clear-session/", frontend_api.leftovers_clear_session_api, name="leftovers_clear_session"),
    path("product-cards/search/", frontend_api.product_card_search_api, name="product_card_search"),
    path("product-cards/history/", frontend_api.product_card_history_api, name="product_card_history"),
    path("product-cards/update/", frontend_api.product_card_update_api, name="product_card_update"),
    path("product-cards/upload/", frontend_api.product_card_upload_api, name="product_card_upload"),
    path("product-cards/reorder/", frontend_api.product_card_reorder_api, name="product_card_reorder"),
    path("tools/unit-economics/costs/", unit_views.product_costs_api, name="unit_economics_costs"),
    path("tools/unit-economics/summary/", unit_views.unit_economics_summary_api, name="unit_economics_summary"),
    path("tools/search/queries/", search_views.search_queries_api, name="search_queries"),
    path("tools/search/seo-tracker/", search_views.seo_tracker_rules_api, name="seo_tracker_rules"),
    path("tools/search/seo-tracker/run/", search_views.seo_tracker_run_api, name="seo_tracker_run"),
    path(
        "tools/search/seo-tracker/tasks/<str:task_id>/",
        search_views.seo_tracker_task_api,
        name="seo_tracker_task",
    ),
    path("tools/autobidder/rules/", promotion_views.autobidder_rules_api, name="autobidder_rules"),
    path("tools/autobidder/campaigns/", promotion_views.autobidder_campaigns_api, name="autobidder_campaigns"),
    path("tools/autobidder/run/", promotion_views.autobidder_run_api, name="autobidder_run"),
    path("tools/autobidder/rollback/<int:run_id>/", promotion_views.autobidder_rollback_api, name="autobidder_rollback"),
    path("tools/autobidder/tasks/<str:task_id>/", promotion_views.autobidder_task_api, name="autobidder_task"),
    path("tools/repricer/rules/", price_views.repricer_rules_api, name="repricer_rules"),
    path("tools/repricer/run/", price_views.repricer_run_api, name="repricer_run"),
    path("tools/repricer/rollback/<int:run_id>/", price_views.repricer_rollback_api, name="repricer_rollback"),
    path("tools/repricer/tasks/<str:task_id>/", price_views.repricer_task_api, name="repricer_task"),
    path("tools/public-data-check/run/", price_views.wb_dom_diagnostic_run_api, name="wb_dom_diagnostic_run"),
    path(
        "tools/public-data-check/tasks/<str:task_id>/",
        price_views.wb_dom_diagnostic_task_api,
        name="wb_dom_diagnostic_task",
    ),
    path("tools/feedback/rules/", feedback_views.feedback_rules_api, name="feedback_rules"),
    path("tools/feedback/run/", feedback_views.feedback_run_api, name="feedback_run"),
    path("tools/ab-tests/", ab_test_views.ab_tests_api, name="ab_tests"),
    path("tools/ab-tests/<int:test_id>/", ab_test_views.ab_test_detail_api, name="ab_test_detail"),
    path("tools/ab-tests/<int:test_id>/actions/", ab_test_views.ab_test_action_api, name="ab_test_action"),
    path("payments/profile/", frontend_api.payments_profile_api, name="payments_profile"),
    path("payments/create/", frontend_api.create_payment_api, name="create_payment"),
    path("payments/change-plan/", frontend_api.change_plan_api, name="change_plan"),
    path("payments/<int:payment_id>/", frontend_api.delete_payment_api, name="delete_payment"),
    path("traffic/presence/", frontend_api.traffic_presence_frontend_api, name="traffic_presence"),
    path("traffic/online/", frontend_api.traffic_online_frontend_api, name="traffic_online"),
    path("traffic/stats/", frontend_api.traffic_stats_frontend_api, name="traffic_stats"),
    path("traffic/realtime/", frontend_api.realtime_traffic_frontend_api, name="traffic_realtime"),
]
