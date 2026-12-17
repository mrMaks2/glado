"""Minimal first-party milestones. Only server code can record business facts."""
import uuid
import logging
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from accounts.models import ProductJourneyEvent

SERVER_EVENTS = frozenset({"email_verified", "cabinet_connected", "sync_ready", "verified_action", "payment_succeeded", "renewal"})
PUBLIC_EVENTS = frozenset({"landing_view", "example_open", "example_step", "example_decision",
                           "welcome_play", "guide_play", "scenario_selected", "primary_cta", "registration_started"})
CLIENT_EVENTS = PUBLIC_EVENTS | {"first_useful_report", "report_exported", "note_saved", "plan_selected",
                                 "action_preview", "checkout_opened", "checkout_error", "quota_exhausted",
                                 "support_opened", "connection_error", "first_report_viewed", "value_explained",
                                 "action_previewed"}
logger = logging.getLogger(__name__)


def visit_hash(request):
    if request.headers.get("X-Glado-Analytics-Consent") != "granted":
        return ""
    try:
        value = uuid.UUID(request.headers.get("X-Glado-Visitor-Id", ""))
        if value.version != 4:
            return ""
    except (ValueError, TypeError, AttributeError):
        return ""
    return salted_hmac("glado.journey.v1", str(value), algorithm="sha256").hexdigest()


def record_server_event(user, event, *, workspace=None, request=None):
    if event not in SERVER_EVENTS:
        raise ValueError("Not a server milestone")
    try:
        with transaction.atomic():
            return _record(user, event, workspace=workspace, request=request)
    except DatabaseError:
        logger.warning("Journey milestone not recorded; primary operation continues")
        return None


def _record(user, event, *, workspace=None, request=None):
    if workspace is None:
        from workspaces.services import get_primary_workspace_membership
        membership = get_primary_workspace_membership(user)
        workspace = membership.workspace if membership else None
    from common.wb_transport import simulator_url
    return ProductJourneyEvent.objects.get_or_create(
        user=user, workspace=workspace, event=event, day=timezone.localdate(),
        defaults={"source": "server", "visit_hash": visit_hash(request) if request else "", "is_demo": bool(simulator_url() or user.is_staff or user.is_superuser)},
    )[0]
