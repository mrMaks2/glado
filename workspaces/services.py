from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone
from django.utils.text import slugify

from .models import AuditEvent, Membership, Organization, Workspace, WorkspaceInvitation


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
            membership = Membership.objects.filter(workspace=invitation.workspace, user=user).first()
            if membership and membership.role == "owner":
                invitation.is_active = False
                invitation.accepted_by = user
                invitation.accepted_at = timezone.now()
                invitation.save(update_fields=["is_active", "accepted_by", "accepted_at", "updated_at"])
                continue

            membership, _created = Membership.objects.update_or_create(
                workspace=invitation.workspace,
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

    return (
        Membership.objects.filter(user=user, is_active=True)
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


AUTOMATION_ROLES = {
    "repricer": {"owner", "admin", "ads_manager"},
    "autobidder": {"owner", "admin", "ads_manager"},
    "auto_replies": {"owner", "admin", "content_manager"},
    "ab_tests": {"owner", "admin", "ads_manager", "content_manager"},
    "product_cards": {"owner", "admin", "content_manager"},
    "search_seo": {"owner", "admin", "analyst", "content_manager"},
}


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
    role = token_membership_role(user, token)
    if role not in AUTOMATION_ROLES.get(capability, {"owner", "admin"}):
        raise PermissionDenied("Недостаточно прав для изменения этого кабинета")
    return role
