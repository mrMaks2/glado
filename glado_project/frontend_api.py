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
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.forms import UserLoginForm, UserRegistrationForm
from accounts.models import Subscription, UserProfile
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
from api_tokens.forms import UserWbAPITokenForm
from api_tokens.models import UserWBToken
from api_tokens.services import schedule_token_initial_sync
from leftovers.forms import StocksOrdersForm
from leftovers.models import UserResidual
from leftovers.views import prepare_report_data
from payments.models import Payment as PaymentModel
from payments.views import TBankPayment
from common.wb_api import (
    WBAPIError,
    get_user_wb_token,
    resolve_wb_seller_id_from_token_value,
    validate_glado_wb_token,
    wb_request,
)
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
from statistics_app.models import Statics, User
from statistics_app.views import (
    invalidate_user_stats_cache,
    prepare_statistics_data,
)
from trafic_statistic.views import (
    get_active_sources_today,
    get_daily_traffic_stats,
    get_today_traffic_stats,
)

logger = logging.getLogger("frontend_api")
AuthUser = get_user_model()

WB_PRODUCT_CARDS_LIST_URL = "https://content-api.wildberries.ru/content/v2/get/cards/list"


REPORT_TYPE_CHOICES = [
    {"value": "stocks", "label": "Остатки по складам"},
    {"value": "cluster_stocks", "label": "Остатки по кластерам"},
    {"value": "orders", "label": "Заказы"},
    {"value": "needs", "label": "Потребности"},
    {"value": "turnover", "label": "Оборачиваемость"},
]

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


def json_error(message, status=400, errors=None):
    payload = {"success": False, "error": message}
    if errors:
        payload["errors"] = errors
    return JsonResponse(payload, status=status)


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
    if not user or not user.is_authenticated:
        return False
    if user.is_staff or user.is_superuser:
        return True

    try:
        subscription = getattr(user, "subscription", None)
        if subscription and subscription.is_active and subscription.end_date > timezone.now():
            return True
    except Subscription.DoesNotExist:
        pass

    try:
        profile = user.profile
        if profile.subscription_end and profile.subscription_end > timezone.now():
            return profile.subscription_plan not in ["free", "expired", None, ""]
        return profile.subscription_plan not in ["free", "expired", None, ""]
    except Exception:
        return False


class HasPremiumAccess(BasePermission):
    message = "Для доступа нужна активная подписка"

    def has_permission(self, request, view):
        return is_premium_user(request.user)


class IsStaffUser(BasePermission):
    message = "Доступ разрешен только администраторам"

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def build_jwt_payload(user):
    refresh = RefreshToken.for_user(user)
    return {
        "token_type": "Bearer",
        "access": str(refresh.access_token),
        "refresh": str(refresh),
    }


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
    }


def serialize_user(user):
    if not user.is_authenticated:
        return {"is_authenticated": False}

    try:
        profile = user.profile
    except Exception:
        profile = None

    return json_safe(
        {
            "is_authenticated": True,
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "is_staff": user.is_staff,
            "is_superuser": user.is_superuser,
            "can_access_premium": is_premium_user(user),
            "profile": {
                "subscription_plan": profile.subscription_plan if profile else "free",
                "subscription_end": profile.subscription_end if profile else None,
                "user_agreement": profile.user_agreement if profile else False,
                "is_active": profile.is_active if profile else user.is_active,
                "email_verified": bool(profile.email_verified_at) if profile else bool(user.is_active),
                "email_verified_at": profile.email_verified_at if profile else None,
                "email_verification_pending": profile.email_verification_pending if profile else False,
            },
            "subscription": serialize_subscription(user),
        }
    )


