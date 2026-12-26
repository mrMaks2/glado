from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import TrafficSource


DEFAULT_TRAFFIC_PERIOD_DAYS = 30
MAX_TRAFFIC_PERIOD_DAYS = 365


def normalize_period_days(value, default=DEFAULT_TRAFFIC_PERIOD_DAYS):
    try:
        days = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(days, 1), MAX_TRAFFIC_PERIOD_DAYS)


def human_traffic_sources():
    """Single entry point for report queries that must exclude automation."""
    return TrafficSource.objects.filter(is_human=True)


def get_traffic_stats(days=DEFAULT_TRAFFIC_PERIOD_DAYS):
    """First-touch visitor and conversion statistics for a period."""
    days = normalize_period_days(days)
    start_date = timezone.now() - timedelta(days=days)

    stats = list(
        human_traffic_sources()
        .filter(first_visit__gte=start_date)
        .values("utm_source", "utm_medium")
        .annotate(
            visitors=Count("id"),
            conversions=Count("id", filter=Q(converted=True)),
        )
        .order_by("-visitors", "utm_source", "utm_medium")
    )

    for stat in stats:
        visitors = stat["visitors"]
        stat["conversion_rate"] = round(
            stat["conversions"] / visitors * 100 if visitors else 0,
            2,
        )
        # Kept during the API transition for old templates/clients.
        stat["total_visits"] = visitors

    return stats


def get_top_converting_sources(limit=10):
    """Sources with the largest number of human conversions."""
    return (
        human_traffic_sources()
        .values("utm_source", "utm_medium", "utm_campaign")
        .annotate(
            conversions=Count("id", filter=Q(converted=True)),
            visitors=Count("id"),
        )
        .order_by("-conversions", "-visitors")[:limit]
    )


def get_user_acquisition_data(user):
    """First verified acquisition record for a user."""
    return (
        human_traffic_sources()
        .filter(user=user)
        .order_by("first_visit", "id")
        .first()
    )


def mark_visitor_converted(request, user):
    """Link the current browser visitor to a user and mark one conversion."""
    # Store the marker first: even if two login requests race, the middleware
    # can still finish linking the verified browser request.
    request.session["traffic_conversion_user_id"] = user.pk

    now = timezone.now()
    existing_user_source = human_traffic_sources().filter(user=user).first()
    if existing_user_source is not None:
        human_traffic_sources().filter(pk=existing_user_source.pk).update(
            converted=True,
            converted_at=existing_user_source.converted_at or now,
            last_activity=now,
        )
        return

    visitor_id = request.session.get("visitor_id")
    session_key = request.session.session_key
    identity_filter = Q()
    if visitor_id:
        identity_filter |= Q(visitor_id=visitor_id)
    if session_key:
        identity_filter |= Q(session_key=session_key)

    if identity_filter:
        compatible_user = Q(user=user) | Q(user__isnull=True)
        human_traffic_sources().filter(identity_filter).filter(compatible_user).update(
            user=user,
            converted=True,
            converted_at=now,
            last_activity=now,
        )
