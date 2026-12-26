import logging
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone
from django.utils.text import slugify

from .models import (
    AuditEvent,
    Membership,
    Notification,
    NotificationDelivery,
    Organization,
    Workspace,
    WorkspaceInvitation,
)


ACTIVE_WORKSPACE_SESSION_KEY = "glado_active_workspace_id"
logger = logging.getLogger(__name__)


def workspace_team_limit(workspace):
    """Return the finite effective seat limit for one workspace."""

    from accounts.entitlements import plan_limit

    hard_limit = max(int(getattr(settings, "WORKSPACE_TEAM_HARD_LIMIT", 50)), 1)
    plan_value = plan_limit(workspace.organization.owner, "team_members", default=1, own_subscription=True)
    if plan_value is None:
        return hard_limit
    return min(max(int(plan_value), 1), hard_limit)


def workspace_team_usage(workspace):
    """Count active members and pending invitations as occupied seats."""

    members = Membership.objects.filter(workspace=workspace, is_active=True).count()
    invitations = WorkspaceInvitation.objects.filter(
        workspace=workspace,
        is_active=True,
        accepted_at__isnull=True,
    ).count()
    return {
        "members": members,
        "invitations": invitations,
        "used": members + invitations,
        "limit": workspace_team_limit(workspace),
    }


def _dispatch_invitation_delivery(delivery_id):
    """Wake the delivery worker without losing the durable queued row on broker errors."""
    try:
        from .tasks import send_pending_notification_deliveries

        send_pending_notification_deliveries.delay(delivery_ids=[delivery_id])
    except Exception:
        logger.exception(
            "Could not dispatch workspace invitation delivery %s; beat will retry it",
            delivery_id,
        )


def queue_workspace_invitation_email(invitation):
    """Persist and dispatch a branded invitation email after the surrounding transaction commits."""
    inviter = invitation.invited_by
    inviter_name = (
        inviter.get_full_name() or inviter.email or inviter.username
        if inviter
        else "Команда GlaDO"
    )
    workspace_name = invitation.workspace.name
    role_name = invitation.get_role_display()
    action_url = f"/register?{urlencode({'email': invitation.email})}"

    NotificationDelivery.objects.filter(
        notification__kind="workspace_invitation_email",
        notification__metadata__invitation_id=invitation.id,
        status__in=("queued", "error"),
    ).update(status="skipped", last_error="Заменено новым приглашением", updated_at=timezone.now())

    notification = Notification.objects.create(
        workspace=invitation.workspace,
        user=None,
        kind="workspace_invitation_email",
        title="Вас пригласили в GlaDO",
        message=(
            f"{inviter_name} приглашает вас в рабочий стол «{workspace_name}» "
            f"с ролью «{role_name}»."
        ),
        status="resolved",
        action_url=action_url,
        channels=[],
        metadata={
            "invitation_id": invitation.id,
            "invitation_role": invitation.role,
            "email_subject": f"Приглашение в команду «{workspace_name}» — GlaDO",
            "email_greeting": "Здравствуйте!",
            "email_paragraphs": [
                (
                    f"{inviter_name} приглашает вас присоединиться к рабочему столу "
                    f"«{workspace_name}» в GlaDO."
                ),
                f"Вам назначена роль «{role_name}».",
                (
                    "Зарегистрируйтесь с этим email и подтвердите его — доступ к рабочему "
                    "столу появится автоматически."
                ),
            ],
            "email_action_label": "Принять приглашение",
            "email_note": "Если вы не ожидали это приглашение, просто проигнорируйте письмо.",
        },
    )
    delivery = NotificationDelivery.objects.create(
        notification=notification,
        channel="email",
        destination=invitation.email,
    )
    transaction.on_commit(
        lambda delivery_id=delivery.id: _dispatch_invitation_delivery(delivery_id)
    )
    return delivery


def user_has_verified_email(user):
    if not user or not getattr(user, "is_active", False) or not str(user.email or "").strip():
        return False
    # Query the profile directly: during email verification the reverse
    # one-to-one descriptor may still contain the pre-update cached profile.
    from accounts.models import UserProfile

    return UserProfile.objects.filter(user=user, email_verified_at__isnull=False).exists()


def claim_pending_workspace_invitations(user):
    """Turn invitations for a verified address into active memberships."""

    if not user_has_verified_email(user):
        return []

    email = str(user.email).strip().lower()
    accepted_memberships = []
    with transaction.atomic():
        invitations = list(
            WorkspaceInvitation.objects.select_for_update()
            .filter(email__iexact=email, is_active=True, accepted_at__isnull=True)
            .select_related("workspace")
            .order_by("created_at", "id")
        )
        for invitation in invitations:
            # The workspace row serializes seat changes from concurrent
            # invitations and registrations.
            locked_workspace = (
                Workspace.objects.select_for_update()
                .select_related("organization__owner")
                .get(pk=invitation.workspace_id)
            )
            membership = Membership.objects.filter(workspace=invitation.workspace, user=user).first()
            if membership and membership.role == "owner":
                invitation.is_active = False
                invitation.accepted_by = user
                invitation.accepted_at = timezone.now()
                invitation.save(update_fields=["is_active", "accepted_by", "accepted_at", "updated_at"])
                continue

            # A pending invitation already occupies one seat. Acceptance
            # replaces it with a membership and normally leaves usage intact.
            usage = workspace_team_usage(locked_workspace)
            projected_used = (
                usage["used"]
                - 1
                + (0 if membership and membership.is_active else 1)
            )
            if projected_used > usage["limit"]:
                logger.warning(
                    "Workspace %s invitation %s was not accepted: projected seats %s/%s",
                    locked_workspace.id,
                    invitation.id,
                    projected_used,
                    usage["limit"],
                )
                continue

            membership, _created = Membership.objects.update_or_create(
                workspace=locked_workspace,
                user=user,
                defaults={
                    "role": invitation.role,
                    "is_active": True,
                    "invited_by": invitation.invited_by,
                },
            )
            invitation.is_active = False
            invitation.accepted_by = user
            invitation.accepted_at = timezone.now()
            invitation.save(update_fields=["is_active", "accepted_by", "accepted_at", "updated_at"])
            AuditEvent.objects.create(
                workspace=invitation.workspace,
                actor=user,
                action="invitation_accepted",
                entity_type="membership",
                entity_id=str(membership.id),
                reason=f"Пользователь {email} принял приглашение с ролью {membership.get_role_display()}",
            )
            accepted_memberships.append(membership)
    return accepted_memberships


