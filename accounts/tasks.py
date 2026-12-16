from celery import shared_task

from .usage import recover_expired_reservations


@shared_task
def recover_resource_reservations():
    recover_expired_reservations()
    from datetime import timedelta
    from django.utils import timezone
    from accounts.models import ProductJourneyEvent
    ProductJourneyEvent.objects.filter(day__lt=timezone.localdate()-timedelta(days=180)).delete()


@shared_task
def resource_worker_probe():
    import os
    import socket
    return {"pid": os.getpid(), "host": socket.gethostname()}


@shared_task
def cleanup_closed_support():
    """Remove resolved old support content; never touch accounts or payments."""
    from django.utils import timezone
    from support_chat.models import SupportConversation
    now = timezone.now()
    try:
        cutoff = now.replace(year=now.year - 3)
    except ValueError:
        cutoff = now.replace(year=now.year - 3, day=28)
    return SupportConversation.objects.filter(status="resolved", legal_hold=False, last_message_at__lt=cutoff,
                                               updated_at__lt=cutoff).delete()[0]

@shared_task
def cleanup_optional_analytics():
    """Apply the published retention to usage data, never to billing records."""
    from datetime import timedelta
    from django.utils import timezone
    from accounts.models import ProductJourneyEvent, WebVitalSample, TrafficSource
    cutoff=timezone.now()-timedelta(days=180)
    return {
        'journey':ProductJourneyEvent.objects.filter(day__lt=cutoff.date()).delete()[0],
        'vitals':WebVitalSample.objects.filter(day__lt=cutoff.date()).delete()[0],
        'traffic':TrafficSource.objects.filter(last_activity__lt=cutoff).delete()[0],
    }
