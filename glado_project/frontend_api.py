import hashlib
import json
import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import wraps

import redis
import requests
from celery.result import AsyncResult
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout, update_session_auth_hash
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.forms import UserLoginForm, UserRegistrationForm
from accounts.legal import (acceptance_snapshot, legal_launch_ready, public_manifest,
                            registration_available, validate_acceptance)
from accounts.entitlements import get_entitlement_context, has_entitlement, plan_limit
from accounts.identity import user_avatar_initial, user_display_name
from accounts.models import Subscription, UserProfile
from accounts.plans import CATALOG_VERSION, PLAN_DEFINITIONS, public_plan_catalog
from accounts.services import (
    EMAIL_VERIFICATION_RESEND_RESPONSE,
    PASSWORD_RESET_RESPONSE,
    email_action_allowed,
    get_user_from_uid,
    normalize_email,
    revoke_user_refresh_tokens,
    send_email_verification,
    send_password_reset,
)
from accounts.tokens import email_verification_token_generator
from accounts.utils.traffic_analysis import (
    get_traffic_stats,
    human_traffic_sources,
    mark_visitor_converted,
    normalize_period_days,
)
from accounts.utils.traffic_presence import (
    ONLINE_WINDOW_SECONDS,
    get_online_visitor_count,
    touch_online_visitor,
)
from api_tokens.forms import UserWbAPITokenForm
from api_tokens.models import TOKEN_RETENTION_DAYS, UserWBToken
from api_tokens.security import token_fingerprint
from api_tokens.services import (
    TokenSyncAlreadyRunning,
    TokenSyncNotRequired,
    reconcile_stale_token_sync,
    schedule_token_initial_sync,
    schedule_token_missing_sync,
    schedule_token_restore_sync,
    token_sync_gap,
)
from catalog.services import normalized_article_ids, scope_statistics, source_article_count, sync_token_catalog
from catalog.wb_catalog import get_all_wb_articles, split_wb_catalog_result
from leftovers.forms import StocksOrdersForm
from leftovers.models import UserResidual
from leftovers.views import prepare_report_data
from payments.models import Payment as PaymentModel
from payments.models import SubscriptionChange
from payments.services import payment_quote, schedule_downgrade
from payments.views import TBankPayment
from common.frontend_api import HasBillingAccess, HasTaskManagementAccess, feature_permission
from common.wb_transport import manual_storefront_enabled, wb_access
from common.wb_api import (
    WBAPIError,
    GLADO_REQUIRED_TOKEN_CATEGORIES,
    WB_FEATURE_TOKEN_REQUIREMENTS,
    WB_WRITE_FEATURES,
    get_accessible_wb_tokens,
    get_user_wb_token,
    get_wb_seller_info,
    inspect_wb_token_permissions,
    normalize_wb_token_value,
    resolve_wb_seller_id_from_token_value,
    validate_glado_wb_token,
    wb_token_access_profile,
)
from workspaces.services import (
    claim_pending_workspace_invitations,
    workspace_switcher_context,
)
from workspaces.access import user_has_workspace_capability, workspace_billing_user
from product_cards.services import (
    ProductCardAPIError,
    fetch_product_card,
    get_product_card_history,
    record_product_card_snapshot,
    reorder_product_images,
    update_product_card as update_wb_product_card,
    upload_product_media,
)
from statistics_app.forms import RabochkaForm, StatisticsForm
from statistics_app.models import Statics
from statistics_app.views import (
    invalidate_user_stats_cache,
    prepare_statistics_data,
)
from trafic_statistic.views import (
    get_active_sources_today,
    get_daily_traffic_stats,
    get_today_traffic_stats,
)
from workspaces.services import ensure_token_role

logger = logging.getLogger("frontend_api")
AuthUser = get_user_model()

REPORT_TYPE_CHOICES = [
    {"value": "stocks", "label": "Остатки по складам"},
    {"value": "cluster_stocks", "label": "Остатки по кластерам"},
    {"value": "orders", "label": "Заказы"},
    {"value": "needs", "label": "Потребности"},
    {"value": "turnover", "label": "Оборачиваемость"},
]


class RegistrationEmailDeliveryError(RuntimeError):
    """Rollback a registration when its mandatory verification mail cannot be queued."""

PERIOD_MULTIPLIER_CHOICES = [
    {"value": 1, "label": "14 дней"},
    {"value": 2, "label": "28 дней"},
    {"value": 3, "label": "42 дня"},
    {"value": 4, "label": "56 дней"},
    {"value": 5, "label": "70 дней"},
]


def json_safe(value):
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def parse_payload(request):
    if hasattr(request, "data"):
        data = request.data
        if data is None:
            return {}
        if hasattr(data, "dict"):
            return data.dict()
        return dict(data)

    content_type = request.META.get("CONTENT_TYPE", "")
    if "application/json" in content_type:
        try:
            return json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return {}
    return request.POST.copy()


def json_error(message, status=400, errors=None, code="request_failed"):
    payload = {"success": False, "error": message, "code": code}
    if errors:
        payload["errors"] = errors
    return JsonResponse(payload, status=status)


def history_limit_error(user, *dates):
    history_days = plan_limit(user, "history_days", default=0)
    if history_days is None:
        return None
    earliest = timezone.localdate() - timedelta(days=max(int(history_days), 1) - 1)
    requested_dates = [value for value in dates if value]
    if requested_dates and min(requested_dates) < earliest:
        return JsonResponse(
            {
                "success": False,
                "error": f"Тариф предоставляет историю за последние {history_days} дней",
                "code": "plan_limit",
                "earliest_available_date": earliest.isoformat(),
            },
            status=409,
        )
    return None


def form_errors(form):
    return json_safe(json.loads(form.errors.as_json()))


def first_form_error(form, default):
    for field_name, errors in form.errors.items():
        if not errors:
            continue
        message = str(errors[0])
        field = form.fields.get(field_name)
        return f"{field.label}: {message}" if field and field.label else message
    return default


def is_premium_user(user):
    return has_entitlement(user)


class HasPremiumAccess(BasePermission):
    message = "Для доступа нужна активная подписка"

    def has_permission(self, request, view):
        return is_premium_user(request.user)


HasDashboardAccess = feature_permission("dashboard")
HasSalesFunnelAccess = feature_permission("sales_funnel")
HasDailyAnalyticsAccess = feature_permission("daily_analytics")
HasLeftoversAccess = feature_permission("leftovers")
HasProductCardsAccess = feature_permission("product_cards")


class IsStaffUser(BasePermission):
    message = "Доступ разрешен только администраторам"

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def build_jwt_payload(user):
    refresh = RefreshToken.for_user(user)
    return {"token_type": "Bearer", "access": str(refresh.access_token)}, str(refresh)


def account_refresh_cookie_name(user_id):
    return f"{settings.JWT_ACCOUNT_COOKIE_PREFIX}{int(user_id)}"


def _set_refresh_cookie(response, name, refresh_token):
    response.set_cookie(
        name,
        refresh_token,
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        httponly=True,
        secure=settings.JWT_REFRESH_COOKIE_SECURE,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
        path=settings.JWT_REFRESH_COOKIE_PATH,
    )


def set_refresh_cookie(response, refresh_token, *, user_id=None):
    if user_id is None:
        try:
            user_id = RefreshToken(refresh_token)["user_id"]
        except (TokenError, KeyError, TypeError, ValueError):
            user_id = None
    _set_refresh_cookie(response, settings.JWT_REFRESH_COOKIE_NAME, refresh_token)
    if user_id is not None:
        _set_refresh_cookie(response, account_refresh_cookie_name(user_id), refresh_token)
    return response


def clear_account_refresh_cookie(response, user_id):
    response.delete_cookie(
        account_refresh_cookie_name(user_id),
        path=settings.JWT_REFRESH_COOKIE_PATH,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
    )
    return response


def clear_refresh_cookie(response, *, account_user_id=None):
    response.delete_cookie(
        settings.JWT_REFRESH_COOKIE_NAME,
        path=settings.JWT_REFRESH_COOKIE_PATH,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
    )
    if account_user_id is not None:
        clear_account_refresh_cookie(response, account_user_id)
    return response


def _account_plan_label(user):
    entitlement = get_entitlement_context(user)
    if entitlement.privileged:
        return "Административный"
    return PLAN_DEFINITIONS.get(entitlement.plan, {}).get("name", "Бесплатный")


def serialize_connected_account(user, *, active=False):
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user_display_name(user),
        "avatar_initial": user_avatar_initial(user),
        "plan_label": _account_plan_label(user),
        "is_active": bool(active),
    }


def connected_account_sessions(request):
    sessions = {}
    for cookie_name, token_value in request.COOKIES.items():
        if not cookie_name.startswith(settings.JWT_ACCOUNT_COOKIE_PREFIX):
            continue
        raw_user_id = cookie_name.removeprefix(settings.JWT_ACCOUNT_COOKIE_PREFIX)
        try:
            cookie_user_id = int(raw_user_id)
            refresh = RefreshToken(token_value)
            token_user_id = int(refresh["user_id"])
        except (TokenError, KeyError, TypeError, ValueError):
            continue
        if cookie_user_id == token_user_id:
            sessions[token_user_id] = token_value
    return sessions


def connected_accounts_context(request, *, active_user=None):
    account_ids = set(connected_account_sessions(request))

    if active_user and getattr(active_user, "is_authenticated", False):
        account_ids.add(active_user.id)

    users = {
        user.id: user
        for user in AuthUser.objects.filter(id__in=account_ids, is_active=True).order_by("username", "id")
    }
    active_id = active_user.id if active_user and getattr(active_user, "is_authenticated", False) else None
    items = [serialize_connected_account(user, active=user.id == active_id) for user in users.values()]
    items.sort(key=lambda item: (not item["is_active"], item["display_name"].lower(), item["id"]))
    return {"active_id": active_id, "items": items, "can_switch": len(items) > 1}


def blacklist_refresh_token(token_value, *, user_id=None):
    if not token_value:
        return
    try:
        refresh = RefreshToken(token_value)
        if user_id is not None and int(refresh["user_id"]) != int(user_id):
            return
        refresh.blacklist()
    except (TokenError, KeyError, TypeError, ValueError):
        pass


def frontend_task_cache_key(user_id, task_id):
    return f"frontend:leftovers:{user_id}:{task_id}"


def clear_leftovers_task_cache(user_id, task_id=None):
    if task_id:
        cache.delete(frontend_task_cache_key(user_id, task_id))
        return

    try:
        cache.delete_pattern(f"frontend:leftovers:{user_id}:*")
    except AttributeError:
        pass


