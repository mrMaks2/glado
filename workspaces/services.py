from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.utils.text import slugify

from .models import Membership, Organization, Workspace


def get_or_create_personal_workspace(user):
    membership = (
        Membership.objects.select_related("workspace__organization")
        .filter(user=user, is_active=True)
        .order_by("id")
        .first()
    )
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
