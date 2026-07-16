from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from .models import ABTest
from .services import process_test


@shared_task
def process_ab_test_state(test_id):
    return process_test(test_id)


@shared_task
def process_due_ab_tests():
    due_ids = list(
        ABTest.objects.filter(status__in=ABTest.ACTIVE_STATUSES)
        .exclude(status=ABTest.STATUS_PAUSED)
        .filter(Q(next_action_at__lte=timezone.now()) | Q(next_action_at__isnull=True))
        .order_by("next_action_at")
        .values_list("id", flat=True)[:100]
    )
    for test_id in due_ids:
        process_ab_test_state.delay(test_id)
    return {"queued": len(due_ids), "test_ids": due_ids}