def serialize_token(token):
    return json_safe(
        {
            "id": token.id,
            "token_name": token.token_name,
            "articul_numbers": token.articul_numbers or [],
            "is_active": token.is_active,
            "has_jem": token.has_jem,
            "seller_id": token.seller_id,
            "articles_count": len(token.articul_numbers or []),
            "created_at": token.created_at,
            "updated_at": token.updated_at,
            "deleted_at": token.deleted_at,
            "restore_until": token.deleted_at + timedelta(days=7) if token.deleted_at else None,
            "articles_synced_at": token.articles_synced_at,
            "initial_sync_status": token.initial_sync_status,
            "initial_sync_task_id": token.initial_sync_task_id,
            "initial_sync_error": token.initial_sync_error,
            "initial_sync_started_at": token.initial_sync_started_at,
            "initial_sync_completed_at": token.initial_sync_completed_at,
        }
    )


def serialize_tokens(user):
    if not user.is_authenticated:
        return {"active": [], "deleted": [], "active_count": 0, "max_tokens": 5}

    active = UserWBToken.objects.get_active_tokens(user=user).order_by("-created_at")
    deleted = UserWBToken.objects.get_deleted_tokens(user=user).order_by("-deleted_at")
    return {
        "active": [serialize_token(token) for token in active],
        "deleted": [serialize_token(token) for token in deleted],
        "active_count": active.count(),
        "max_tokens": 5,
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
            "created_at": payment.created_at,
            "updated_at": payment.updated_at,
        }
    )


