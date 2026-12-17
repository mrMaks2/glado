"""Subscription plans and feature limits.

This module is deliberately dependency-free.  Billing, API permissions and the
frontend bootstrap all import the same catalogue so plan names cannot drift.
"""

from copy import deepcopy

CATALOG_VERSION = "2026-12-17"

FEATURES = {
    "dashboard",
    "sales_funnel",
    "daily_analytics",
    "leftovers",
    "unit_economics",
    "search_seo",
    "product_cards",
    "auto_replies",
    "repricer",
    "autobidder",
    "ab_tests",
    "team_roles",
}


PLAN_DEFINITIONS = {
    "trial": {
        "name": "Пробный",
        "amount": 0.0,
        "duration_days": 14,
        "description": "Пробный доступ для знакомства с основными отчётами",
        "features": {
            "dashboard",
            "sales_funnel",
            "daily_analytics",
            "leftovers",
            "unit_economics",
            "search_seo",
            "product_cards",
            "auto_replies",
            "repricer",
            "autobidder",
            "ab_tests",
        },
        "limits": {
            "wb_cabinets": 1,
            "products": 100,
            "history_days": 30,
            "auto_reply_skus": 100,
            "repricer_skus": 10,
            "autobidder_campaigns": 1,
            "ab_tests": 1,
            "team_members": 1,
        },
    },
    "beginner": {
        "name": "Базовый",
        "amount": 990.0,
        "duration_days": 30,
        "description": "Ежедневная аналитика и безопасные автоматизации",
        "features": FEATURES,
        "limits": {
            "wb_cabinets": 2,
            "products": 500,
            "history_days": 365,
            "auto_reply_skus": 500,
            "repricer_skus": 50,
            "autobidder_campaigns": 100,
            "ab_tests": 50,
            "team_members": 5,
        },
    },
    "advanced": {
        "name": "Премиум",
        "amount": 1490.0,
        "duration_days": 30,
        "description": "Расширенные лимиты и совместная работа команды",
        "features": FEATURES,
        "limits": {
            "wb_cabinets": 5,
            "products": None,
            "history_days": 730,
            "auto_reply_skus": None,
            "repricer_skus": 500,
            "autobidder_campaigns": None,
            "ab_tests": None,
            "team_members": 50,
        },
    },
}


PLAN_CHOICES = (
    ("free", "Бесплатный"),
    ("trial", "Пробный"),
    ("beginner", "Базовый"),
    ("advanced", "Премиум"),
    ("expired", "Истекший"),
)

# Preserve obligations of already-paid accounts through their recorded end date.
LEGACY_PLAN_DEFINITIONS = deepcopy(PLAN_DEFINITIONS)
PLAN_DEFINITIONS["beginner"]["amount"] = 1290.0
PLAN_DEFINITIONS["advanced"]["amount"] = 2490.0
PLAN_DEFINITIONS["trial"]["limits"].update(parser_runs=2)
PLAN_DEFINITIONS["beginner"]["limits"].update(parser_runs=10, autobidder_campaigns=10, ab_tests=6)
PLAN_DEFINITIONS["advanced"]["limits"].update(
    products=1500, auto_reply_skus=1500, autobidder_campaigns=30,
    ab_tests=50, team_members=10, parser_runs=30,
)
for _plan in PLAN_DEFINITIONS.values():
    _plan["catalog_version"] = CATALOG_VERSION
    _plan["support"] = "Письменно, по рабочим дням, ответ в течение 2 рабочих дней"
    _plan["parser_policy"] = "Проверка цен на витрине и позиций в поиске WB. Одна загрузка публичной витрины продавца либо один HTTP-запрос поиска расходует одну общую попытку. Учитываются повторы и ошибки после начала. Автоматических доплат нет."


def subscription_plan_definition(subscription, *, at):
    until = getattr(subscription, "legacy_limits_until", None)
    catalog = LEGACY_PLAN_DEFINITIONS if until and at < until else PLAN_DEFINITIONS
    return catalog.get(subscription.plan)


def public_plan_catalog():
    """Return JSON-friendly plan data without exposing mutable globals."""

    result = deepcopy(PLAN_DEFINITIONS)
    for plan in result.values():
        plan["features"] = sorted(plan["features"])
    return result
