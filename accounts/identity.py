"""Consistent display identity for API responses."""


def user_display_name(user):
    full_name = str(user.get_full_name() or "").strip()
    username = str(getattr(user, "username", "") or "").strip()
    email = str(getattr(user, "email", "") or "").strip()
    email_name = email.split("@", 1)[0].strip()
    return full_name or username or email_name or f"Пользователь {user.pk}"


def user_avatar_initial(user):
    """Match the automatic avatar shown in the authenticated user header."""

    first_name = str(getattr(user, "first_name", "") or "").strip()
    username = str(getattr(user, "username", "") or "").strip()
    source = first_name or username or "U"
    return source[:1].upper()
