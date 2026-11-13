from django.contrib.auth.tokens import PasswordResetTokenGenerator


class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    """Purpose-bound token that becomes invalid as soon as the user is activated."""

    key_salt = "accounts.tokens.EmailVerificationTokenGenerator"

    def _make_hash_value(self, user, timestamp):
        pending_email = getattr(getattr(user, "profile", None), "pending_email", "")
        return f"{user.pk}{user.password}{timestamp}{user.email}{pending_email}{user.is_active}"


email_verification_token_generator = EmailVerificationTokenGenerator()
