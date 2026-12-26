"""Local account and encrypted connection in the isolated sandbox database."""
from datetime import datetime, timedelta, timezone as tz
import secrets

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import Subscription, User, UserProfile
from api_tokens.models import UserWBToken
from api_tokens.security import token_fingerprint
from catalog.services import sync_token_catalog
from catalog.wb_catalog import get_all_wb_articles
from .client import SandboxClient, SandboxError, test_claims
from .seed import populate, snapshot


def require_sandbox():
    if settings.SETTINGS_MODULE != "wb_sandbox.settings" or not settings.WB_OFFICIAL_SANDBOX:
        raise SandboxError("Выберите отдельный профиль песочницы.", 403)


@transaction.atomic
def local_account(*, reset=False):
    require_sandbox()
    user, created = User.objects.get_or_create(username="wb-sandbox", defaults={"email": "sandbox@example.test"})
    password = ""
    if reset or created:
        password = secrets.token_urlsafe(15)
        user.set_password(password)
        user.save(update_fields=["password"])
    UserProfile.objects.update_or_create(user=user, defaults={
        "email_verified_at": timezone.now(), "email_verification_pending": False, "user_agreement": True,
    })
    Subscription.objects.update_or_create(user=user, defaults={
        "plan": "advanced", "is_active": True, "end_date": timezone.now() + timedelta(days=365),
    })
    return user, password


def _prepare_previews(token, rows):
    """Provide an immediately usable preview without enabling a schedule."""
    from price_tools.models import RepricerRule
    from price_tools.services import get_or_create_repricer_rule, update_repricer_rule

    items = [
        {"article_id": str(row["article"]), "is_enabled": True,
         "min_price": int(row["final"]) + 20, "max_price": int(row["final"]) + 220}
        for row in rows if row["article"] and row["final"]
    ]
    if items and not RepricerRule.objects.filter(token=token).exists():
        rule = get_or_create_repricer_rule(token.user, token)
        update_repricer_rule(rule, {"articles": items, "is_enabled": False})


def synchronize(user, *, credential=None, seed=False):
    require_sandbox()
    connection = UserWBToken.objects.get_active_tokens(user=user).filter(token_type="test").first()
    if credential is None:
        if not connection:
            raise SandboxError("Сначала подключите тестовый токен WB.", 400)
        credential = connection.wb_api_token
    claims = test_claims(credential)
    seller = str(claims.get("sid") or "")
    if not seller or len(seller) > 64 or (connection and connection.seller_id != seller):
        raise SandboxError("Проверьте, что токен относится к тому же тестовому кабинету WB.", 400)
    client = SandboxClient(credential)
    rows = populate(client) if seed else snapshot(client)
    articles, details = get_all_wb_articles(credential, include_details=True)
    now = timezone.now()
    with transaction.atomic():
        token, _ = UserWBToken.objects.update_or_create(
            user=user, token_type="test", seller_id=seller, defaults={
                "token_name": "Песочница WB", "wb_api_token": credential,
                "token_hash": token_fingerprint(credential),
                "token_expires_at": datetime.fromtimestamp(claims["exp"], tz.utc),
                "token_permissions": ["Контент", "Цены и скидки", "Отзывы и вопросы"],
                "initial_sync_status": "completed", "initial_sync_completed_at": now,
                "articul_numbers": [str(article) for article in articles], "articles_synced_at": now,
            },
        )
        sync_token_catalog(token, product_details=details)
        if seed:
            _prepare_previews(token, rows)
    return rows
