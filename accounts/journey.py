"""Minimal first-party milestones. Only server code can record business facts."""
import uuid
import logging
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from accounts.models import ProductJourneyEvent

SERVER_EVENTS = frozenset({"email_verified", "cabinet_connected", "sync_ready", "verified_action", "payment_succeeded", "renewal"})
CLIENT_EVENTS = frozenset({"landing_view", "demo_open", "primary_cta", "registration_started", "first_useful_report", "action_preview", "checkout_opened", "checkout_abandoned", "quota_exhausted", "support_opened", "connection_error", "first_report_viewed", "value_explained", "action_previewed"})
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
        defaults={"source": "server", "visit_hash": visit_hash(request) if request else "", "is_demo": bool(simulator_url())},
    )[0]
