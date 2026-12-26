from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Notification, NotificationDelivery


@receiver(post_save, sender=Notification)
def create_notification_deliveries(sender, instance, created, **kwargs):
    if not created:
        return
    channels = set(instance.channels or []) & {"email", "telegram"}
    destinations = {
        "email": instance.user.email if instance.user_id and instance.user.email else "",
        "telegram": str((instance.metadata or {}).get("telegram_chat_id") or ""),
    }
    for channel in channels:
        NotificationDelivery.objects.get_or_create(
            notification=instance,
            channel=channel,
            defaults={"destination": destinations[channel]},
        )