def require_auth_json(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return json_error("Требуется авторизация", status=401)
        return view_func(request, *args, **kwargs)

    return wrapper


def require_premium_json(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return json_error("Требуется авторизация", status=401)
        if not is_premium_user(request.user):
            return json_error("Для доступа нужна активная подписка", status=403)
        return view_func(request, *args, **kwargs)

    return wrapper


def serialize_subscription(user):
    try:
        subscription = getattr(user, "subscription", None)
    except Subscription.DoesNotExist:
        subscription = None

    if not subscription:
        return None

    return {
        "plan": subscription.plan,
        "plan_label": subscription.get_plan_display(),
        "start_date": subscription.start_date,
        "end_date": subscription.end_date,
        "is_active": subscription.is_active,
        "auto_renew": subscription.auto_renew,
        "cancel_at_period_end": subscription.cancel_at_period_end,
        "next_plan": subscription.next_plan,
        "next_plan_label": subscription.get_next_plan_display() if subscription.next_plan else None,
        "legacy_limits_until": subscription.legacy_limits_until,
    }


def serialize_user(user):
    if not user.is_authenticated:
        return {"is_authenticated": False}

    try:
        profile = user.profile
    except UserProfile.DoesNotExist:
        profile = None

    entitlement = get_entitlement_context(user)
    return json_safe(
        {
            "is_authenticated": True,
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "display_name": user_display_name(user),
            "avatar_initial": user_avatar_initial(user),
            "is_staff": user.is_staff,
            "is_superuser": user.is_superuser,
            "can_access_premium": is_premium_user(user),
            "entitlements": {
                "active": entitlement.active,
                "plan": entitlement.plan,
                "features": sorted(entitlement.features),
                "limits": entitlement.limits,
                "reason": entitlement.reason,
                "end_date": entitlement.end_date,
                "privileged": entitlement.privileged,
            },
            "profile": {
                "subscription_plan": profile.subscription_plan if profile else "free",
                "subscription_end": profile.subscription_end if profile else None,
                "user_agreement": profile.user_agreement if profile else False,
                "is_active": profile.is_active if profile else user.is_active,
                "email_verified": bool(profile.email_verified_at) if profile else bool(user.is_active),
                "email_verified_at": profile.email_verified_at if profile else None,
                "email_verification_pending": profile.email_verification_pending if profile else False,
                "pending_email": profile.pending_email if profile else "",
            },
            "subscription": serialize_subscription(user),
        }
    )


def token_access_for_user(user, token):
    access = wb_token_access_profile(token)
    if getattr(user, "is_superuser", False):
        return {
            **access,
            "capabilities": sorted(WB_FEATURE_TOKEN_REQUIREMENTS),
            "permission_bypass": True,
        }
    return {**access, "permission_bypass": False}


def serialize_token(token, *, user=None):
    from statistics_app.history_sync import coverage
    reconcile_stale_token_sync(token)
    articles = normalized_article_ids(token)
    if token.deleted_at is not None:
        articles = list(dict.fromkeys(str(article).strip() for article in token.articul_numbers or [] if str(article).strip()))
    access = token_access_for_user(user, token) if user else wb_token_access_profile(token)
    sync_available = access["data_sync_allowed"] and bool(articles)
    gap = (
        token_sync_gap(token)
        if token.is_active and token.deleted_at is None and sync_available
        else None
    )
    return json_safe(
        {
            "id": token.id,
            "token_name": token.token_name,
            "articul_numbers": articles[:100],
            "more_articles": len(articles) > 100,
            "is_active": token.is_active,
            "has_jem": token.has_jem,
            "seller_id": token.seller_id,
            "articles_count": len(articles),
            "catalog_count": source_article_count(token),
            "history": coverage(token),
            "created_at": token.created_at,
            "updated_at": token.updated_at,
            "deleted_at": token.deleted_at,
            "restore_until": (
                token.deleted_at + timedelta(days=TOKEN_RETENTION_DAYS) if token.deleted_at else None
            ),
            "articles_synced_at": token.articles_synced_at,
            "initial_sync_status": token.initial_sync_status,
            "initial_sync_task_id": token.initial_sync_task_id,
            "initial_sync_error": token.initial_sync_error,
            "initial_sync_started_at": token.initial_sync_started_at,
            "initial_sync_completed_at": token.initial_sync_completed_at,
            "permissions": token.token_permissions,
            "read_only": token.token_read_only,
            "token_type": token.token_type,
            "expires_at": token.token_expires_at,
            "last_auth_error": token.last_auth_error,
            "full_access": access["full_access"],
            "permission_bypass": access.get("permission_bypass", False),
            "sync_available": sync_available,
            "capabilities": access["capabilities"],
            "missing_permissions": access["missing_categories"],
            "feature_missing_permissions": access["missing_by_feature"],
            "access_warning": access["warning"],
            "sync_gap": (
                {
                    "last_synced_at": gap.last_synced_at,
                    "elapsed_minutes": gap.elapsed_minutes,
                    "elapsed_hours": gap.elapsed_hours,
                    "elapsed_label": gap.elapsed_label,
                    "required": gap.is_stale,
                    "missing_days": gap.missing_days,
                    "date_from": gap.date_from,
                    "date_to": gap.date_to,
                }
                if gap
                else None
            ),
        }
    )


def can_manage_workspace_tokens(user):
    return user_has_workspace_capability(user, "manage_tokens")


TOKEN_BILLING_RELATIONS = ("user__subscription", "cabinet__workspace__organization__owner__subscription")


def serialize_tokens(user):
    if not user.is_authenticated:
        return {"active": [], "deleted": [], "active_count": 0, "max_tokens": 0, "can_manage": False}

    active = get_accessible_wb_tokens(user).select_related(*TOKEN_BILLING_RELATIONS).order_by("-created_at")
    deleted = (
        get_accessible_wb_tokens(user, include_deleted=True)
        .filter(
            deleted_at__isnull=False,
            deleted_at__gt=timezone.now() - timedelta(days=TOKEN_RETENTION_DAYS),
        )
        .select_related(*TOKEN_BILLING_RELATIONS)
        .order_by("-deleted_at")
    )
    return {
        "active": [serialize_token(token, user=user) for token in active],
        "deleted": [serialize_token(token, user=user) for token in deleted],
        "active_count": active.count(),
        "max_tokens": plan_limit(user, "wb_cabinets", default=0),
        "can_manage": can_manage_workspace_tokens(user),
    }


def serialize_payment(payment):
    return json_safe(
        {
            "id": payment.id,
            "amount": payment.amount,
            "subscription_plan": payment.subscription_plan,
            "subscription_plan_label": payment.get_subscription_plan_display(),
            "status": payment.status,
            "status_label": payment.get_status_display(),
            "can_be_deleted": payment.can_be_deleted(),
            "payment_url": payment.payment_url,
            "action": payment.action,
            "action_label": payment.get_action_display(),
            "period_start": payment.period_start,
            "period_end": payment.period_end,
            "refunded_amount": payment.refunded_amount,
            "refunded_at": payment.refunded_at,
            "reconciliation_reason": payment.reconciliation_reason,
            "created_at": payment.created_at,
            "updated_at": payment.updated_at,
            "contract_version": payment.contract_snapshot.get("version"),
            "contract_digest": payment.contract_snapshot.get("digest"),
        }
    )


def get_base_options(user):
    tokens = []
    if user.is_authenticated:
        tokens = [
            {
                "id": token.id,
                "name": token.token_name,
                "value": str(token.id),
                "label": token.token_name,
                "seller_id": token.seller_id,
                "read_only": token.token_read_only,
                "full_access": access["full_access"],
                "capabilities": access["capabilities"],
                "missing_permissions": access["missing_categories"],
                "feature_missing_permissions": access["missing_by_feature"],
                "access_warning": access["warning"],
                "articul_numbers": [
                    int(article) if str(article).isdigit() else article
                    for article in catalog_ids[:100]
                ],
                "articles_count": len(catalog_ids),
                "more_articles": len(catalog_ids) > 100,
            }
            for token in get_accessible_wb_tokens(user).select_related(*TOKEN_BILLING_RELATIONS).order_by("token_name")
            for access in [token_access_for_user(user, token)]
            for catalog_ids in [normalized_article_ids(token)]
        ]

    min_residual = 50
    if user.is_authenticated:
        try:
            min_residual = UserResidual.objects.get(user=user).min_residual
        except UserResidual.DoesNotExist:
            pass

    return {
        "tokens": tokens,
        "report_types": REPORT_TYPE_CHOICES,
        "period_multipliers": PERIOD_MULTIPLIER_CHOICES,
        "min_residual": min_residual,
        "product_card_cabinets": [
            {"value": token["id"], "label": token["name"], "articul_numbers": token.get("articul_numbers", [])}
            for token in tokens
        ],
    }


def check_redis_connection():
    try:
        r = redis.Redis(**settings.REDIS_CONNECTION_CONFIG)
        r.ping()
        return True
    except redis.ConnectionError:
        return False


def build_article_suggestions(user, *, token_id=None, query="", offset=0, limit=None):
    article_map = {}
    tokens = get_accessible_wb_tokens(user).select_related(*TOKEN_BILLING_RELATIONS)
    token_ids = []
    for token in tokens.order_by("pk"):
        if token_id and str(token.id) != str(token_id):
            continue
        token_ids.append(token.pk)
        for article in normalized_article_ids(token):
            item = article_map.setdefault(article, {
                "article": article,
                "product_name": "",
                "supplier_article": "",
                "img_url": "",
                "token_names": [],
                "token_ids": [],
            })
            if token.token_name and token.token_name not in item["token_names"]:
                item["token_names"].append(token.token_name)
            item["token_ids"].append(str(token.id))

    # Resolve exact/partial SKU matches without transferring an entire year.
    from django.db.models import OuterRef, Subquery
    if query:
        matching = {sku for sku in article_map if query in sku.lower()}
        if not query.isdecimal() or query not in article_map:
            details = Statics.objects.filter(token_id__in=token_ids).filter(
                Q(product_name__icontains=query) | Q(article_number_seller__icontains=query))
            for sku, pk in details.order_by().values_list("article_number_WB", "token_id").distinct().iterator():
                if sku in article_map and str(pk) in article_map[sku]["token_ids"]:
                    matching.add(sku)
        article_map = {key: article_map[key] for key in matching}
    if not query and limit:
        keys = sorted(article_map)[offset:offset+limit]
        article_map = {key: article_map[key] for key in keys}
    keys = list(article_map)
    latest = Statics.objects.filter(token_id=OuterRef("token_id"),
        article_number_WB=OuterRef("article_number_WB")).exclude(
        Q(img_url="") | Q(img_url__isnull=True), product_name="", article_number_seller=""
    ).order_by("-date", "-pk")
    for start in range(0, len(keys), 400):
        pairs = Statics.objects.filter(token_id__in=token_ids, article_number_WB__in=keys[start:start+400]
            ).order_by().values("token_id", "article_number_WB").distinct()
        latest_ids = pairs.annotate(last=Subquery(latest.values("pk")[:1])).values("last")
        for row in Statics.objects.filter(pk__in=latest_ids).order_by("-date", "-pk").values(
                "article_number_WB", "article_number_seller", "product_name", "img_url", "token_id"):
            item = article_map.get(str(row["article_number_WB"]).strip())
            if item and str(row["token_id"]) in item["token_ids"]:
                item["product_name"] = item["product_name"] or row["product_name"] or ""
                item["supplier_article"] = item["supplier_article"] or row["article_number_seller"] or ""
                item["img_url"] = item["img_url"] or row["img_url"] or ""

    return list(article_map.values())


def rank_article_suggestion(item, query):
    if not query:
        return (0, item["article"])

    article = item["article"].lower()
    supplier_article = item["supplier_article"].lower()
    product_name = item["product_name"].lower()

    if article == query:
        rank = 0
    elif article.startswith(query):
        rank = 1
    elif supplier_article.startswith(query):
        rank = 2
    elif product_name.startswith(query):
        rank = 3
    elif query in article:
        rank = 4
    elif query in supplier_article:
        rank = 5
    elif query in product_name:
        rank = 6
    else:
        rank = 7

    return (rank, item["article"])


@api_view(["GET"])
@permission_classes([AllowAny])
def bootstrap(request):
    from accounts.usage import public_data_authorized
    session = getattr(request, "session", {})
    workspaces = (
        workspace_switcher_context(request, create=True)
        if getattr(request.user, "is_authenticated", False)
        else {"active_id": None, "active": None, "items": [], "can_switch": False}
    )
    response = JsonResponse(
        json_safe(
            {
                "success": True,
                "theme": session.get("theme", "light"),
                "workspaces": workspaces,
                "user": serialize_user(request.user),
                "tokens": serialize_tokens(request.user),
                "options": get_base_options(request.user),
                "plans": public_plan_catalog(),
                "catalog_version": CATALOG_VERSION,
                "availability": {"official_sandbox": getattr(settings, "WB_OFFICIAL_SANDBOX", False),
                                 "payments": checkout_ready(), "storefront": public_data_authorized(),
                                 "search": public_data_authorized("search"),
                                 "manual_storefront": bool(request.user.is_superuser and manual_storefront_enabled()),
                                 "wb_read": wb_access(), "wb_write": wb_access(write=True)},
                "legal": public_manifest(),
                "registration_available": registration_available(),
            }
        )
    )
    response["Cache-Control"] = "private, no-store"
    return response


def checkout_ready():
    return bool(legal_launch_ready() and settings.PAYMENTS_ENABLED
                and settings.TBANK_RECEIPT_TAXATION and settings.TBANK_RECEIPT_TAX
                and settings.TBANK_TERMINAL_KEY and settings.TBANK_PASSWORD)


@api_view(["GET"])
@permission_classes([AllowAny])
def legal_documents_api(request):
    response = JsonResponse({"success": True, "legal": public_manifest(),
                             "availability": {"wb_read": wb_access()}, "registration_available": registration_available()})
    response["Cache-Control"] = "no-store"
    return response


@api_view(["POST"])
@permission_classes([AllowAny])
def login_api(request):
    data = parse_payload(request)
    form = UserLoginForm(data)
    if not form.is_valid():
        non_field_errors = form.errors.as_data().get("__all__", [])
        error_code = non_field_errors[0].code if non_field_errors else ""
        message = str(non_field_errors[0].message) if non_field_errors else "Проверьте логин и пароль"
        status = 403 if error_code in ("email_unverified", "account_disabled") else 401 if error_code == "invalid_login" else 400
        return json_error(message, status=status, errors=form_errors(form))

    user = authenticate(
        username=form.cleaned_data.get("username"),
        password=form.cleaned_data.get("password"),
    )
    if not user:
        return json_error("Не удалось авторизоваться", status=401)

    blacklist_refresh_token(request.COOKIES.get(account_refresh_cookie_name(user.id), ""))
    login(request, user)
    try:
        mark_visitor_converted(request, user)
    except DatabaseError as exc:
        logger.info("Traffic conversion mark failed on login: %s", exc)

    auth, refresh_token = build_jwt_payload(user)
    response = JsonResponse(
        {
            "success": True,
            "auth": auth,
            "user": serialize_user(user),
            "tokens": serialize_tokens(user),
        }
    )
    set_refresh_cookie(response, refresh_token, user_id=user.id)
    return response


@api_view(["POST"])
@permission_classes([AllowAny])
def register_api(request):
    if not registration_available():
        return json_error("Регистрация временно закрыта: подготовка обработки данных ещё не завершена.", status=503)
    data = parse_payload(request)
    form = UserRegistrationForm(data)
    if not form.is_valid():
        return json_error(
            first_form_error(form, "Не удалось зарегистрировать пользователя"),
            errors=form_errors(form),
        )

    try:
        with transaction.atomic():
            new_user = form.save()
            profile = new_user.profile
            profile.agreement_version = public_manifest()["version"]
            profile.agreement_accepted_at = timezone.now()
            profile.agreement_ip = request.META.get("REMOTE_ADDR") or None
            profile.agreement_user_agent = (request.META.get("HTTP_USER_AGENT") or "")[:1000]
            profile.agreement_snapshot = acceptance_snapshot(request)
            profile.agreement_snapshot["acceptance"]["actor_id"] = new_user.pk
            profile.save(update_fields=["agreement_version", "agreement_accepted_at", "agreement_ip",
                                        "agreement_user_agent", "agreement_snapshot"])
            try:
                send_email_verification(new_user)
            except Exception as exc:
                logger.exception("Registration email delivery failed")
                raise RegistrationEmailDeliveryError from exc
    except RegistrationEmailDeliveryError:
        return json_error(
            "Не удалось отправить письмо подтверждения. Повторите попытку позже или свяжитесь с поддержкой.",
            status=503,
        )

    try:
        mark_visitor_converted(request, new_user)
    except DatabaseError as exc:
        logger.info("Traffic conversion mark failed on registration: %s", exc)

    return JsonResponse(
        {
            "success": True,
            "requires_email_verification": True,
            "email": new_user.email,
            "message": "Регистрация завершена. Мы отправили ссылку подтверждения на указанный email.",
            "trial_days": 14,
            "subscription_plan": "Пробный",
        },
        status=201,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def verify_email_api(request):
    data = parse_payload(request)
    uid = data.get("uid")
    token = data.get("token")
    user = get_user_from_uid(uid)
    if not user or not token:
        return json_error("Ссылка подтверждения недействительна или устарела.", status=400)

    try:
        profile = user.profile
    except ObjectDoesNotExist:
        profile = None
    if user.is_active and profile and profile.email_verified_at and not profile.pending_email:
        return JsonResponse({"success": True, "already_verified": True, "message": "Email уже подтверждён."})
    if not profile or not profile.email_verification_pending or not email_verification_token_generator.check_token(user, token):
        return json_error("Ссылка подтверждения недействительна или устарела.", status=400)

    accepted_memberships = []
    with transaction.atomic():
        user = AuthUser.objects.select_for_update().get(pk=user.pk)
        profile = UserProfile.objects.select_for_update().filter(user=user).first()
        if not profile or not profile.email_verification_pending or not email_verification_token_generator.check_token(user, token):
            return json_error("Ссылка подтверждения недействительна или устарела.", status=400)
        pending_email = normalize_email(profile.pending_email)
        if pending_email:
            if AuthUser.objects.filter(email__iexact=pending_email).exclude(pk=user.pk).exists():
                return json_error("Этот email уже используется другим аккаунтом.", status=409)
            user.email = pending_email
        user.is_active = True
        user.save(update_fields=["email", "is_active"])
        profile.email_verified_at = timezone.now()
        profile.email_verification_pending = False
        profile.pending_email = ""
        profile.is_active = True
        profile.save(update_fields=["email_verified_at", "email_verification_pending", "pending_email", "is_active"])
        accepted_memberships = claim_pending_workspace_invitations(user)

    message = (
        "Email подтверждён. Приглашение принято — после входа откроется кабинет вашей команды."
        if accepted_memberships
        else "Email подтверждён и сохранён."
    )
    from accounts.journey import record_server_event
    record_server_event(user, "email_verified", request=request)
    return JsonResponse({"success": True, "message": message, "joined_workspaces": len(accepted_memberships)})


@api_view(["POST"])
@permission_classes([AllowAny])
def resend_email_verification_api(request):
    data = parse_payload(request)
    email = normalize_email(data.get("email"))
    try:
        validate_email(email)
    except ValidationError:
        return json_error("Введите корректный email.", status=400)

    if email_action_allowed("verify", email, request):
        users = AuthUser.objects.filter(profile__email_verification_pending=True).filter(
            Q(email__iexact=email, is_active=False) | Q(profile__pending_email__iexact=email)
        ).order_by("id")
        for user in users:
            try:
                send_email_verification(user)
            except Exception:
                logger.exception("Verification email resend failed for user %s", user.pk)

    return JsonResponse({"success": True, "message": EMAIL_VERIFICATION_RESEND_RESPONSE})


@api_view(["POST"])
@permission_classes([AllowAny])
def password_reset_request_api(request):
    data = parse_payload(request)
    email = normalize_email(data.get("email"))
    try:
        validate_email(email)
    except ValidationError:
        return json_error("Введите корректный email.", status=400)

    if email_action_allowed("password-reset", email, request):
        users = AuthUser.objects.filter(email__iexact=email, is_active=True).order_by("id")
        for user in users:
            if not user.has_usable_password():
                continue
            try:
                send_password_reset(user)
            except Exception:
                logger.exception("Password reset email delivery failed for user %s", user.pk)

    return JsonResponse({"success": True, "message": PASSWORD_RESET_RESPONSE})


@api_view(["POST"])
@permission_classes([AllowAny])
def password_reset_confirm_api(request):
    data = parse_payload(request)
    user = get_user_from_uid(data.get("uid"))
    token = data.get("token")
    if not user or not token or not user.is_active or not default_token_generator.check_token(user, token):
        return json_error("Ссылка восстановления недействительна или устарела.", status=400)

    form = SetPasswordForm(
        user,
        data={
            "new_password1": data.get("password"),
            "new_password2": data.get("password2"),
        },
    )
    if not form.is_valid():
        return json_error(first_form_error(form, "Проверьте новый пароль."), errors=form_errors(form))

    with transaction.atomic():
        user = AuthUser.objects.select_for_update().get(pk=user.pk)
        if not default_token_generator.check_token(user, token):
            return json_error("Ссылка восстановления недействительна или устарела.", status=400)
        form = SetPasswordForm(
            user,
            data={
                "new_password1": data.get("password"),
                "new_password2": data.get("password2"),
            },
        )
        if not form.is_valid():
            return json_error(first_form_error(form, "Проверьте новый пароль."), errors=form_errors(form))
        form.save()
        revoke_user_refresh_tokens(user)

    logout(request)
    return clear_refresh_cookie(JsonResponse({"success": True, "message": "Пароль изменён. Войдите с новым паролем."}))


@api_view(["POST"])
@permission_classes([AllowAny])
def refresh_token_api(request):
    token_value = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME, "")
    if not token_value:
        return json_error("Сессия истекла. Войдите снова.", status=401)
    try:
        old_refresh = RefreshToken(token_value)
        user = AuthUser.objects.filter(pk=old_refresh["user_id"], is_active=True).first()
        if not user:
            raise TokenError("User is inactive")
        old_refresh.blacklist()
        auth, refresh_token = build_jwt_payload(user)
    except (TokenError, KeyError):
        return clear_refresh_cookie(json_error("Сессия истекла. Войдите снова.", status=401))

    response = JsonResponse({"success": True, **auth})
    set_refresh_cookie(response, refresh_token, user_id=user.id)
    return response


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def connected_accounts_api(request):
    response = JsonResponse(
        {
            "success": True,
            "accounts": connected_accounts_context(request, active_user=request.user),
        }
    )
    active_refresh = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME, "")
    if active_refresh:
        try:
            refresh = RefreshToken(active_refresh)
            if int(refresh["user_id"]) == request.user.id:
                _set_refresh_cookie(response, account_refresh_cookie_name(request.user.id), active_refresh)
        except (TokenError, KeyError, TypeError, ValueError):
            pass
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def switch_account_api(request):
    data = parse_payload(request)
    try:
        account_id = int(data.get("account_id"))
    except (TypeError, ValueError):
        return json_error("Выберите аккаунт.", status=400)

    cookie_name = account_refresh_cookie_name(account_id)
    token_value = request.COOKIES.get(cookie_name, "")
    try:
        old_refresh = RefreshToken(token_value)
        token_user_id = int(old_refresh["user_id"])
        if token_user_id != account_id:
            raise TokenError("Account does not match refresh token")
        user = AuthUser.objects.filter(pk=account_id, is_active=True).first()
        if not user:
            raise TokenError("User is inactive")
        old_refresh.blacklist()
        auth, refresh_token = build_jwt_payload(user)
    except (TokenError, KeyError, TypeError, ValueError):
        response = json_error(
            "Сессия аккаунта истекла. Войдите в него снова.",
            status=409,
            code="account_session_expired",
        )
        return clear_account_refresh_cookie(response, account_id)

    login(request, user)
    response = JsonResponse(
        {
            "success": True,
            "auth": auth,
            "user": serialize_user(user),
            "tokens": serialize_tokens(user),
        }
    )
    set_refresh_cookie(response, refresh_token, user_id=user.id)
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def logout_account_api(request):
    data = parse_payload(request)
    try:
        account_id = int(data.get("account_id"))
    except (TypeError, ValueError):
        return json_error("Выберите аккаунт.", status=400)

    active_account_id = request.user.id
    token_value = request.COOKIES.get(account_refresh_cookie_name(account_id), "")
    if account_id == active_account_id and not token_value:
        token_value = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME, "")
    blacklist_refresh_token(token_value, user_id=account_id)

    if account_id != active_account_id:
        response = JsonResponse(
            {
                "success": True,
                "signed_out_account_id": account_id,
                "active_account_id": active_account_id,
                "has_active_account": True,
            }
        )
        return clear_account_refresh_cookie(response, account_id)

    remaining_sessions = connected_account_sessions(request)
    remaining_sessions.pop(account_id, None)
    for next_account_id in sorted(remaining_sessions):
        try:
            old_refresh = RefreshToken(remaining_sessions[next_account_id])
            user = AuthUser.objects.filter(pk=next_account_id, is_active=True).first()
            if not user or int(old_refresh["user_id"]) != next_account_id:
                continue
            old_refresh.blacklist()
            auth, refresh_token = build_jwt_payload(user)
        except (TokenError, KeyError, TypeError, ValueError):
            continue

        login(request, user)
        response = JsonResponse(
            {
                "success": True,
                "signed_out_account_id": account_id,
                "active_account_id": user.id,
                "has_active_account": True,
                "auth": auth,
                "user": serialize_user(user),
                "tokens": serialize_tokens(user),
            }
        )
        set_refresh_cookie(response, refresh_token, user_id=user.id)
        return clear_account_refresh_cookie(response, account_id)

    logout(request)
    response = JsonResponse(
        {
            "success": True,
            "signed_out_account_id": account_id,
            "active_account_id": None,
            "has_active_account": False,
        }
    )
    return clear_refresh_cookie(response, account_user_id=account_id)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def logout_api(request):
    current_user_id = request.user.id
    refresh_token = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME, "")
    blacklist_refresh_token(refresh_token)
    logout(request)
    return clear_refresh_cookie(JsonResponse({"success": True}), account_user_id=current_user_id)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def theme_api(request):
    data = parse_payload(request)
    theme = data.get("theme", "light")
    request.session["theme"] = theme
    return JsonResponse({"success": True, "theme": theme})


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def profile_api(request):
    if request.method == "GET":
        return JsonResponse({"success": True, "user": serialize_user(request.user)})

    data = parse_payload(request)
    user = request.user
    username = str(data.get("username", user.username)).strip()
    first_name = str(data.get("first_name", user.first_name)).strip()
    last_name = str(data.get("last_name", user.last_name)).strip()
    requested_email = normalize_email(data.get("email", user.email))

    if not username:
        return json_error("Укажите логин.", status=400)
    username_field = AuthUser._meta.get_field("username")
    if len(username) > username_field.max_length:
        return json_error(f"Логин должен быть не длиннее {username_field.max_length} символов.", status=400)
    try:
        username_field.run_validators(username)
    except ValidationError as exc:
        return json_error("Логин содержит недопустимые символы.", status=400, errors={"username": exc.messages})
    if AuthUser.objects.filter(username__iexact=username).exclude(pk=user.pk).exists():
        return json_error("Этот логин уже занят.", status=409)
    if len(first_name) > AuthUser._meta.get_field("first_name").max_length:
        return json_error("Имя слишком длинное.", status=400)
    if len(last_name) > AuthUser._meta.get_field("last_name").max_length:
        return json_error("Фамилия слишком длинная.", status=400)
    try:
        validate_email(requested_email)
    except ValidationError:
        return json_error("Введите корректный email.", status=400)
    if AuthUser.objects.filter(email__iexact=requested_email).exclude(pk=user.pk).exists():
        return json_error("Этот email уже используется другим аккаунтом.", status=409)
    if UserProfile.objects.filter(pending_email__iexact=requested_email).exclude(user=user).exists():
        return json_error("Этот email уже ожидает подтверждения в другом аккаунте.", status=409)

    current_email = normalize_email(user.email)
    current_pending_email = normalize_email(getattr(getattr(user, "profile", None), "pending_email", ""))
    effective_email = current_pending_email or current_email
    username_changed = username.casefold() != str(user.username or "").casefold()
    email_changed = requested_email.casefold() != current_email.casefold()
    email_value_changed = requested_email.casefold() != effective_email.casefold()
    sensitive_email_changed = email_value_changed and requested_email.casefold() != current_email.casefold()
    if (username_changed or sensitive_email_changed) and not user.check_password(str(data.get("current_password") or "")):
        return json_error(
            "Для смены логина или email укажите текущий пароль.",
            status=400,
            errors={"current_password": [{"message": "Текущий пароль указан неверно.", "code": "invalid"}]},
        )

    changed_fields = []
    if username_changed:
        changed_fields.append("логин")
    if email_value_changed:
        changed_fields.append("email")
    if first_name != user.first_name or last_name != user.last_name:
        changed_fields.append("ФИО")

    try:
        with transaction.atomic():
            locked_user = AuthUser.objects.select_for_update().get(pk=user.pk)
            if (username_changed or sensitive_email_changed) and not locked_user.check_password(
                str(data.get("current_password") or "")
            ):
                return json_error("Текущий пароль указан неверно.", status=400)
            profile, _created = UserProfile.objects.select_for_update().get_or_create(user=locked_user)
            locked_user.username = username
            locked_user.first_name = first_name
            locked_user.last_name = last_name
            locked_user.save(update_fields=["username", "first_name", "last_name"])

            if email_changed:
                should_send = profile.pending_email.casefold() != requested_email.casefold()
                profile.pending_email = requested_email
                profile.email_verification_pending = True
                profile.save(update_fields=["pending_email", "email_verification_pending"])
                if should_send:
                    send_email_verification(locked_user)
            elif profile.pending_email:
                profile.pending_email = ""
                profile.email_verification_pending = False
                profile.save(update_fields=["pending_email", "email_verification_pending"])
    except Exception:
        logger.exception("Profile update failed for user %s", user.pk)
        return json_error("Не удалось сохранить профиль или отправить письмо. Повторите попытку позже.", status=503)

    user.refresh_from_db()
    if changed_fields:
        try:
            from workspaces.models import AuditEvent, Membership

            memberships = Membership.objects.filter(user=user, is_active=True).select_related("workspace")
            AuditEvent.objects.bulk_create(
                [
                    AuditEvent(
                        workspace=item.workspace,
                        actor=user,
                        action="profile_updated",
                        entity_type="user",
                        entity_id=str(user.pk),
                        reason=f"Изменены: {', '.join(changed_fields)}",
                        after={"fields": changed_fields},
                    )
                    for item in memberships
                ]
            )
        except DatabaseError:
            logger.warning("Profile audit write failed for user %s", user.pk, exc_info=True)
    message = (
        f"Основные данные сохранены. Подтвердите новый email {requested_email}."
        if email_changed
        else "Профиль сохранён."
    )
    return JsonResponse({"success": True, "message": message, "user": serialize_user(user)})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def profile_email_verification_api(request):
    user = request.user
    profile, _created = UserProfile.objects.get_or_create(user=user)
    if profile.email_verified_at and not profile.pending_email:
        return JsonResponse(
            {
                "success": True,
                "already_verified": True,
                "message": "Email уже подтверждён.",
                "user": serialize_user(user),
            }
        )

    recipient = normalize_email(profile.pending_email or user.email)
    try:
        validate_email(recipient)
    except ValidationError:
        return json_error(
            "Сначала укажите корректный email и сохраните профиль.",
            status=400,
            code="email_required",
        )

    if not email_action_allowed("verify", recipient, request):
        return json_error(
            "Письмо уже отправлялось недавно. Повторите попытку через минуту.",
            status=429,
            code="email_rate_limited",
        )

    try:
        with transaction.atomic():
            locked_user = AuthUser.objects.select_for_update().get(pk=user.pk)
            locked_profile, _created = UserProfile.objects.select_for_update().get_or_create(user=locked_user)
            if locked_profile.email_verified_at and not locked_profile.pending_email:
                return JsonResponse(
                    {
                        "success": True,
                        "already_verified": True,
                        "message": "Email уже подтверждён.",
                        "user": serialize_user(locked_user),
                    }
                )
            if not locked_profile.email_verification_pending:
                locked_profile.email_verification_pending = True
                locked_profile.save(update_fields=["email_verification_pending"])
            send_email_verification(locked_user)
    except Exception:
        logger.exception("Profile verification email delivery failed for user %s", user.pk)
        return json_error(
            "Не удалось отправить письмо. Повторите попытку позже.",
            status=503,
            code="email_delivery_failed",
        )

    locked_user.refresh_from_db()
    return JsonResponse(
        {
            "success": True,
            "message": f"Письмо с подтверждением отправлено на {recipient}.",
            "user": serialize_user(locked_user),
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def profile_password_api(request):
    data = parse_payload(request)
    user = request.user
    if not user.check_password(str(data.get("current_password") or "")):
        return json_error("Текущий пароль указан неверно.", status=400)
    if user.check_password(str(data.get("password") or "")):
        return json_error("Новый пароль должен отличаться от текущего.", status=400)

    form = SetPasswordForm(
        user,
        data={
            "new_password1": data.get("password"),
            "new_password2": data.get("password2"),
        },
    )
    if not form.is_valid():
        return json_error(first_form_error(form, "Проверьте новый пароль."), errors=form_errors(form))

    with transaction.atomic():
        user = AuthUser.objects.select_for_update().get(pk=user.pk)
        if not user.check_password(str(data.get("current_password") or "")):
            return json_error("Текущий пароль указан неверно.", status=400)
        if user.check_password(str(data.get("password") or "")):
            return json_error("Новый пароль должен отличаться от текущего.", status=400)
        form = SetPasswordForm(
            user,
            data={
                "new_password1": data.get("password"),
                "new_password2": data.get("password2"),
            },
        )
        if not form.is_valid():
            return json_error(first_form_error(form, "Проверьте новый пароль."), errors=form_errors(form))
        form.save()
        revoke_user_refresh_tokens(user)

    update_session_auth_hash(request, user)
    auth, refresh_token = build_jwt_payload(user)
    response = JsonResponse(
        {
            "success": True,
            "message": "Пароль изменён. Остальные сеансы завершены.",
            "auth": auth,
            "user": serialize_user(user),
        }
    )
    set_refresh_cookie(response, refresh_token, user_id=user.id)
    return response


def inspect_token_connection(
    api_token_wb,
    token_info,
    *,
    fallback_articles=(),
    fallback_seller_id="",
):
    """Read what the token allows without preventing the token itself from being saved."""
    token_info = {**token_info, "categories": list(token_info["categories"])}
    articles = list(fallback_articles or [])
    product_details = []
    seller_id = str(fallback_seller_id or "")
    auth_error = ""
    warnings = []

    if "Контент" in token_info["categories"]:
        try:
            articles, product_details = split_wb_catalog_result(
                get_all_wb_articles(api_token_wb, include_details=True)
            )
        except WBAPIError as exc:
            if exc.status_code == 401:
                auth_error = "WB отклонил авторизацию токена"
            elif exc.status_code == 403:
                token_info["categories"].remove("Контент")
                warnings.append("WB не подтвердил доступ к категории «Контент»")
            else:
                warnings.append("список товаров временно не удалось обновить")

    try:
        seller_id = resolve_wb_seller_id_from_token_value(api_token_wb) or seller_id
    except WBAPIError as exc:
        if exc.status_code == 401:
            auth_error = "WB отклонил авторизацию токена"
        else:
            warnings.append("ID кабинета временно не удалось проверить")

    token_info["missing_categories"] = [
        category
        for category in GLADO_REQUIRED_TOKEN_CATEGORIES
        if category not in token_info["categories"]
    ]
    return token_info, articles, product_details, seller_id, auth_error, warnings


def token_response_warning(token_access, connection_warnings):
    parts = [token_access["warning"], *connection_warnings]
    return " ".join(part.strip() for part in parts if part and part.strip())


TOKEN_CHECK_RESOURCE_LABELS = {
    "sales_funnel": "Воронка",
    "daily_analytics": "Аналитика по дням",
    "leftovers": "Остатки и поставки",
    "unit_economics": "Юнит-экономика",
    "search_seo": "Поиск и SEO",
    "product_cards": "Карточки товаров",
    "auto_replies": "Автоответы",
    "repricer": "Репрайсер",
    "autobidder": "Реклама и автобиддер",
    "ab_tests": "A/B-тесты",
}


def _token_check_resources(token_info, *, usable=True):
    categories = set(token_info.get("categories") or [])
    read_only = bool(token_info.get("read_only"))
    resources = []
    for feature, required in WB_FEATURE_TOKEN_REQUIREMENTS.items():
        missing = sorted(set(required) - categories)
        read_access = usable and not missing
        write_access = read_access and feature in WB_WRITE_FEATURES and not read_only
        resources.append(
            {
                "key": feature,
                "name": TOKEN_CHECK_RESOURCE_LABELS.get(feature, feature),
                "required_categories": list(required),
                "read": read_access,
                "write": write_access,
                "missing_categories": missing,
                "write_required": feature in WB_WRITE_FEATURES,
            }
        )
    return resources


@api_view(["POST"])
@permission_classes([HasDashboardAccess])
def token_check_api(request):
    """Inspect an unsaved WB token and verify its cabinet without persisting it."""

    data = parse_payload(request)
    api_token_wb = normalize_wb_token_value(data.get("api_token_wb"))
    if len(api_token_wb) < 10:
        return json_error("Введите WB API токен длиной не менее 10 символов.")

    token_info = inspect_wb_token_permissions(api_token_wb)
    if not token_info["payload"]:
        return json_error("WB API токен должен быть корректным JWT.")

    simulator_token = token_info["payload"].get("iss") == "glado-wb-simulator"
    token_type = "test" if simulator_token else token_info["token_type"]
    is_compatible = bool(token_info["is_basic"] and not token_info["expired"])
    live_status = "not_checked"
    live_message = "Живая проверка WB не запускалась для этого типа токена."
    seller_id = ""

    if token_info["expired"]:
        live_status = "expired"
        live_message = "Срок действия токена истёк."
    elif token_info["is_basic"] or simulator_token:
        try:
            seller_info = get_wb_seller_info(api_token_wb)
            seller_id = next(
                (
                    str(seller_info.get(key))
                    for key in ("seller_id", "sellerId", "supplier_id", "supplierId", "supplierID", "sid")
                    if seller_info.get(key) not in ("", None)
                ),
                "",
            )
            if seller_id:
                live_status = "verified"
                live_message = "WB подтвердил доступ к кабинету."
            else:
                live_status = "unavailable"
                live_message = "WB ответил без идентификатора кабинета. Права показаны по данным JWT."
        except WBAPIError as exc:
            if exc.status_code in {401, 403}:
                is_compatible = False
                live_status = "rejected"
                live_message = "WB отклонил авторизацию этого токена."
            else:
                live_status = "unavailable"
                live_message = "Не удалось завершить живую проверку WB. Права показаны по данным JWT."
        except (ValidationError, requests.RequestException):
            live_status = "unavailable"
            live_message = "Не удалось завершить живую проверку WB. Права показаны по данным JWT."

    if not token_info["is_basic"] and not simulator_token:
        live_status = "unsupported"
        live_message = "Для подключения GlaDO нужен Basic Token без сервисного секрета."

    usable_for_permissions = bool(is_compatible or (simulator_token and live_status == "verified"))
    categories = set(token_info["categories"])
    missing_categories = [category for category in GLADO_REQUIRED_TOKEN_CATEGORIES if category not in categories]
    full_access = bool(is_compatible and not missing_categories and not token_info["read_only"])
    if not is_compatible:
        check_status = "unsupported" if not token_info["is_basic"] else "invalid"
        if simulator_token:
            check_message = "Это Test Token WB Simulator. Для рабочего подключения GlaDO нужен Basic Token."
        else:
            check_message = live_message
    elif full_access:
        check_status = "ready"
        check_message = "Токен подходит для GlaDO: доступны все категории и операции записи."
    else:
        check_status = "limited"
        check_message = "Токен подходит для подключения, но часть разделов или операций будет недоступна."

    return JsonResponse(
        {
            "success": True,
            "status": check_status,
            "message": check_message,
            "token": {
                "type": token_type,
                "is_basic": bool(token_info["is_basic"]),
                "read_only": bool(token_info["read_only"]),
                "expired": bool(token_info["expired"]),
                "expires_at": token_info["expires_at"] or None,
                "simulator": simulator_token,
            },
            "live_check": {
                "status": live_status,
                "message": live_message,
                "seller_id": seller_id,
            },
            "categories": [
                {
                    "name": category,
                    "available": category in categories and usable_for_permissions,
                    "read": category in categories and usable_for_permissions,
                    "write": category in categories and usable_for_permissions and not token_info["read_only"],
                }
                for category in GLADO_REQUIRED_TOKEN_CATEGORIES
            ],
            "resources": _token_check_resources(token_info, usable=usable_for_permissions),
            "missing_categories": missing_categories,
            "full_access": full_access,
        }
    )


@api_view(["GET", "POST"])
@permission_classes([HasDashboardAccess])
def tokens_api(request):
    user = request.user
    if request.method == "GET":
        return JsonResponse({"success": True, "tokens": serialize_tokens(user)})

    if not can_manage_workspace_tokens(user):
        return json_error(
            "Подключать новые кабинеты WB могут только владелец и администратор организации.",
            status=403,
        )

    accessible_tokens = get_accessible_wb_tokens(user)
    active_tokens_count = accessible_tokens.count()
    allowed_tokens = plan_limit(user, "wb_cabinets", default=0)
    if allowed_tokens is not None and active_tokens_count >= allowed_tokens:
        return json_error(f"Лимит кабинетов для текущего тарифа: {allowed_tokens}.", status=400)

    data = parse_payload(request)
    form = UserWbAPITokenForm(data)
    form.user = user
    if not form.is_valid():
        return json_error("Проверьте данные токена", errors=form_errors(form))

    if not check_redis_connection():
        return json_error("Временная ошибка сервиса. Попробуйте позже.", status=503)

    api_token_wb = form.cleaned_data.get("api_token_wb")
    token_name = form.cleaned_data.get("token_name") or "Основной токен"
    has_jem = bool(form.cleaned_data.get("has_jem"))
    try:
        token_info = validate_glado_wb_token(api_token_wb, require_full_access=False)
    except ValidationError as exc:
        return json_error(str(exc), status=400)

    token_hash = token_fingerprint(api_token_wb)

    existing_active = accessible_tokens
    if existing_active.filter(token_hash=token_hash).exists():
        return json_error("Токен с таким значением уже существует среди ваших активных токенов.")
    if existing_active.filter(token_name=token_name).exists():
        return json_error(f'Токен с названием "{token_name}" уже существует. Выберите другое название.')

    try:
        (
            token_info,
            articles,
            product_details,
            seller_id,
            auth_error,
            connection_warnings,
        ) = inspect_token_connection(api_token_wb, token_info)
        with transaction.atomic():
            token = UserWBToken.objects.create(
                user=user,
                wb_api_token=api_token_wb,
                token_name=token_name,
                articul_numbers=articles,
                has_jem=has_jem,
                seller_id=seller_id,
                articles_synced_at=timezone.now(),
                token_permissions=token_info["categories"],
                token_read_only=token_info["read_only"],
                token_type=token_info["token_type"],
                token_expires_at=datetime.fromtimestamp(token_info["expires_at"], tz=timezone.get_current_timezone()) if token_info["expires_at"] else None,
                last_auth_error=auth_error,
            )
            sync_token_catalog(token, articles, product_details=product_details)

        token_access = wb_token_access_profile(token)
        if token_access["data_sync_allowed"] and token.articul_numbers:
            sync_task = schedule_token_initial_sync(token)
        else:
            token.initial_sync_status = "failed" if auth_error else "completed"
            token.initial_sync_completed_at = timezone.now()
            token.initial_sync_error = auth_error
            token.save(update_fields=["initial_sync_status", "initial_sync_completed_at", "initial_sync_error", "updated_at"])
            sync_task = None
    except ValidationError as exc:
        return json_error(str(exc))
    except WBAPIError as exc:
        return json_error(f"WB API returned error {exc.status_code or ''}", status=502, errors=exc.payload)
    except requests.RequestException as exc:
        logger.error("WB API connection error: %s", exc)
        return json_error(f"Ошибка соединения с WB API: {exc}", status=502)
    except Exception as exc:
        logger.exception("Unexpected token registration error")
        return json_error(f"Произошла непредвиденная ошибка: {exc}", status=500)

    active_count = len(normalized_article_ids(token))
    catalog_count = source_article_count(token)
    if active_count < catalog_count:
        connection_warnings = [*connection_warnings, (
            f"По тарифу доступны первые {active_count} из {catalog_count} полученных товаров. "
            "Перед расчётом проверьте состав рабочего каталога."
        )]
    warning = token_response_warning(token_access, connection_warnings)
    return JsonResponse(
        {
            "success": True,
            "token": serialize_token(token, user=user),
            "tokens": serialize_tokens(user),
            "articles_count": active_count,
            "catalog_count": catalog_count,
            "initial_sync_scheduled": sync_task is not None,
            "warning": warning,
            "message": (
                (
                    (f"Токен добавлен с ограниченными правами. {warning} "
                     if token_access["warning"] else f"Токен добавлен. {warning} ")
                    if warning
                    else f"Токен добавлен. Загружено товаров: {len(token.articul_numbers or [])}. "
                )
                + (
                    "Первичная синхронизация поставлена в очередь."
                    if sync_task is not None
                    else (
                        ""
                        if warning
                        else "Товары загружены, но первичную синхронизацию не удалось поставить в очередь."
                    )
                )
            ).strip(),
        },
        status=201,
    )


@api_view(["PUT", "DELETE", "POST"])
@permission_classes([HasDashboardAccess])
def token_detail_api(request, token_id):
    user = request.user
    token = get_object_or_404(get_accessible_wb_tokens(user), id=token_id)
    active_workspace_id = getattr(user, "_glado_active_workspace_id", None)
    try:
        token_workspace_id = token.cabinet.workspace_id
    except ObjectDoesNotExist:
        token_workspace_id = None
    if active_workspace_id and token_workspace_id not in {None, active_workspace_id}:
        return json_error("Кабинет WB не найден в выбранном рабочем столе", status=404)
    if not can_manage_workspace_tokens(user):
        return json_error(
            "Изменять кабинеты WB могут только владелец и администратор организации.",
            status=403,
        )

    if request.method == "DELETE":
        token_name = token.token_name
        token.delete()
        sync_token_catalog(token, token.articul_numbers)
        return JsonResponse(
            {
                "success": True,
                "message": (
                    f'Токен "{token_name}" отключен. Он и связанные данные хранятся 7 дней, '
                    "после чего удаляются автоматически. В течение этого срока кабинет можно восстановить или заменить токен."
                ),
                "tokens": serialize_tokens(user),
            }
        )

    data = parse_payload(request)
    api_token_wb = (data.get("api_token_wb") or "").strip()
    has_jem = bool(data.get("has_jem", token.has_jem))
    if len(api_token_wb) < 10:
        return json_error("Токен слишком короткий. Проверьте правильность ввода.")

    try:
        token_info = validate_glado_wb_token(api_token_wb, require_full_access=False)
        (
            token_info,
            articles,
            product_details,
            seller_id,
            auth_error,
            connection_warnings,
        ) = inspect_token_connection(
            api_token_wb,
            token_info,
            fallback_articles=normalized_article_ids(token),
            fallback_seller_id=token.seller_id,
        )
    except ValidationError as exc:
        return json_error(str(exc), status=400)
    except WBAPIError as exc:
        return json_error(f"WB API returned error {exc.status_code or ''}", status=502, errors=exc.payload)

    token_hash = token_fingerprint(api_token_wb)
    duplicate = get_accessible_wb_tokens(user).filter(token_hash=token_hash).exclude(id=token.id)
    if duplicate.exists():
        return json_error("Токен с таким значением уже существует среди ваших активных токенов.")

    with transaction.atomic():
        token.wb_api_token = api_token_wb
        token.token_hash = token_hash
        token.has_jem = has_jem
        token.seller_id = seller_id
        token.articul_numbers = articles
        token.articles_synced_at = timezone.now()
        token.token_permissions = token_info["categories"]
        token.token_read_only = token_info["read_only"]
        token.token_type = token_info["token_type"]
        token.token_expires_at = datetime.fromtimestamp(token_info["expires_at"], tz=timezone.get_current_timezone()) if token_info["expires_at"] else None
        token.last_auth_error = auth_error
        token.save()
        sync_token_catalog(token, articles, product_details=product_details)

    token_access = wb_token_access_profile(token)
    if token_access["data_sync_allowed"] and token.articul_numbers:
        sync_task = schedule_token_initial_sync(token)
    else:
        token.initial_sync_status = "failed" if auth_error else "completed"
        token.initial_sync_completed_at = timezone.now()
        token.initial_sync_error = auth_error
        token.save(update_fields=["initial_sync_status", "initial_sync_completed_at", "initial_sync_error", "updated_at"])
        sync_task = None
    active_count = len(normalized_article_ids(token))
    catalog_count = source_article_count(token)
    if active_count < catalog_count:
        connection_warnings = [*connection_warnings, (
            f"По тарифу доступны первые {active_count} из {catalog_count} полученных товаров. "
            "Перед расчётом проверьте состав рабочего каталога."
        )]
    warning = token_response_warning(token_access, connection_warnings)
    return JsonResponse(
        {
            "success": True,
            "token": serialize_token(token, user=user),
            "tokens": serialize_tokens(user),
            "articles_count": active_count,
            "catalog_count": catalog_count,
            "initial_sync_scheduled": sync_task is not None,
            "warning": warning,
            "message": (
                (
                    (f"Токен обновлён с ограниченными правами. {warning} "
                     if token_access["warning"] else f"Токен обновлён. {warning} ")
                    if warning
                    else f"Токен обновлён. Перечитано товаров: {len(token.articul_numbers or [])}. "
                )
                + (
                    "Повторная первичная синхронизация поставлена в очередь."
                    if sync_task is not None
                    else (
                        ""
                        if warning
                        else "Товары обновлены, но синхронизацию не удалось поставить в очередь."
                    )
                )
            ).strip(),
        }
    )


@api_view(["POST"])
@permission_classes([HasDashboardAccess])
def token_restore_api(request, token_id):
    user = request.user
    if not can_manage_workspace_tokens(user):
        return json_error(
            "Восстанавливать кабинеты WB могут только владелец и администратор организации.",
            status=403,
        )

    token = get_object_or_404(
        get_accessible_wb_tokens(user, include_deleted=True).filter(deleted_at__isnull=False),
        id=token_id,
    )
    active_tokens = get_accessible_wb_tokens(user)
    allowed_tokens = plan_limit(user, "wb_cabinets", default=0)
    if allowed_tokens is not None and active_tokens.count() >= allowed_tokens:
        return json_error(
            f"Лимит кабинетов для текущего тарифа: {allowed_tokens}. Отключите активный кабинет перед восстановлением.",
            status=400,
        )
    if active_tokens.filter(token_hash=token.token_hash).exists():
        return json_error("Кабинет с этим токеном уже подключён среди активных.", status=409)
    if active_tokens.filter(token_name=token.token_name).exists():
        return json_error(
            f'Активный кабинет с названием "{token.token_name}" уже существует. Переименуйте его перед восстановлением.',
            status=409,
        )

    deleted_at = token.deleted_at
    try:
        with transaction.atomic():
            token.restore()
            sync_token_catalog(token, token.articul_numbers)
        _, recovery_task, recovery_gap = schedule_token_restore_sync(token.id, deleted_at)
    except ValidationError as exc:
        return json_error(str(exc), status=410)
    except IntegrityError:
        return json_error("Не удалось восстановить кабинет: измените название или проверьте активные токены.", status=409)

    if recovery_gap.missing_days and recovery_task is not None:
        recovery_message = (
            f" Синхронизация данных за период отключения ({recovery_gap.missing_days} дн.) поставлена в очередь."
        )
    elif recovery_gap.missing_days:
        recovery_message = " Не удалось поставить синхронизацию данных за период отключения в очередь."
    else:
        recovery_message = " Пропущенных полных дней для синхронизации нет."

    return JsonResponse(
        {
            "success": True,
            "message": (
                f'Кабинет "{token.token_name}" восстановлен. Токен и накопленные данные снова доступны; '
                f"срок хранения сброшен.{recovery_message}"
            ),
            "token": serialize_token(token, user=user),
            "tokens": serialize_tokens(user),
        }
    )


@api_view(["POST"])
@permission_classes([HasDashboardAccess])
def token_sync_missing_api(request, token_id):
    token = get_accessible_wb_tokens(request.user).select_related("cabinet").filter(pk=token_id).first()
    if not token:
        return json_error("Кабинет WB не найден или токен отключен.", status=404)
    try:
        ensure_token_role(request.user, token, "statistics_sync")
    except PermissionDenied as exc:
        return json_error(str(exc), status=403)
    if not check_redis_connection():
        return json_error("Сервис очередей временно недоступен. Попробуйте позже.", status=503)

    try:
        token, sync_task, gap = schedule_token_missing_sync(token.id)
    except TokenSyncAlreadyRunning as exc:
        return json_error(str(exc), status=409)
    except TokenSyncNotRequired as exc:
        return json_error(str(exc), status=409)
    except UserWBToken.DoesNotExist:
        return json_error("Кабинет WB не найден или токен отключен.", status=404)

    if sync_task is None:
        token.refresh_from_db()
        return json_error(
            token.initial_sync_error or "Не удалось поставить синхронизацию в очередь.",
            status=503,
        )

    return JsonResponse(
        {
            "success": True,
            "task_id": sync_task.id,
            "token": serialize_token(token, user=request.user),
            "tokens": serialize_tokens(request.user),
            "missing_days": gap.missing_days,
            "date_from": gap.date_from,
            "date_to": gap.date_to,
            "message": (
                f"Синхронизация поставлена в очередь за {gap.missing_days} дн.: "
                f"{gap.date_from:%d.%m.%Y}–{gap.date_to:%d.%m.%Y}."
            ),
        },
        status=202,
    )


@api_view(["GET"])
@permission_classes([HasDashboardAccess])
def articles_api(request):
    user = request.user
    query = (request.GET.get("q") or "").strip().lower()
    token_id = (request.GET.get("token_id") or request.GET.get("cabinet") or "").strip()
    # This is a response-size bound. Product allowances apply per token.
    max_results = 10000
    try:
        limit = min(max(int(request.GET.get("limit", max_results)), 1), max_results)
    except (TypeError, ValueError):
        limit = max_results

    try:
        offset = max(0, int(request.GET.get("offset", "0")))
    except ValueError:
        return json_error("Проверьте смещение")
    articles = build_article_suggestions(user, token_id=token_id, query=query, offset=offset, limit=limit+1)
    if query:
        articles = [
            item
            for item in articles
            if query in item["article"].lower()
            or query in item["supplier_article"].lower()
            or query in item["product_name"].lower()
        ]

    articles.sort(key=lambda item: rank_article_suggestion(item, query))
    if query:
        articles = articles[offset:]
    return JsonResponse({"success": True, "articles": json_safe(articles[:limit]),
                         "next_offset": offset + limit if len(articles) > limit else None})


def report_coverage(rows):
    # Always outside the cached aggregates, so a recently advanced cursor is visible.
    from statistics_app.history_sync import coverage
    ids = rows.order_by().values_list("token_id", flat=True).distinct()
    result = []
    for token in UserWBToken.objects.filter(pk__in=ids).select_related("history_sync"):
        job = coverage(token)
        if job:
            result.append({"cabinet": token.token_name, **job})
        elif token.token_permissions and "Аналитика" not in token.token_permissions:
            result.append({"cabinet": token.token_name, "phase": "no_permission"})
    return result


@api_view(["POST"])
@permission_classes([HasSalesFunnelAccess])
def statistics_api(request):
    user = request.user

    data = parse_payload(request)
    form = StatisticsForm(data, user=user, allow_all=data.get("scope") == "all")
    if not form.is_valid():
        return json_error("Проверьте параметры статистики", errors=form_errors(form))

    choice_type = form.get_choice_type()
    article_number = (form.cleaned_data.get("article") or "").strip()
    token = form.cleaned_data.get("token")
    date_start = form.cleaned_data.get("date_start")
    date_end = form.cleaned_data.get("date_end")
    date_start_2 = form.cleaned_data.get("date_start_2")
    date_end_2 = form.cleaned_data.get("date_end_2")
    limit_error = history_limit_error(user, date_start, date_start_2)
    if limit_error:
        return limit_error

    base_query = Statics.objects.select_related("token").filter(
        token__in=get_accessible_wb_tokens(user),
        date__range=(date_start, date_end),
    )
    report_tokens = [token] if token else list(get_accessible_wb_tokens(user).select_related(*TOKEN_BILLING_RELATIONS))
    base_query = scope_statistics(base_query, report_tokens)
    if not token and get_accessible_wb_tokens(user).order_by().values("pk")[1:2].exists():
        periods = Q(date__range=(date_start, date_end))
        if date_start_2 and date_end_2:
            periods |= Q(date__range=(date_start_2, date_end_2))
        # Rows are keyed by article and date. Never merge the same article across cabinets.
        scope = Statics.objects.filter(periods, token__in=get_accessible_wb_tokens(user))
        if article_number:
            scope = scope.filter(article_number_WB=article_number)
        if scope.order_by().values("article_number_WB").annotate(cabinets=Count("token_id", distinct=True)).filter(cabinets__gt=1).exists():
            return json_error("Артикул есть в нескольких кабинетах. Выберите один кабинет для отчёта.", status=409, code="cabinet_required")
    context = {
        "choice_type": choice_type,
        "total_interval": f"{date_start.strftime('%d.%m.%Y')} - {date_end.strftime('%d.%m.%Y')}",
    }

    page_keys = None
    # Compare against the same catalogue, even when a SKU is absent from an entire interval.
    expected_articles = 1 if choice_type == "article" else sum(
        len(normalized_article_ids(item)) for item in ([token] if token else get_accessible_wb_tokens(user)))
    if choice_type == "article":
        data_range_1 = base_query.filter(article_number_WB=article_number)
        if not data_range_1.exists():
            return json_error(f"Данные для артикула {article_number} за указанный период не найдены", status=404)
        context.update(
            {
                "product_name": data_range_1.first().product_name,
                "article_number": article_number,
                "stats_data": prepare_statistics_data(data_range_1, date_start, date_end),
            }
        )
    else:
        data_range_1 = base_query
        if not data_range_1.exists():
            return json_error("За выбранный период нет данных. Проверьте кабинет и даты загрузки.", status=404)
        try:
            page = int(str(data.get("page", 1)))
            if page < 1:
                raise ValueError
        except ValueError:
            return json_error("Укажите положительный номер страницы.")
        if data_range_1.order_by().values("pk")[500:501].exists():
            from statistics_app.funnel_page import funnel_page
            main, page_keys = funnel_page(data_range_1, date_start, date_end, page, expected_articles=expected_articles)
        else:
            main = prepare_statistics_data(data_range_1, date_start, date_end)
        context.update(
            {
                "token_name": token.token_name if token else "Все кабинеты",
                "articles_count": main["articles_count"] if page_keys is not None else (
                    data_range_1.order_by().values("article_number_WB").distinct().count()
                ),
                "stats_data": main,
            }
        )

    if date_start_2 and date_end_2:
        base_query_2 = Statics.objects.select_related("token").filter(
            token__in=get_accessible_wb_tokens(user),
            date__range=(date_start_2, date_end_2),
        )
        base_query_2 = scope_statistics(base_query_2, report_tokens)
        if choice_type == "article":
            data_range_2 = base_query_2.filter(article_number_WB=article_number)
        else:
            data_range_2 = base_query_2

        context["comparison_empty"] = not data_range_2.exists()
        if not context["comparison_empty"]:
            if choice_type != "article" and (page_keys is not None or data_range_2.order_by().values("pk")[500:501].exists()):
                from statistics_app.funnel_page import funnel_page
                if page_keys is None:
                    page_keys = {}
                    for day, article in data_range_1.values_list("date", "article_number_WB"):
                        page_keys.setdefault((day - date_start).days, []).append(article)
                context["stats_data_2"], _ = funnel_page(
                    data_range_2, date_start_2, date_end_2, page, matching=page_keys,
                    expected_articles=max(expected_articles, context["articles_count"]),
                    aligned_page=main.get("page"))
            else:
                context["stats_data_2"] = prepare_statistics_data(data_range_2, date_start_2, date_end_2)
            context["comparison_interval"] = f"{date_start_2.strftime('%d.%m.%Y')} - {date_end_2.strftime('%d.%m.%Y')}"

    context["token_name"] = token.token_name if token else "Все кабинеты"
    context["token_id"] = token.pk if token else None
    reports = [context[key] for key in ("stats_data", "stats_data_2") if key in context]
    expected_articles = max(expected_articles, *(len(part.get("articles_data", {})) for part in reports),
                            *(part.get("articles_count", 0) for part in reports))
    for part in reports:
        quality = part["data_quality"]
        observed = quality.get("observed", sum(len(items) for items in part["daily_stats"].values()))
        expected = len(part["dates"]) * expected_articles
        quality.update(observed=observed, expected=expected,
                       period_complete=bool(quality.get("period_complete") and observed == expected
                                            and part["totals"]["all"].get("orders_count") is not None))
    context["history_coverage"] = report_coverage(data_range_1)
    return JsonResponse({"success": True, "result": json_safe(context)})


@api_view(["POST"])
@permission_classes([HasDailyAnalyticsAccess])
def rabochka_api(request):
    user = request.user

    data = parse_payload(request)
    form = RabochkaForm(data)
    if not form.is_valid():
        return json_error("Проверьте параметры рабочки", errors=form_errors(form))

    article_numbers = [
        article.strip()
        for article in form.cleaned_data.get("article", "").split(",")
        if article.strip()
    ]
    date_start = form.cleaned_data.get("date_start")
    date_end = form.cleaned_data.get("date_end")
    limit_error = history_limit_error(user, date_start)
    if limit_error:
        return limit_error

    data_range = Statics.objects.select_related("token").filter(
        token__in=get_accessible_wb_tokens(user),
        article_number_WB__in=article_numbers,
        date__range=(date_start, date_end),
    ).order_by("-date")
    selected_token = data.get("token") or data.get("cabinet")
    if selected_token:
        if not str(selected_token).isdigit():
            return json_error("Выберите кабинет", status=400)
        data_range = data_range.filter(token_id=selected_token)
    data_range = scope_statistics(data_range, get_accessible_wb_tokens(user).select_related(*TOKEN_BILLING_RELATIONS))
    if data_range.order_by().values("article_number_WB").annotate(cabinets=Count("token_id", distinct=True)).filter(cabinets__gt=1).exists():
        return json_error("Одинаковый артикул есть в нескольких кабинетах. Выберите кабинет Рабочки.", status=409, code="cabinet_required")

    if not data_range.exists():
        return json_error(f'Данные для артикулов {", ".join(article_numbers)} за указанный период не найдены', status=404)

    product_names = []
    img_urls = []
    for article in article_numbers:
        article_data = data_range.filter(article_number_WB=article).first()
        product_names.append(article_data.product_name if article_data else "")
        img_urls.append(article_data.img_url if article_data else "")

    result = {
        "article_numbers": article_numbers,
        "product_names": product_names,
        "img_urls": img_urls,
        "history_coverage": report_coverage(data_range),
        "article_tokens": dict(data_range.values_list("article_number_WB", "token_id").distinct()),
        "total_interval": f"{date_start.strftime('%d.%m.%Y')} - {date_end.strftime('%d.%m.%Y')}",
        "stats_data": prepare_statistics_data(data_range, date_start, date_end),
    }
    return JsonResponse({"success": True, "result": json_safe(result)})


@api_view(["POST", "DELETE"])
@permission_classes([HasDailyAnalyticsAccess, HasTaskManagementAccess])
def rabochka_comment_api(request):
    user = request.user
    data = parse_payload(request)
    article = data.get("article_number")
    comment_date = data.get("comment_date")
    comment_text = data.get("comment_text", "")
    if not article or not comment_date:
        return json_error("Не указан артикул или дата комментария")

    try:
        parsed_comment_date = date.fromisoformat(str(comment_date))
    except ValueError:
        return json_error("Некорректная дата комментария")
    limit_error = history_limit_error(user, parsed_comment_date)
    if limit_error:
        return limit_error

    comment_rows = Statics.objects.select_related("token").filter(
        token__in=get_accessible_wb_tokens(user),
        article_number_WB=article,
        date=comment_date,
    )
    selected_token = data.get("token") or data.get("cabinet")
    if selected_token:
        if not str(selected_token).isdigit():
            return json_error("Выберите кабинет", status=400)
        comment_rows = comment_rows.filter(token_id=selected_token)
    if comment_rows.count() > 1:
        return json_error("Укажите кабинет для комментария к этому артикулу", status=409, code="cabinet_required")
    stat_entry = get_object_or_404(comment_rows)
    stat_entry.comments = None if request.method == "DELETE" else comment_text
    stat_entry.save()
    invalidate_user_stats_cache(stat_entry.user_id)

    return JsonResponse(
        {
            "success": True,
            "message": "Комментарий удален" if request.method == "DELETE" else "Комментарий сохранен",
            "comment": stat_entry.comments or "",
        }
    )


@api_view(["POST"])
@permission_classes([HasLeftoversAccess])
def leftovers_report_api(request):
    data = parse_payload(request)
    form = StocksOrdersForm(data, user=request.user)
    if not form.is_valid():
        if form.has_error("__all__", "warehouse_report_unavailable"):
            return json_error(str(form.non_field_errors()[0]), status=409, code="warehouse_report_unavailable")
        return json_error("Проверьте параметры отчета", errors=form_errors(form))

    report_type = form.cleaned_data.get("report_type")
    cab_token = form.cleaned_data.get("cab_num")
    cab_num = cab_token.id if cab_token else None
    if not cab_num:
        return json_error("Не выбран кабинет (токен)")

    min_residual = None
    period_multiplier = 1
    if report_type == "needs":
        min_residual = form.cleaned_data.get("min_residual", 50)
        period_multiplier = int(form.cleaned_data.get("period_multiplier", 1))
        if min_residual is not None:
            UserResidual.objects.update_or_create(
                user=request.user,
                defaults={"min_residual": min_residual},
            )

    from leftovers.tasks import (
        get_cluster_stocks_data_async,
        get_needs_data_async,
        get_orders_data_async,
        get_stocks_data_async,
        get_turnover_data_async,
    )

    if report_type == "stocks":
        task = get_stocks_data_async.delay(cab_num)
    elif report_type == "cluster_stocks":
        task = get_cluster_stocks_data_async.delay(cab_num)
    elif report_type == "orders":
        task = get_orders_data_async.delay(cab_num)
    elif report_type == "needs":
        task = get_needs_data_async.delay(cab_num, min_residual, period_multiplier)
    elif report_type == "turnover":
        task = get_turnover_data_async.delay(cab_num)
    else:
        return json_error("Неизвестный тип отчета")

    today = datetime.now().date()
    date_from = today - timedelta(days=14)
    date_to = today - timedelta(days=1)
    task_info = {
        "task_id": task.id,
        "report_type": report_type,
        "cab_num": cab_num,
        "date_from": date_from.strftime("%Y-%m-%d"),
        "date_to": date_to.strftime("%Y-%m-%d"),
    }
    if report_type == "needs":
        task_info["min_residual"] = min_residual
        task_info["period_multiplier"] = period_multiplier

    request.session["current_task"] = task_info
    request.session.modified = True
    cache.set(frontend_task_cache_key(request.user.id, task.id), task_info, timeout=3 * 60 * 60)

    return JsonResponse(
        {
            "success": True,
            "status": "processing",
            "task_id": task.id,
            "report_type": report_type,
            "date_from": task_info["date_from"],
            "date_to": task_info["date_to"],
            "message": "Запущен процесс получения данных...",
        }
    )


@api_view(["GET"])
@permission_classes([HasLeftoversAccess])
def leftovers_task_api(request, task_id):
    task_info = cache.get(frontend_task_cache_key(request.user.id, task_id)) or request.session.get("current_task", {})
    if not task_info.get("cab_num") or task_info.get("task_id") != task_id:
        return json_error("Задание недоступно или уже завершено.", status=404)
    try:
        get_user_wb_token(request.user, task_info["cab_num"])
    except ValidationError:
        return json_error("Нет доступа к кабинету.", status=403)
    task_result = AsyncResult(task_id)
    if not task_result.ready():
        waiting = task_result.state == "RETRY"
        return JsonResponse({
            "success": True, "status": "processing",
            "retry_after": 15 if waiting else 3,
            "message": ("Ожидаем отчёт WB. Если данные ещё готовятся, повторная проверка возможна через 15 минут."
                        if waiting else "Формируем отчёт..."),
        })

    if not task_result.successful():
        from leftovers.warehouse import ReportError
        clear_leftovers_task_cache(request.user.id, task_id)
        if request.session.get("current_task", {}).get("task_id") == task_id:
            request.session.pop("current_task", None)
        if isinstance(task_result.result, ReportError):
            return json_error(str(task_result.result), status=409, code="warehouse_report_unavailable")
        return json_error("Не удалось получить данные WB. Попробуйте позже.", status=503)

    report_type = task_info.get("report_type")
    cab_num = task_info.get("cab_num")
    date_from = task_info.get("date_from")
    date_to = task_info.get("date_to")
    min_residual = task_info.get("min_residual", 50)
    period_multiplier = task_info.get("period_multiplier", 1)

    report_data = prepare_report_data(
        task_result.result,
        report_type,
        cab_num,
        date_from,
        min_residual,
        period_multiplier,
    )
    if not report_data:
        return json_error("Не удалось подготовить данные отчета", status=500)

    if report_type != "orders":
        rows = task_result.result if isinstance(task_result.result, list) else task_result.result.get("stocks_data", [])
        if rows and rows[0].get("received_at"):
            report_data["stock_received_at"] = rows[0]["received_at"]
    if request.session.get("current_task", {}).get("task_id") == task_id:
        request.session.pop("current_task", None)
    clear_leftovers_task_cache(request.user.id, task_id)
    return JsonResponse(
        {
            "success": True,
            "status": "completed",
            "report_type": report_type,
            "cab_num": cab_num,
            "date_from": date_from,
            "date_to": date_to,
            "report_data": json_safe(report_data),
            "message": "Отчет успешно сформирован",
        }
    )


@api_view(["POST"])
@permission_classes([HasLeftoversAccess])
def leftovers_clear_session_api(request):
    request.session.pop("current_task", None)
    request.session.modified = True
    clear_leftovers_task_cache(request.user.id)
    return JsonResponse({"success": True, "status": "cleared"})


def get_product_card_token_from_payload(user, data):
    token_id = data.get("token_id") or data.get("cabinet")
    if not token_id:
        raise ProductCardAPIError("Выберите кабинет (WB токен)")
    try:
        return get_user_wb_token(user, token_id)
    except ValidationError as exc:
        message = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
        raise ProductCardAPIError(message) from exc


def product_card_json_error(exc):
    return json_error(str(exc), status=getattr(exc, "status_code", 400), errors=getattr(exc, "detail", None))


@api_view(["POST"])
@permission_classes([HasProductCardsAccess])
def product_card_search_api(request):
    data = parse_payload(request)
    article_number = str(data.get("article") or data.get("nmID") or "").strip()
    if not article_number:
        return json_error("Введите артикул товара")
    try:
        token = get_product_card_token_from_payload(request.user, data)
        product_card = fetch_product_card(request.user, token, article_number, fresh=data.get("fresh") is True)
        record_product_card_snapshot(request.user, token, product_card)
        product_card_history = get_product_card_history(request.user, token, product_card.get("nmID"))
    except ProductCardAPIError as exc:
        return product_card_json_error(exc)

    return JsonResponse(
        {
            "success": True,
            "product_card": json_safe(product_card),
            "product_card_history": json_safe(product_card_history),
            "cabinet": str(token.id),
            "token": {"id": token.id, "name": token.token_name},
        }
    )


@api_view(["POST"])
@permission_classes([HasProductCardsAccess])
def product_card_history_api(request):
    data = parse_payload(request)
    article_number = str(data.get("article") or data.get("nmID") or "").strip()
    if not article_number:
        return json_error("Введите артикул товара")
    try:
        token = get_product_card_token_from_payload(request.user, data)
        product_card_history = get_product_card_history(request.user, token, article_number)
    except ProductCardAPIError as exc:
        return product_card_json_error(exc)

    return JsonResponse(
        {
            "success": True,
            "product_card_history": json_safe(product_card_history),
        }
    )


@api_view(["POST"])
@permission_classes([HasProductCardsAccess])
def product_card_update_api(request):
    data = parse_payload(request)
    try:
        token = get_product_card_token_from_payload(request.user, data)
        ensure_token_role(request.user, token, "product_cards")
        result = update_wb_product_card(token, data)
    except ProductCardAPIError as exc:
        return product_card_json_error(exc)

    return JsonResponse(
        {
            "success": True,
            "message": "Запрос принят WB; применение изменений нужно проверить повторным чтением карточки",
            "data": json_safe(result),
        }
    )


@api_view(["POST"])
@permission_classes([HasProductCardsAccess])
def product_card_upload_api(request):
    file = request.FILES.get("file")
    nm_id = request.POST.get("nmID")
    photo_number = request.POST.get("photoNumber")
    if not all([file, nm_id, photo_number]):
        return json_error("Не хватает данных для загрузки файла")

    try:
        token = get_product_card_token_from_payload(request.user, request.POST)
        ensure_token_role(request.user, token, "product_cards")
        result = upload_product_media(token, file, nm_id, photo_number)
    except ProductCardAPIError as exc:
        return product_card_json_error(exc)

    return JsonResponse({"success": True, "message": "Файл успешно загружен", "data": json_safe(result)})


@api_view(["POST"])
@permission_classes([HasProductCardsAccess])
def product_card_reorder_api(request):
    nm_id = request.POST.get("nmID")
    new_order_json = request.POST.get("newOrder")
    if not all([nm_id, new_order_json]):
        return json_error("Недостаточно данных: nmID, cabinet, newOrder")

    try:
        token = get_product_card_token_from_payload(request.user, request.POST)
        ensure_token_role(request.user, token, "product_cards")
        new_order = json.loads(new_order_json)
        result = reorder_product_images(request.user, token, nm_id, new_order)
    except json.JSONDecodeError as exc:
        return json_error(f"Некорректный порядок изображений: {exc}")
    except ProductCardAPIError as exc:
        return product_card_json_error(exc)

    return JsonResponse(
        {
            "success": True,
            "message": f"Порядок {len(new_order)} изображений успешно обновлен",
            "data": json_safe(result),
        }
    )


def order_terms(owner, plan_type, quote):
    # Invalidates an open checkout if the price, allowance, account or action changed.
    from django.utils.crypto import salted_hmac
    import json
    value = [owner.pk, CATALOG_VERSION, public_plan_catalog()[plan_type],
             quote["action"], quote["previous_plan"], str(quote["amount"])]
    if quote["action"] != "purchase":
        boundary = "effective_at" if quote["action"] == "downgrade" else "period_end"
        value.append(quote[boundary].isoformat())
    return salted_hmac("glado.checkout.v1", json.dumps(value, sort_keys=True), algorithm="sha256").hexdigest()


def public_quotes(owner):
    quotes = {}
    for key in ("beginner", "advanced"):
        quote = payment_quote(owner, key)
        quotes[key] = {"amount": str(quote["amount"]), "action": quote["action"],
                       "terms": order_terms(owner, key, quote)}
    return quotes


@api_view(["GET"])
@permission_classes([HasBillingAccess])
def payments_profile_api(request):
    from accounts.usage import usage_summary
    billing_user = workspace_billing_user(request.user)
    payments = billing_user.payments.all()[:10]
    changes = SubscriptionChange.objects.filter(user=billing_user).select_related("payment")[:20]
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "subscription": serialize_subscription(billing_user),
                "catalog_version": CATALOG_VERSION,
                "checkout_enabled": checkout_ready(),
                "quotes": public_quotes(billing_user) if checkout_ready() else {},
                "legal": public_manifest(),
                "usage": usage_summary(billing_user),
                "effective_limits": get_entitlement_context(billing_user, own_subscription=True).limits,
                "payments": [serialize_payment(payment) for payment in payments],
                "changes": [
                    {
                        "id": change.id,
                        "type": change.change_type,
                        "type_label": change.get_change_type_display(),
                        "from_plan": change.from_plan,
                        "to_plan": change.to_plan,
                        "effective_at": change.effective_at,
                        "created_at": change.created_at,
                        "details": change.details,
                    }
                    for change in changes
                ],
                "plans": public_plan_catalog(),
            }
        )
    )