def get_base_options(user):
    tokens = []
    if user.is_authenticated:
        tokens = [
            {
                "id": token.id,
                "name": token.token_name,
                "seller_id": token.seller_id,
                "articul_numbers": token.articul_numbers or [],
            }
            for token in UserWBToken.objects.get_active_tokens(user=user).order_by("token_name")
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


def get_all_wb_articles(api_token_wb):
    results = []
    seen_articles = set()
    seen_cursors = set()
    page_limit = 100
    params = {
        "settings": {
            "cursor": {"limit": page_limit},
            "filter": {"withPhoto": -1},
        }
    }

    for _page in range(1000):
        response_json = wb_request(
            "POST",
            WB_PRODUCT_CARDS_LIST_URL,
            api_token_wb,
            json=params,
            timeout=30,
            use_cache=False,
        )
        if not isinstance(response_json, dict):
            raise ValidationError("WB API вернул некорректный список карточек.")

        cards = response_json.get("cards") or []
        cursor = response_json.get("cursor", {})
        for card in cards:
            raw_article = card.get("nmID") if isinstance(card, dict) else None
            try:
                article = int(raw_article)
            except (TypeError, ValueError):
                continue
            if article <= 0 or article in seen_articles:
                continue
            seen_articles.add(article)
            results.append(article)

        if len(cards) < page_limit:
            break

        next_updated_at = cursor.get("updatedAt")
        next_nm_id = cursor.get("nmID")
        cursor_key = (str(next_updated_at or ""), str(next_nm_id or ""))
        if not all(cursor_key) or cursor_key in seen_cursors:
            raise ValidationError("WB API вернул повторяющийся cursor списка карточек.")
        seen_cursors.add(cursor_key)

        params = {
            "settings": {
                "cursor": {
                    "limit": page_limit,
                    "updatedAt": next_updated_at,
                    "nmID": next_nm_id,
                },
                "filter": {"withPhoto": -1},
            }
        }
    else:
        raise ValidationError("Превышен безопасный лимит страниц при загрузке карточек WB.")

    return results


def build_article_suggestions(user):
    article_map = {}

    stats_rows = Statics.objects.filter(user=user, token__deleted_at__isnull=True).order_by("-date").values(
        "article_number_WB",
        "article_number_seller",
        "product_name",
        "img_url",
        "token_name",
        "token_id",
    )
    for row in stats_rows:
        article = str(row.get("article_number_WB") or "").strip()
        if not article:
            continue

        item = article_map.setdefault(
            article,
            {
                "article": article,
                "product_name": "",
                "supplier_article": "",
                "img_url": "",
                "token_names": [],
                "token_ids": [],
            },
        )
        item["product_name"] = item["product_name"] or row.get("product_name") or ""
        item["supplier_article"] = item["supplier_article"] or row.get("article_number_seller") or ""
        item["img_url"] = item["img_url"] or row.get("img_url") or ""
        token_name = row.get("token_name")
        if token_name and token_name not in item["token_names"]:
            item["token_names"].append(token_name)
        token_id = row.get("token_id")
        if token_id and str(token_id) not in item["token_ids"]:
            item["token_ids"].append(str(token_id))

    tokens = UserWBToken.objects.get_active_tokens(user=user).only("id", "token_name", "articul_numbers")
    for token in tokens:
        for raw_article in token.articul_numbers or []:
            article = str(raw_article or "").strip()
            if not article:
                continue

            item = article_map.setdefault(
                article,
                {
                    "article": article,
                    "product_name": "",
                    "supplier_article": "",
                    "img_url": "",
                    "token_names": [],
                    "token_ids": [],
                },
            )

            if token.token_name and token.token_name not in item["token_names"]:
                item["token_names"].append(token.token_name)
            token_id = str(token.id)
            if token_id not in item["token_ids"]:
                item["token_ids"].append(token_id)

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
    session = getattr(request, "session", {})
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "theme": session.get("theme", "light"),
                "user": serialize_user(request.user),
                "tokens": serialize_tokens(request.user),
                "options": get_base_options(request.user),
                "plans": PaymentModel.SUBSCRIPTION_PLANS,
            }
        )
    )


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

    login(request, user)
    try:
        mark_visitor_converted(request, user)
    except Exception as exc:
        logger.info("Traffic conversion mark failed on login: %s", exc)

    return JsonResponse(
        {
            "success": True,
            "auth": build_jwt_payload(user),
            "user": serialize_user(user),
            "tokens": serialize_tokens(user),
        }
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def register_api(request):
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
            send_email_verification(new_user)
    except Exception:
        logger.exception("Registration email delivery failed")
        return json_error(
            "Не удалось отправить письмо подтверждения. Повторите попытку позже или свяжитесь с поддержкой.",
            status=503,
        )

    try:
        mark_visitor_converted(request, new_user)
    except Exception as exc:
        logger.info("Traffic conversion mark failed on registration: %s", exc)

    return JsonResponse(
        {
            "success": True,
            "requires_email_verification": True,
            "email": new_user.email,
            "message": "Регистрация завершена. Мы отправили ссылку подтверждения на указанный email.",
            "trial_days": 14,
            "subscription_plan": "Базовый",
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
    except Exception:
        profile = None
    if user.is_active and profile and profile.email_verified_at:
        return JsonResponse({"success": True, "already_verified": True, "message": "Email уже подтверждён."})
    if not profile or not profile.email_verification_pending or not email_verification_token_generator.check_token(user, token):
        return json_error("Ссылка подтверждения недействительна или устарела.", status=400)

    with transaction.atomic():
        user = AuthUser.objects.select_for_update().get(pk=user.pk)
        profile = UserProfile.objects.select_for_update().filter(user=user).first()
        if not profile or not profile.email_verification_pending or not email_verification_token_generator.check_token(user, token):
            return json_error("Ссылка подтверждения недействительна или устарела.", status=400)
        user.is_active = True
        user.save(update_fields=["is_active"])
        profile.email_verified_at = timezone.now()
        profile.email_verification_pending = False
        profile.is_active = True
        profile.save(update_fields=["email_verified_at", "email_verification_pending", "is_active"])

    return JsonResponse({"success": True, "message": "Email подтверждён. Теперь можно войти в аккаунт."})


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
        users = AuthUser.objects.filter(
            email__iexact=email,
            is_active=False,
            profile__email_verification_pending=True,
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
    return JsonResponse({"success": True, "message": "Пароль изменён. Войдите с новым паролем."})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def logout_api(request):
    data = parse_payload(request)
    refresh_token = data.get("refresh")
    if refresh_token:
        try:
            RefreshToken(refresh_token).blacklist()
        except TokenError:
            pass
    logout(request)
    return JsonResponse({"success": True})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def theme_api(request):
    data = parse_payload(request)
    theme = data.get("theme", "light")
    request.session["theme"] = theme
    return JsonResponse({"success": True, "theme": theme})


@api_view(["GET", "POST"])
@permission_classes([HasPremiumAccess])
def tokens_api(request):
    user = User.objects.get(id=request.user.id)
    if request.method == "GET":
        return JsonResponse({"success": True, "tokens": serialize_tokens(user)})

    active_tokens_count = UserWBToken.objects.get_active_tokens(user=user).count()
    if active_tokens_count >= 5:
        return json_error("Максимальное количество токенов для одного пользователя - 5.", status=400)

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
        validate_glado_wb_token(api_token_wb)
    except ValidationError as exc:
        return json_error(str(exc), status=400)

    token_hash = hashlib.sha256(api_token_wb.encode()).hexdigest()

    existing_active = UserWBToken.objects.filter(user=user, deleted_at__isnull=True)
    if existing_active.filter(token_hash=token_hash).exists():
        return json_error("Токен с таким значением уже существует среди ваших активных токенов.")
    if existing_active.filter(token_name=token_name).exists():
        return json_error(f'Токен с названием "{token_name}" уже существует. Выберите другое название.')

    deleted_token = UserWBToken.objects.filter(
        user=user,
        token_hash=token_hash,
        deleted_at__isnull=False,
    ).first()
    if deleted_token and deleted_token.is_expired():
        deleted_token.delete(soft_delete=False)
        deleted_token = None

    try:
        articles = get_all_wb_articles(api_token_wb)
        seller_id = resolve_wb_seller_id_from_token_value(api_token_wb)
        with transaction.atomic():
            if deleted_token:
                deleted_token.token_name = token_name
                deleted_token.wb_api_token = api_token_wb
                deleted_token.articul_numbers = articles
                deleted_token.has_jem = has_jem
                deleted_token.seller_id = seller_id
                deleted_token.articles_synced_at = timezone.now()
                deleted_token.is_active = True
                deleted_token.deleted_at = None
                deleted_token.save()
                token = deleted_token
            else:
                token = UserWBToken.objects.create(
                    user=user,
                    wb_api_token=api_token_wb,
                    token_name=token_name,
                    articul_numbers=articles,
                    has_jem=has_jem,
                    seller_id=seller_id,
                    articles_synced_at=timezone.now(),
                )

        sync_task = schedule_token_initial_sync(token)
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

    return JsonResponse(
        {
            "success": True,
            "token": serialize_token(token),
            "tokens": serialize_tokens(user),
            "articles_count": len(token.articul_numbers or []),
            "initial_sync_scheduled": sync_task is not None,
            "message": (
                f"Токен добавлен. Загружено товаров: {len(token.articul_numbers or [])}. "
                + (
                    "Первичная синхронизация поставлена в очередь."
                    if sync_task is not None
                    else "Товары загружены, но первичную синхронизацию не удалось поставить в очередь."
                )
            ),
        },
        status=201,
    )


@api_view(["PUT", "DELETE", "POST"])
@permission_classes([HasPremiumAccess])
def token_detail_api(request, token_id):
    user = User.objects.get(id=request.user.id)
    token = get_object_or_404(UserWBToken, id=token_id, user=user)

    if request.method == "DELETE":
        token_name = token.token_name
        token.delete(soft_delete=True)
        return JsonResponse(
            {
                "success": True,
                "message": f'Токен "{token_name}" удален. Его можно восстановить в течение недели.',
                "tokens": serialize_tokens(user),
            }
        )

    data = parse_payload(request)
    api_token_wb = (data.get("api_token_wb") or "").strip()
    has_jem = bool(data.get("has_jem", token.has_jem))
    if len(api_token_wb) < 10:
        return json_error("Токен слишком короткий. Проверьте правильность ввода.")

    try:
        validate_glado_wb_token(api_token_wb)
        articles = get_all_wb_articles(api_token_wb)
        seller_id = resolve_wb_seller_id_from_token_value(api_token_wb)
    except ValidationError as exc:
        return json_error(str(exc), status=400)
    except WBAPIError as exc:
        return json_error(f"WB API returned error {exc.status_code or ''}", status=502, errors=exc.payload)

    token_hash = hashlib.sha256(api_token_wb.encode()).hexdigest()
    duplicate = UserWBToken.objects.filter(
        user=user,
        deleted_at__isnull=True,
        token_hash=token_hash,
    ).exclude(id=token.id)
    if duplicate.exists():
        return json_error("Токен с таким значением уже существует среди ваших активных токенов.")

    with transaction.atomic():
        token.wb_api_token = api_token_wb
        token.token_hash = token_hash
        token.has_jem = has_jem
        token.seller_id = seller_id
        token.articul_numbers = articles
        token.articles_synced_at = timezone.now()
        token.save()

    sync_task = schedule_token_initial_sync(token)
    return JsonResponse(
        {
            "success": True,
            "token": serialize_token(token),
            "tokens": serialize_tokens(user),
            "articles_count": len(token.articul_numbers or []),
            "initial_sync_scheduled": sync_task is not None,
            "message": (
                f"Токен обновлён. Перечитано товаров: {len(token.articul_numbers or [])}. "
                + (
                    "Повторная первичная синхронизация поставлена в очередь."
                    if sync_task is not None
                    else "Товары обновлены, но синхронизацию не удалось поставить в очередь."
                )
            ),
        }
    )


@api_view(["GET"])
@permission_classes([HasPremiumAccess])
def articles_api(request):
    user = User.objects.get(id=request.user.id)
    query = (request.GET.get("q") or "").strip().lower()
    token_id = (request.GET.get("token_id") or request.GET.get("cabinet") or "").strip()
    try:
        limit = min(max(int(request.GET.get("limit", 5000)), 1), 10000)
    except (TypeError, ValueError):
        limit = 5000

    articles = build_article_suggestions(user)
    if token_id:
        articles = [item for item in articles if token_id in item.get("token_ids", [])]
    if query:
        articles = [
            item
            for item in articles
            if query in item["article"].lower()
            or query in item["supplier_article"].lower()
            or query in item["product_name"].lower()
        ]

    articles.sort(key=lambda item: rank_article_suggestion(item, query))
    return JsonResponse({"success": True, "articles": json_safe(articles[:limit])})


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def statistics_api(request):
    try:
        user = User.objects.get(id=request.user.id)
    except User.DoesNotExist:
        return json_error("Пользователь не найден", status=404)

    data = parse_payload(request)
    form = StatisticsForm(data, user=user)
    if not form.is_valid():
        return json_error("Проверьте параметры статистики", errors=form_errors(form))

    choice_type = form.get_choice_type()
    article_number = (form.cleaned_data.get("article") or "").strip()
    token = form.cleaned_data.get("token")
    date_start = form.cleaned_data.get("date_start")
    date_end = form.cleaned_data.get("date_end")
    date_start_2 = form.cleaned_data.get("date_start_2")
    date_end_2 = form.cleaned_data.get("date_end_2")

    base_query = Statics.objects.select_related("token").filter(
        user=user,
        date__range=(date_start, date_end),
    )
    context = {
        "choice_type": choice_type,
        "total_interval": f"{date_start.strftime('%d.%m.%Y')} - {date_end.strftime('%d.%m.%Y')}",
    }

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
    elif choice_type == "token" and token:
        data_range_1 = base_query.filter(token=token)
        if not data_range_1.exists():
            return json_error(f'Данные для токена "{token.token_name}" за указанный период не найдены', status=404)
        context.update(
            {
                "token_name": token.token_name,
                "articles_count": data_range_1.values_list("article_number_WB", flat=True).distinct().count(),
                "stats_data": prepare_statistics_data(data_range_1, date_start, date_end),
            }
        )

    if date_start_2 and date_end_2:
        base_query_2 = Statics.objects.select_related("token").filter(
            user=user,
            date__range=(date_start_2, date_end_2),
        )
        if choice_type == "article":
            data_range_2 = base_query_2.filter(article_number_WB=article_number)
        elif choice_type == "token" and token:
            data_range_2 = base_query_2.filter(token=token)
        else:
            data_range_2 = Statics.objects.none()

        if data_range_2.exists():
            context["stats_data_2"] = prepare_statistics_data(data_range_2, date_start_2, date_end_2)
            context["comparison_interval"] = f"{date_start_2.strftime('%d.%m.%Y')} - {date_end_2.strftime('%d.%m.%Y')}"

    return JsonResponse({"success": True, "result": json_safe(context)})


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def rabochka_api(request):
    try:
        user = User.objects.get(id=request.user.id)
    except User.DoesNotExist:
        return json_error("Пользователь не найден", status=404)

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

    data_range = Statics.objects.select_related("token").filter(
        user=user,
        article_number_WB__in=article_numbers,
        date__range=(date_start, date_end),
    ).order_by("-date")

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
        "total_interval": f"{date_start.strftime('%d.%m.%Y')} - {date_end.strftime('%d.%m.%Y')}",
        "stats_data": prepare_statistics_data(data_range, date_start, date_end),
    }
    return JsonResponse({"success": True, "result": json_safe(result)})


@api_view(["POST", "DELETE"])
@permission_classes([HasPremiumAccess])
def rabochka_comment_api(request):
    user = User.objects.get(id=request.user.id)
    data = parse_payload(request)
    article = data.get("article_number")
    comment_date = data.get("comment_date")
    comment_text = data.get("comment_text", "")
    if not article or not comment_date:
        return json_error("Не указан артикул или дата комментария")

    stat_entry = get_object_or_404(
        Statics.objects.select_related("token"),
        user=user,
        article_number_WB=article,
        date=comment_date,
    )
    stat_entry.comments = None if request.method == "DELETE" else comment_text
    stat_entry.save()
    invalidate_user_stats_cache(user.id)

    return JsonResponse(
        {
            "success": True,
            "message": "Комментарий удален" if request.method == "DELETE" else "Комментарий сохранен",
            "comment": stat_entry.comments or "",
        }
    )


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def leftovers_report_api(request):
    data = parse_payload(request)
    form = StocksOrdersForm(data, user=request.user)
    if not form.is_valid():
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
    cache.set(frontend_task_cache_key(request.user.id, task.id), task_info, timeout=60 * 60)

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
@permission_classes([HasPremiumAccess])
def leftovers_task_api(request, task_id):
    task_result = AsyncResult(task_id)
    if not task_result.ready():
        return JsonResponse(
            {
                "success": True,
                "status": "processing",
                "message": f'Данные еще загружаются... (проверка {request.GET.get("attempt", 1)})',
            }
        )

    if not task_result.successful():
        clear_leftovers_task_cache(request.user.id, task_id)
        request.session.pop("current_task", None)
        request.session.modified = True
        return json_error(str(task_result.result), status=500)

    task_info = cache.get(frontend_task_cache_key(request.user.id, task_id)) or request.session.get("current_task", {})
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

    request.session.pop("current_task", None)
    request.session.modified = True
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
@permission_classes([HasPremiumAccess])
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
@permission_classes([HasPremiumAccess])
def product_card_search_api(request):
    data = parse_payload(request)
    article_number = str(data.get("article") or data.get("nmID") or "").strip()
    if not article_number:
        return json_error("Введите артикул товара")
    try:
        token = get_product_card_token_from_payload(request.user, data)
        product_card = fetch_product_card(request.user, token, article_number)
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
@permission_classes([HasPremiumAccess])
def product_card_update_api(request):
    data = parse_payload(request)
    try:
        token = get_product_card_token_from_payload(request.user, data)
        result = update_wb_product_card(token, data)
    except ProductCardAPIError as exc:
        return product_card_json_error(exc)

    return JsonResponse(
        {
            "success": True,
            "message": "Карточка товара успешно обновлена",
            "data": json_safe(result),
        }
    )


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def product_card_upload_api(request):
    file = request.FILES.get("file")
    nm_id = request.POST.get("nmID")
    photo_number = request.POST.get("photoNumber")
    if not all([file, nm_id, photo_number]):
        return json_error("Не хватает данных для загрузки файла")

    try:
        token = get_product_card_token_from_payload(request.user, request.POST)
        result = upload_product_media(token, file, nm_id, photo_number)
    except ProductCardAPIError as exc:
        return product_card_json_error(exc)

    return JsonResponse({"success": True, "message": "Файл успешно загружен", "data": json_safe(result)})


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def product_card_reorder_api(request):
    nm_id = request.POST.get("nmID")
    new_order_json = request.POST.get("newOrder")
    if not all([nm_id, new_order_json]):
        return json_error("Недостаточно данных: nmID, cabinet, newOrder")

    try:
        token = get_product_card_token_from_payload(request.user, request.POST)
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


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def payments_profile_api(request):
    user = request.user
    payments = user.payments.all()[:10]
    return JsonResponse(
        json_safe(
            {
                "success": True,
                "subscription": serialize_subscription(user),
                "payments": [serialize_payment(payment) for payment in payments],
                "plans": PaymentModel.SUBSCRIPTION_PLANS,
            }
        )
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_payment_api(request):
    data = parse_payload(request)
    plan_type = data.get("plan_type")
    if plan_type not in PaymentModel.SUBSCRIPTION_PLANS:
        return json_error("Неверный тип подписки")

    plan = PaymentModel.SUBSCRIPTION_PLANS[plan_type]
    payment = PaymentModel.objects.create(
        user=request.user,
        amount=plan["amount"],
        subscription_plan=plan_type,
        status="NEW",
    )

    tbank = TBankPayment()
    order_id = f"order_{payment.id}_{uuid.uuid4().hex[:8]}"
    payment_data = tbank.init_payment(
        amount=plan["amount"],
        order_id=order_id,
        description=f"Подписка {plan['name']} на 30 дней",
        customer_key=str(request.user.id),
        success_url=request.build_absolute_uri(reverse("payments:payment_return", kwargs={"payment_id": payment.id})),
        fail_url=request.build_absolute_uri(reverse("payments:payment_return", kwargs={"payment_id": payment.id})),
        notification_url=request.build_absolute_uri(reverse("payments:tbank_webhook")),
        user_email=request.user.email,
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
        "active_sources": list(get_active_sources_today()),
        "recent_conversions": recent_conversions,
        "timestamp": timezone.now().isoformat(),
    }
    return JsonResponse(json_safe(data))


@api_view(["DELETE", "POST"])
@permission_classes([IsAuthenticated])
def delete_payment_api(request, payment_id):
    payment = get_object_or_404(PaymentModel, id=payment_id, user=request.user)
    if not payment.can_be_deleted():
        return json_error("Невозможно удалить этот платеж. Возможно, он уже оплачен.")

    if payment.tbank_payment_id:
        try:
            TBankPayment().cancel_payment(payment.tbank_payment_id)
        except Exception as exc:
            logger.info("T-Bank cancel failed for payment %s: %s", payment.id, exc)

    payment.delete()
    return JsonResponse({"success": True, "message": "Платеж удален"})
