from rest_framework_simplejwt.authentication import JWTAuthentication

from workspaces.services import activate_request_workspace


class WorkspaceJWTAuthentication(JWTAuthentication):
    """JWT authentication enriched with the workspace selected in the session."""

    def authenticate(self, request):
        authenticated = super().authenticate(request)
        if authenticated is None:
            return None

        user, validated_token = authenticated
        activate_request_workspace(request, user)
        return user, validated_token