@api_view(["POST"])
@permission_classes([HasBillingAccess])
def create_payment_api(request):
    if not checkout_ready():
        return JsonResponse({"success": False, "code": "payment_configuration_required",
            "error": "Оплата временно недоступна. Настройка платёжного подключения ещё не завершена."}, status=503)
    billing_user = workspace_billing_user(request.user)
    data = parse_payload(request)
    try:
        validate_acceptance(data)
    except ValidationError as exc:
        return json_error(exc.messages[0], status=409)
    plan_type = data.get("plan_type")
    if plan_type not in PaymentModel.SUBSCRIPTION_PLANS:
        return json_error("Неверный тип подписки")

    plan = PaymentModel.SUBSCRIPTION_PLANS[plan_type]
    try:
        quote = payment_quote(billing_user, plan_type)
    except ValueError as exc:
        return json_error(str(exc))
    if data.get("terms") != order_terms(billing_user, plan_type, quote):
        return json_error("Условия заказа изменились. Обновите тарифы и подтвердите сумму заново.", status=409)
    if quote["action"] == "downgrade":
        return json_error("Понижение тарифа планируется отдельно и не требует оплаты")
    payment = PaymentModel.objects.create(
        user=billing_user,
        amount=quote["amount"],
        subscription_plan=plan_type,
        action=quote["action"],
        previous_plan=quote["previous_plan"],
        period_start=quote["effective_at"],
        period_end=quote["period_end"],
        contract_snapshot=acceptance_snapshot(request, plan={"key": plan_type, **plan,
            "quoted_amount": str(quote["amount"]), "action": quote["action"],
            "period_start": quote["effective_at"].isoformat(), "period_end": quote["period_end"].isoformat()}),
        status="NEW",
    )

    tbank = TBankPayment()
    order_id = f"order_{payment.id}_{uuid.uuid4().hex[:8]}"
    payment_data = tbank.init_payment(
        amount=quote["amount"],
        order_id=order_id,
        description=f"{payment.get_action_display()}: тариф {plan['name']}",
        customer_key=str(billing_user.id),
        success_url=request.build_absolute_uri(reverse("payments:payment_return", kwargs={"payment_id": payment.id})),
        fail_url=request.build_absolute_uri(reverse("payments:payment_return", kwargs={"payment_id": payment.id})),
        notification_url=request.build_absolute_uri(reverse("payments:tbank_webhook")),
        user_email=billing_user.email,
    )

    if not payment_data or not payment_data.get("Success"):
        payment.status = "AUTH_FAIL"
        payment.save()
        message = payment_data.get("Message", "Ошибка при создании платежа") if payment_data else "Не удалось подключиться к платежному шлюзу"
        return json_error(f"{message}. Попробуйте позже.", status=502)

    payment.tbank_payment_id = payment_data["PaymentId"]
    payment.tbank_order_id = order_id
    payment.payment_url = payment_data.get("PaymentURL", "")
    payment.status = payment_data.get("Status", "NEW")
    payment.save()

    return JsonResponse({"success": True, "payment": serialize_payment(payment), "payment_url": payment.payment_url})


