import hashlib
import logging
from html import escape
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from .tokens import email_verification_token_generator


logger = logging.getLogger("accounts.email")
User = get_user_model()

PASSWORD_RESET_RESPONSE = (
    "Если аккаунт с таким email существует, мы отправили письмо со ссылкой для восстановления пароля."
)
EMAIL_VERIFICATION_RESEND_RESPONSE = (
    "Если адрес относится к неподтверждённому аккаунту, новое письмо уже отправлено."
)


def normalize_email(value):
    return str(value or "").strip().lower()


def encode_user_id(user):
    return urlsafe_base64_encode(force_bytes(user.pk))


def get_user_from_uid(uid):
    try:
        user_id = force_str(urlsafe_base64_decode(str(uid or "")))
        return User.objects.get(pk=user_id)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        return None


def _frontend_url(path, **query):
    base_url = str(settings.FRONTEND_URL).rstrip("/")
    return f"{base_url}{path}?{urlencode(query)}"


def _send_action_email(*, subject, recipient, text_body, html_body):
    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[recipient],
    )
    message.attach_alternative(html_body, "text/html")
    return message.send(fail_silently=False)


def send_email_verification(user):
    pending_email = getattr(getattr(user, "profile", None), "pending_email", "")
    recipient = normalize_email(pending_email or user.email)
    link = _frontend_url(
        "/verify-email",
        uid=encode_user_id(user),
        token=email_verification_token_generator.make_token(user),
    )
    display_name = escape(user.first_name or user.username)
    safe_link = escape(link, quote=True)
    text_body = (
        f"Здравствуйте, {user.first_name or user.username}!\n\n"
        "Подтвердите email, чтобы активировать аккаунт GlaDO System:\n"
        f"{link}\n\n"
        "Если вы не регистрировались в GlaDO System, просто проигнорируйте это письмо."
    )
    html_body = (
        f"<p>Здравствуйте, {display_name}!</p>"
        "<p>Подтвердите email, чтобы активировать аккаунт GlaDO System.</p>"
        f'<p><a href="{safe_link}">Подтвердить email</a></p>'
        "<p>Если вы не регистрировались в GlaDO System, просто проигнорируйте это письмо.</p>"
    )
    _send_action_email(
        subject="Подтверждение email — GlaDO System",
        recipient=recipient,
        text_body=text_body,
        html_body=html_body,
    )
    return link


def send_password_reset(user):
    link = _frontend_url(
        "/reset-password",
        uid=encode_user_id(user),
        token=default_token_generator.make_token(user),
    )
    display_name = escape(user.first_name or user.username)
    safe_link = escape(link, quote=True)
    text_body = (
        f"Здравствуйте, {user.first_name or user.username}!\n\n"
        "Для вашего аккаунта GlaDO System запросили восстановление пароля.\n"
        f"Установить новый пароль: {link}\n\n"
        "Если это были не вы, ничего делать не нужно. Пароль останется прежним."
    )
    html_body = (
        f"<p>Здравствуйте, {display_name}!</p>"
        "<p>Для вашего аккаунта GlaDO System запросили восстановление пароля.</p>"
        f'<p><a href="{safe_link}">Установить новый пароль</a></p>'
        "<p>Если это были не вы, ничего делать не нужно. Пароль останется прежним.</p>"
    )
    _send_action_email(
        subject="Восстановление пароля — GlaDO System",
        recipient=user.email,
        text_body=text_body,
        html_body=html_body,
    )
    return link


def email_action_allowed(action, email, request):
    timeout = max(int(settings.AUTH_EMAIL_RATE_LIMIT_SECONDS), 1)
    email_hash = hashlib.sha256(normalize_email(email).encode("utf-8")).hexdigest()
    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip_address = (forwarded_for.split(",", 1)[0].strip() or request.META.get("REMOTE_ADDR", ""))[:64]
    ip_hash = hashlib.sha256(ip_address.encode("utf-8")).hexdigest()

    email_allowed = cache.add(f"auth-email:{action}:email:{email_hash}", 1, timeout=timeout)
    ip_key = f"auth-email:{action}:ip:{ip_hash}"
    try:
        if cache.add(ip_key, 1, timeout=timeout):
            ip_requests = 1
        else:
            ip_requests = cache.incr(ip_key)
        ip_allowed = ip_requests <= max(int(settings.AUTH_EMAIL_IP_LIMIT), 1)
    except Exception:
        logger.warning("Auth email rate-limit cache is unavailable", exc_info=True)
        ip_allowed = True

    # django-redis returns None when IGNORE_EXCEPTIONS suppresses an outage.
    # A cache failure must not disable account recovery.
    return email_allowed is not False and ip_allowed


def revoke_user_refresh_tokens(user):
    for outstanding in OutstandingToken.objects.filter(user=user).iterator():
        BlacklistedToken.objects.get_or_create(token=outstanding)
