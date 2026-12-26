"""Only these GlaDO routes can be used in the dedicated sandbox process."""
from django.urls import include, path

from glado_project.frontend_api_urls import urlpatterns as frontend

from .api import sandbox_api

ENABLED = {
    "repricer_rules", "repricer_run", "repricer_task", "feedback_run", "feedback_rules",
    "articles", "product_card_search", "product_card_history",
    "bootstrap", "login", "logout", "logout_account", "connected_accounts", "token_refresh",
    "token_verify", "theme", "traffic_presence", "legal_documents", "journey_event", "web_vital",
}
routes = [p for p in frontend if p.name in ENABLED]
routes.append(path("sandbox/", sandbox_api, name="wb_sandbox"))
urlpatterns = [path("api/frontend/", include((routes, "frontend_api")))]