def get_primary_workspace_membership(user):
    """Prefer an explicitly invited team over an automatically created personal workspace."""

    active_workspace_id = getattr(user, "_glado_active_workspace_id", None)
    if active_workspace_id:
        active_membership = (
            Membership.objects.filter(
                user=user,
                workspace_id=active_workspace_id,
                workspace__is_active=True,
                is_active=True,
            )
            .select_related("workspace__organization")
            .first()
        )
        if active_membership:
            return active_membership

    return (
        Membership.objects.filter(user=user, workspace__is_active=True, is_active=True)
        .annotate(
            invitation_priority=Case(
                When(invited_by__isnull=False, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .select_related("workspace__organization")
        .order_by("invitation_priority", "id")
        .first()
    )


def activate_request_workspace(request, user, *, create=False):
    """Resolve and remember the workspace selected for this browser session."""

    if not user or not getattr(user, "is_authenticated", False):
        return None

    requested_id = getattr(request, "session", {}).get(ACTIVE_WORKSPACE_SESSION_KEY)
    membership = None
    if requested_id:
        membership = (
            Membership.objects.filter(
                user=user,
                workspace_id=requested_id,
                workspace__is_active=True,
                is_active=True,
            )
            .select_related("workspace__organization")
            .first()
        )

    if membership is None:
        if hasattr(user, "_glado_active_workspace_id"):
            delattr(user, "_glado_active_workspace_id")
        membership = get_primary_workspace_membership(user)

    if membership is None and create:
        workspace = get_or_create_personal_workspace(user)
        membership = Membership.objects.select_related("workspace__organization").get(
            user=user,
            workspace=workspace,
            is_active=True,
        )

    if membership:
        user._glado_active_workspace_id = membership.workspace_id
        if getattr(request, "session", None) is not None:
            request.session[ACTIVE_WORKSPACE_SESSION_KEY] = membership.workspace_id
    return membership


def workspace_switcher_context(request, *, create=False):
    from .access import workspace_access_context

    membership = activate_request_workspace(request, request.user, create=create)
    if membership is None:
        return {
            "active_id": None,
            "active": None,
            "items": [],
            "can_switch": False,
            "access": workspace_access_context(request.user),
        }

    memberships = list(
        Membership.objects.filter(
            user=request.user,
            workspace__is_active=True,
            is_active=True,
        )
        .select_related("workspace__organization")
        .order_by("workspace__name", "id")
    )

    def serialize(item):
        workspace = item.workspace
        return {
            "id": workspace.id,
            "name": workspace.name,
            "organization": workspace.organization.name,
            "role": item.role,
            "role_label": item.get_role_display(),
            "is_owner": item.role == "owner" and workspace.organization.owner_id == request.user.id,
            "is_active": workspace.id == membership.workspace_id,
            "access": workspace_access_context(request.user, membership=item),
        }

    items = [serialize(item) for item in memberships]
    active = next(item for item in items if item["is_active"])
    return {
        "active_id": membership.workspace_id,
        "active": active,
        "items": items,
        "can_switch": len(items) > 1,
        "access": workspace_access_context(request.user, membership=membership),
    }


def get_or_create_personal_workspace(user):
    claim_pending_workspace_invitations(user)
    membership = get_primary_workspace_membership(user)
    if membership:
        return membership.workspace

    organization = Organization.objects.create(
        owner=user,
        name=(user.get_full_name() or user.email or user.username or f"Пользователь {user.pk}")[:180],
    )
    base_slug = slugify(user.username or f"user-{user.pk}")[:150] or f"user-{user.pk}"
    workspace = Workspace.objects.create(
        organization=organization,
        name="Основное пространство",
        slug=f"{base_slug}-{user.pk}",
    )
    Membership.objects.create(workspace=workspace, user=user, role="owner")
    return workspace


def token_membership_role(user, token):
    if user.is_staff or user.is_superuser:
        return "owner"
    try:
        membership = Membership.objects.filter(
            workspace=token.cabinet.workspace,
            user=user,
            is_active=True,
        ).first()
    except (AttributeError, ObjectDoesNotExist):
        membership = None
    if membership:
        return membership.role
    # Historic personal tokens can predate the workspace migration.
    return "owner" if token.user_id == user.id else ""


def ensure_token_role(user, token, capability):
    from .access import roles_for_capability

    role = token_membership_role(user, token)
    if role not in roles_for_capability(capability):
        raise PermissionDenied("Недостаточно прав для изменения этого кабинета")
    return role
