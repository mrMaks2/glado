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


def public_plan_catalog():
    """Return JSON-friendly plan data without exposing mutable globals."""

    result = deepcopy(PLAN_DEFINITIONS)
    for plan in result.values():
        plan["features"] = sorted(plan["features"])
    return result
