import hashlib
import json
import logging
import time
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import wraps

import redis
import requests
from celery.result import AsyncResult
from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.forms import UserLoginForm, UserRegistrationForm
from accounts.models import Subscription, TrafficSource
from accounts.utils.traffic_analysis import get_traffic_stats
from api_tokens.forms import UserWbAPITokenForm
from api_tokens.models import UserWBToken
from leftovers.forms import StocksOrdersForm
from leftovers.models import UserResidual
from leftovers.views import prepare_report_data
from payments.models import Payment as PaymentModel
from payments.views import TBankPayment
from product_cards.forms import ProductCardForm
from product_cards.views import (
    jwts_medias,
    url_product_list,
    url_update_product_card,
    url_upload_media,
    url_save_media,
)
from statistics_app.forms import RabochkaForm, StatisticsForm
from statistics_app.models import Statics, User
from statistics_app.tasks import process_all_users_advertising_stats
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
            "created_at": token.created_at,
            "updated_at": token.updated_at,
            "deleted_at": token.deleted_at,
            "restore_until": token.deleted_at + timedelta(days=7) if token.deleted_at else None,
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
            {"id": token.id, "name": token.token_name}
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
            {"value": value, "label": label}
            for value, label in ProductCardForm.CHOICES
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
    headers = {"Authorization": api_token_wb}
    results = []
    params = {
        "settings": {
            "cursor": {"limit": 100},
            "filter": {"withPhoto": -1},
        }
    }

    while True:
        response = requests.post(url_product_list, headers=headers, json=params, timeout=30)
        if response.status_code != 200:
            raise ValidationError(f"Ошибка №{response.status_code} при получении данных. Проверьте правильность токена.")

        response_json = response.json()
        cursor = response_json.get("cursor", {})
        for card in response_json.get("cards", []):
            results.append(card.get("nmID", 0))

        if cursor.get("total", 0) <= 99:
            break

        params = {
            "settings": {
                "cursor": {
                    "limit": 100,
                    "updatedAt": cursor.get("updatedAt", ""),
                    "nmID": cursor.get("nmID", 0),
                },
                "filter": {"withPhoto": -1},
            }
        }

    return results


def build_article_suggestions(user):
    article_map = {}

    stats_rows = Statics.objects.filter(user=user).order_by("-date").values(
        "article_number_WB",
        "article_number_seller",
        "product_name",
        "img_url",
        "token_name",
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
            },
        )
        item["product_name"] = item["product_name"] or row.get("product_name") or ""
        item["supplier_article"] = item["supplier_article"] or row.get("article_number_seller") or ""
        item["img_url"] = item["img_url"] or row.get("img_url") or ""
        token_name = row.get("token_name")
        if token_name and token_name not in item["token_names"]:
            item["token_names"].append(token_name)

    tokens = UserWBToken.objects.get_active_tokens(user=user).only("token_name", "articul_numbers")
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
                },
            )
            if token.token_name and token.token_name not in item["token_names"]:
                item["token_names"].append(token.token_name)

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
        return json_error("Проверьте логин и пароль", errors=form_errors(form))

    user = authenticate(
        username=form.cleaned_data.get("username"),
        password=form.cleaned_data.get("password"),
    )
    if not user:
        return json_error("Не удалось авторизоваться", status=401)

    login(request, user)
    try:
        traffic_sources = TrafficSource.objects.select_related("user").filter(
            session_key=request.session.session_key,
            user=user,
        )
        for traffic_source in traffic_sources:
            if not traffic_source.converted:
                traffic_source.mark_converted()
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
        return json_error("Не удалось зарегистрировать пользователя", errors=form_errors(form))

    new_user = form.save()
    try:
        traffic_sources = TrafficSource.objects.select_related("user").filter(
            session_key=request.session.session_key
        )
        for traffic_source in traffic_sources:
            if not traffic_source.converted:
                traffic_source.user = new_user
                traffic_source.mark_converted()
    except Exception as exc:
        logger.info("Traffic conversion mark failed on registration: %s", exc)

    user = authenticate(
        username=form.cleaned_data["username"],
        password=form.cleaned_data["password"],
    )
    if user:
        login(request, user)

    return JsonResponse(
        {
            "success": True,
            "auth": build_jwt_payload(user or new_user),
            "trial_days": 14,
            "subscription_plan": "Базовый",
            "user": serialize_user(user or new_user),
        }
    )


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
        if deleted_token:
            deleted_token.token_name = token_name
            deleted_token.wb_api_token = api_token_wb
            deleted_token.articul_numbers = articles
            deleted_token.has_jem = has_jem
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
            )

        time.sleep(2)
        interval = 30 if has_jem else 7
        process_all_users_advertising_stats.delay(interval=interval, token_id=token.id)
    except ValidationError as exc:
        return json_error(str(exc))
    except requests.RequestException as exc:
        logger.error("WB API connection error: %s", exc)
        return json_error(f"Ошибка соединения с WB API: {exc}", status=502)
    except Exception as exc:
        logger.exception("Unexpected token registration error")
        return json_error(f"Произошла непредвиденная ошибка: {exc}", status=500)

    return JsonResponse({"success": True, "token": serialize_token(token), "tokens": serialize_tokens(user)})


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

    token_hash = hashlib.sha256(api_token_wb.encode()).hexdigest()
    duplicate = UserWBToken.objects.filter(
        user=user,
        deleted_at__isnull=True,
        token_hash=token_hash,
    ).exclude(id=token.id)
    if duplicate.exists():
        return json_error("Токен с таким значением уже существует среди ваших активных токенов.")

    token.wb_api_token = api_token_wb
    token.token_hash = token_hash
    token.has_jem = has_jem
    token.save()
    return JsonResponse({"success": True, "token": serialize_token(token), "tokens": serialize_tokens(user)})