@api_view(["POST"])
@permission_classes([HasBillingAccess])
def change_plan_api(request):
    billing_user = workspace_billing_user(request.user)
    data = parse_payload(request)
    plan_type = data.get("plan_type")
    try:
        quote = payment_quote(billing_user, plan_type)
        if quote["action"] != "downgrade":
            return json_error("Этот переход выполняется через оплату")
        subscription = schedule_downgrade(billing_user, plan_type)
    except ValueError as exc:
        return json_error(str(exc))
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "message": f"Тариф изменится на {subscription.get_next_plan_display()} после окончания периода.",
                "subscription": serialize_subscription(billing_user),
            }
        )
    )


@api_view(["GET"])
@permission_classes([IsStaffUser])
def traffic_stats_frontend_api(request):
    period = request.GET.get("period", "30")
    days = normalize_period_days(period)

    sources = list(get_traffic_stats(days=days))
    data = {
        "success": True,
        "period_days": days,
        "sources": sources,
        "daily_data": get_daily_traffic_stats(days),
        "summary": {
            "total_visitors": sum(source["visitors"] for source in sources),
            "total_visits": sum(source["total_visits"] for source in sources),
            "total_conversions": sum(source["conversions"] for source in sources),
        },
    }
    return JsonResponse(json_safe(data))


