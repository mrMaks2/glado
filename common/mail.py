from collections.abc import Iterable

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string


def send_branded_email(
    *,
    subject: str,
    recipients: Iterable[str],
    text_body: str,
    title: str,
    greeting: str = "",
    paragraphs: Iterable[str] = (),
    action_label: str = "",
    action_url: str = "",
    note: str = "",
    preheader: str = "",
) -> int:
    """Send an automatic service email using the shared GlaDO layout."""
    recipient_list = [str(recipient).strip() for recipient in recipients if str(recipient).strip()]
    if not recipient_list:
        return 0

    frontend_url = str(settings.FRONTEND_URL).rstrip("/")
    html_body = render_to_string(
        "common/emails/branded_message.html",
        {
            "title": title,
            "greeting": greeting,
            "paragraphs": tuple(paragraphs),
            "action_label": action_label,
            "action_url": action_url,
            "note": note,
            "preheader": preheader or title,
            "frontend_url": frontend_url,
            "logo_url": f"{frontend_url}/brand/glado-symbol.png",
        },
    )
    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipient_list,
    )
    message.attach_alternative(html_body, "text/html")
    return message.send(fail_silently=False)
