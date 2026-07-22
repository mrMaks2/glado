from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone
from django.utils.text import slugify

from .models import AuditEvent, Membership, Organization, Workspace, WorkspaceInvitation


ACTIVE_WORKSPACE_SESSION_KEY = "glado_active_workspace_id"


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
    membership = activate_request_workspace(request, request.user, create=create)
    if membership is None:
        return {"active_id": None, "active": None, "items": [], "can_switch": False}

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
        }

    items = [serialize(item) for item in memberships]
    active = next(item for item in items if item["is_active"])
    return {
        "active_id": membership.workspace_id,
        "active": active,
        "items": items,
        "can_switch": len(items) > 1,
    }


@transaction.atomic
def create_workspace_for_user(user, name):
    normalized_name = " ".join(str(name or "").split())
    if len(normalized_name) < 2:
        raise ValidationError("Укажите название рабочего стола")
    if len(normalized_name) > 180:
        raise ValidationError("Название рабочего стола не должно превышать 180 символов")

    active_membership = get_primary_workspace_membership(user)
    organization = None
    if active_membership and active_membership.workspace.organization.owner_id == user.id:
        organization = active_membership.workspace.organization
    if organization is None:
        organization = Organization.objects.filter(owner=user).order_by("id").first()
    if organization is None:
        organization = Organization.objects.create(
            owner=user,
            name=(user.get_full_name() or user.email or user.username or f"Пользователь {user.pk}")[:180],
        )

    if Workspace.objects.filter(organization=organization, name__iexact=normalized_name).exists():
        raise ValidationError("Рабочий стол с таким названием уже существует")

    base_slug = slugify(normalized_name)[:160] or "workspace"
    slug = base_slug
    suffix = 2
    while Workspace.objects.filter(organization=organization, slug=slug).exists():
        suffix_text = f"-{suffix}"
        slug = f"{base_slug[: 180 - len(suffix_text)]}{suffix_text}"
        suffix += 1

    workspace = Workspace.objects.create(
        organization=organization,
        name=normalized_name,
        slug=slug,
    )
    Membership.objects.create(workspace=workspace, user=user, role="owner")
    AuditEvent.objects.create(
        workspace=workspace,
        actor=user,
        action="workspace_created",
        entity_type="workspace",
        entity_id=str(workspace.id),
        reason=f"Создан рабочий стол «{normalized_name}»",
    )
    return workspace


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