@api_view(["GET"])
@permission_classes([HasPremiumAccess])
def articles_api(request):
    user = User.objects.get(id=request.user.id)
    query = (request.GET.get("q") or "").strip().lower()
    try:
        limit = min(max(int(request.GET.get("limit", 5000)), 1), 10000)
    except (TypeError, ValueError):
        limit = 5000

    articles = build_article_suggestions(user)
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


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def product_card_search_api(request):
    data = parse_payload(request)
    form = ProductCardForm(data)
    if not form.is_valid():
        return json_error("Проверьте параметры поиска", errors=form_errors(form))

    article_number = form.cleaned_data.get("article", "").strip()
    cabinet = form.cleaned_data.get("cabinet")
    headers = {"Authorization": jwts_medias[cabinet]}
    params = {
        "settings": {
            "filter": {
                "textSearch": article_number,
                "withPhoto": -1,
            }
        }
    }

    try:
        response = requests.post(url_product_list, headers=headers, json=params, timeout=30)
        if response.status_code != 200:
            return json_error(f"Ошибка №{response.status_code} при получении карточки товара", status=502)
        response_data = response.json()
        cards = response_data.get("cards", [])
        if not cards:
            return json_error("Карточка товара не найдена", status=404)
        return JsonResponse({"success": True, "product_card": json_safe(cards[0]), "cabinet": cabinet})
    except requests.RequestException as exc:
        return json_error(f"Ошибка соединения с WB API: {exc}", status=502)


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def product_card_update_api(request):
    data = parse_payload(request)
    cabinet = data.get("cabinet")
    if cabinet not in jwts_medias:
        return json_error("Неизвестный кабинет")

    update_data = [
        {
            "nmID": data.get("nmID"),
            "vendorCode": data.get("vendorCode"),
            "brand": data.get("brand", ""),
            "title": data.get("title", ""),
            "description": data.get("description", ""),
            "dimensions": data.get("dimensions", {}),
            "characteristics": data.get("characteristics", []),
            "sizes": data.get("sizes", []),
        }
    ]
    headers = {
        "Authorization": jwts_medias[cabinet],
        "Content-Type": "application/json",
    }
    try:
        response = requests.post(url_update_product_card, headers=headers, json=update_data, timeout=30)
        if response.status_code == 200:
            return JsonResponse({"success": True, "message": "Карточка товара успешно обновлена"})
        return json_error(f"Ошибка обновления: {response.status_code}", status=502)
    except requests.RequestException as exc:
        return json_error(f"Ошибка соединения с WB API: {exc}", status=502)


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def product_card_upload_api(request):
    file = request.FILES.get("file")
    nm_id = request.POST.get("nmID")
    photo_number = request.POST.get("photoNumber")
    cabinet = request.POST.get("cabinet")
    if not all([file, nm_id, photo_number, cabinet]):
        return json_error("Не хватает данных для загрузки файла")
    if cabinet not in jwts_medias:
        return json_error("Неизвестный кабинет")
    if file.size > 32 * 1024 * 1024:
        return json_error("Размер файла превышает 32 МБ")

    allowed_image_types = ["image/jpeg", "image/png", "image/bmp", "image/gif", "image/webp"]
    allowed_video_types = ["video/mp4", "video/quicktime"]
    if file.content_type not in allowed_image_types + allowed_video_types:
        return json_error("Неподдерживаемый формат файла")

    headers = {
        "Authorization": jwts_medias[cabinet],
        "X-Nm-Id": str(nm_id),
        "X-Photo-Number": str(photo_number),
    }
    files = {"uploadfile": (file.name, file, file.content_type)}
    try:
        response = requests.post(url_upload_media, headers=headers, files=files, timeout=60)
        if response.status_code == 200:
            return JsonResponse({"success": True, "message": "Файл успешно загружен", "data": response.json()})
        return json_error(f"Ошибка загрузки файла: {response.status_code}", status=502)
    except requests.RequestException as exc:
        return json_error(f"Ошибка соединения с WB API: {exc}", status=502)


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def product_card_reorder_api(request):
    nm_id = request.POST.get("nmID")
    cabinet = request.POST.get("cabinet")
    new_order_json = request.POST.get("newOrder")
    if not all([nm_id, cabinet, new_order_json]):
        return json_error("Недостаточно данных: nmID, cabinet, newOrder")
    if cabinet not in jwts_medias:
        return json_error("Неизвестный кабинет")

    try:
        new_order = json.loads(new_order_json)
        headers = {"Authorization": jwts_medias[cabinet]}
        params = {
            "settings": {
                "filter": {
                    "textSearch": nm_id,
                    "withPhoto": -1,
                }
            }
        }
        response = requests.post(url_product_list, headers=headers, json=params, timeout=10)
        if response.status_code != 200:
            return json_error(f"Ошибка получения карточки: {response.status_code}", status=502)

        cards = response.json().get("cards", [])
        if not cards:
            return json_error("Карточка не найдена", status=404)

        photos = cards[0].get("photos", [])
        if len(new_order) != len(photos):
            return json_error(f"Несоответствие количества изображений: было {len(photos)}, передано {len(new_order)}")

        image_urls = []
        seen_urls = set()
        for item in new_order:
            old_index = int(item["oldIndex"])
            if old_index >= len(photos):
                return json_error(f"Некорректный индекс изображения: {old_index}")
            image_url = photos[old_index].get("big")
            if not image_url:
                image_url = next(
                    (url for url in photos[old_index].values() if isinstance(url, str) and url.startswith("http")),
                    None,
                )
            if not image_url:
                return json_error(f"Не удалось получить ссылку для изображения {old_index}")
            if image_url not in seen_urls:
                image_urls.append(image_url)
                seen_urls.add(image_url)

        save_payload = {"nmId": int(nm_id), "data": image_urls}
        save_headers = {
            "Authorization": jwts_medias[cabinet],
            "Content-Type": "application/json",
        }
        save_response = requests.post(url_save_media, headers=save_headers, json=save_payload, timeout=30)
        if save_response.status_code == 200:
            return JsonResponse(
                {
                    "success": True,
                    "message": f"Порядок {len(image_urls)} изображений успешно обновлен",
                    "data": save_response.json(),
                }
            )
        return json_error(f"Ошибка обновления порядка изображений: {save_response.status_code}", status=502)
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        return json_error(f"Некорректный порядок изображений: {exc}")
    except requests.RequestException as exc:
        return json_error(f"Ошибка соединения с WB API: {exc}", status=502)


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
    try:
        days = int(period)
    except ValueError:
        days = 30

    sources = list(get_traffic_stats(days=days))
    data = {
        "success": True,
        "period_days": days,
        "sources": sources,
        "daily_data": get_daily_traffic_stats(days),
        "summary": {
            "total_visits": sum(source["total_visits"] for source in sources),
            "total_conversions": sum(source["conversions"] for source in sources),
        },
    }
    return JsonResponse(json_safe(data))


@api_view(["GET"])
@permission_classes([IsStaffUser])
def realtime_traffic_frontend_api(request):
    recent_conversions = list(
        TrafficSource.objects.filter(
            converted=True,
            converted_at__gte=timezone.now() - timedelta(hours=24),
        )
        .select_related("user")
        .order_by("-converted_at")[:10]
        .values("user__username", "utm_source", "utm_medium", "converted_at")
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
