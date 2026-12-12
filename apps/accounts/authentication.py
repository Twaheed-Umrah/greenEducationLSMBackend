from rest_framework import exceptions
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from apps.common.context import set_context


import re

# What a support impersonation session may NOT do (credentials, contact details, 2FA, deletion, money movement, payout data).
IMPERSONATION_BLOCKED = re.compile(
    r"^/api/v1/(auth/password/change|me/email/|me/mobile/|me/2fa/|me/delete|me/export|me/sessions/|checkout/|orders/items/\d+/refund|teacher/payouts|teacher/documents)"
    r"|^/api/v1/teacher/profile/$"
)


class LMSJWTAuthentication(JWTAuthentication):
    """Validates signature/expiry, then that the *session* is still live, the account is active and the token post-dates any global logout."""

    def authenticate(self, request):
        res = super().authenticate(request)
        if res is not None and res[1].get("imp") and request.method != "GET" and IMPERSONATION_BLOCKED.search(request.path):
            raise exceptions.PermissionDenied("This action is not available while a support session is impersonating the account.", code="impersonation_blocked")
        return res

    def get_user(self, validated_token):
        from . import services
        from .models import User

        uid, sid = validated_token.get("user_id"), validated_token.get("sid")
        if uid is None or sid is None:
            raise InvalidToken("Token has no session.")
        user = User.objects.filter(pk=uid).first()
        if not user or user.status != "active" or not user.is_active:
            raise exceptions.AuthenticationFailed("Account is not active.", code="user_inactive")
        if user.tokens_valid_after and validated_token.get("iat", 0) < int(user.tokens_valid_after.timestamp()):
            raise exceptions.AuthenticationFailed("Session has ended.", code="session_ended")
        if not services.session_is_valid(sid):
            raise exceptions.AuthenticationFailed("Session has ended.", code="session_ended")
        if validated_token.get("imp"):
            set_context(impersonator_id=validated_token["imp"])
        return user


class OptionalJWTAuthentication(LMSJWTAuthentication):
    """Public endpoints that personalise for logged-in users: bad/absent credentials simply mean anonymous."""

    def authenticate(self, request):
        try:
            return super().authenticate(request)
        except (exceptions.AuthenticationFailed, InvalidToken, TokenError):
            return None


try:  # OpenAPI: describe the bearer scheme so the generated schema documents authentication correctly
    from drf_spectacular.extensions import OpenApiAuthenticationExtension

    class LMSJWTScheme(OpenApiAuthenticationExtension):
        target_class = "apps.accounts.authentication.LMSJWTAuthentication"
        name = "bearerAuth"

        def get_security_definition(self, auto_schema):
            return {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}

    class OptionalJWTScheme(LMSJWTScheme):
        target_class = "apps.accounts.authentication.OptionalJWTAuthentication"
        name = "optionalBearerAuth"
except ImportError:  # pragma: no cover
    pass