@api_view(["POST"])
@permission_classes([AllowAny])
def traffic_presence_frontend_api(request):
    tracking_context = getattr(request, "traffic_tracking_context", None)
    if not tracking_context:
        return json_error("Не удалось подтвердить браузерную сессию", status=400)

    # Presence lives in Redis and must not write the acquisition row every 20
    # seconds. Normal API traffic still persists first-touch analytics.
    raw_request = getattr(request, "_request", request)
    raw_request.skip_traffic_source_persistence = True
    touch_online_visitor(tracking_context["visitor_id"])
    response = JsonResponse(
        {
            "success": True,
            "active_window_seconds": ONLINE_WINDOW_SECONDS,
            "timestamp": timezone.now().isoformat(),
        }
    )
    response["Cache-Control"] = "no-store"
    return response


@api_view(["GET"])
@permission_classes([IsStaffUser])
def traffic_online_frontend_api(request):
    response = JsonResponse(
        {
            "success": True,
            "online_count": get_online_visitor_count(),
            "active_window_seconds": ONLINE_WINDOW_SECONDS,
            "timestamp": timezone.now().isoformat(),
        }
    )
    response["Cache-Control"] = "no-store"
    return response


@api_view(["GET"])
@permission_classes([IsStaffUser])
def realtime_traffic_frontend_api(request):
    recent_conversions = list(
        human_traffic_sources().filter(
            converted=True,
            converted_at__gte=timezone.now() - timedelta(hours=24),
        )
        .select_related("user")
        .order_by("-converted_at")
        .values("user__username", "utm_source", "utm_medium", "converted_at")[:10]
    )

    data = {
        "success": True,
        "today_stats": get_today_traffic_stats(),
        "online_count": get_online_visitor_count(),
        "active_window_seconds": ONLINE_WINDOW_SECONDS,
        "active_sources": list(get_active_sources_today()),
        "recent_conversions": recent_conversions,
        "timestamp": timezone.now().isoformat(),
    }
    response = JsonResponse(json_safe(data))
    response["Cache-Control"] = "no-store"
    return response


@api_view(["DELETE", "POST"])
@permission_classes([HasBillingAccess])
def delete_payment_api(request, payment_id):
    payment = get_object_or_404(
        PaymentModel,
        id=payment_id,
        user=workspace_billing_user(request.user),
    )
    if not payment.can_be_deleted():
        return json_error("Невозможно удалить этот платеж. Возможно, он уже оплачен.")

    if payment.tbank_payment_id:
        try:
            TBankPayment().cancel_payment(payment.tbank_payment_id)
        except Exception as exc:
            logger.info("T-Bank cancel failed for payment %s: %s", payment.id, exc)

    payment.delete()
    return JsonResponse({"success": True, "message": "Платеж удален"})
