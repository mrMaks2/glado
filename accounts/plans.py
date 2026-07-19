"""Subscription plans and feature limits.

This module is deliberately dependency-free.  Billing, API permissions and the
frontend bootstrap all import the same catalogue so plan names cannot drift.
"""

from copy import deepcopy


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
        "description": "14 дней для знакомства с основными отчётами",
        "features": {
            "dashboard",
            "sales_funnel",
            "daily_analytics",
            "leftovers",
            "unit_economics",
            "search_seo",
            "product_cards",
            "auto_replies",
        },
        "limits": {
            "wb_cabinets": 1,
            "products": 30,
            "history_days": 14,
            "auto_replies_month": 50,
            "repricer_skus": 0,
            "autobidder_campaigns": 0,
            "ab_tests": 0,
            "team_members": 1,
        },
    },
    "beginner": {
        "name": "Базовый",
        "amount": 990.0,
        "duration_days": 30,
        "description": "Ежедневная аналитика и безопасные автоматизации",
        "features": FEATURES - {"team_roles"},
        "limits": {
            "wb_cabinets": 2,
            "products": 500,
            "history_days": 90,
            "auto_replies_month": 500,
            "repricer_skus": 50,
            "autobidder_campaigns": 5,
            "ab_tests": 2,
            "team_members": 1,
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
            "auto_replies_month": 5000,
            "repricer_skus": 500,
            "autobidder_campaigns": 50,
            "ab_tests": None,
            "team_members": 10,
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


def public_plan_catalog():
    """Return JSON-friendly plan data without exposing mutable globals."""

    result = deepcopy(PLAN_DEFINITIONS)
    for plan in result.values():
        plan["features"] = sorted(plan["features"])
    return result

