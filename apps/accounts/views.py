import base64
import io
import os

from django.db import transaction
from django.http import JsonResponse
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.audit import log_action
from apps.common.context import client_ip
from apps.common.exceptions import NotFound, ServiceError
from apps.common.permissions import IsTeacher
from apps.common.throttling import throttled
from apps.common.uploads import safe_name, validate_upload

from . import services
from .models import LoginHistory, Profile, TeacherDocument, TeacherProfile, UserSession
from .serializers import (AcceptInvitationSerializer, AvatarSerializer, CodeSerializer, DeleteAccountSerializer, Disable2FASerializer, EmailChangeConfirmSerializer,
                          EmailChangeSerializer, EmailCodeSerializer, EmailOnlySerializer, LoginHistorySerializer, LoginSerializer, MeSerializer,
                          MobileConfirmSerializer, MobileSerializer, OTPLoginSerializer, OTPRequestSerializer, PasswordChangeSerializer, PasswordResetSerializer,
                          ProfileSerializer, PublicTeacherSerializer, RefreshSerializer, RegisterSerializer, SessionSerializer, TeacherDocumentSerializer,
                          TeacherProfileSerializer)

ANON = dict(authentication_classes=[], permission_classes=[AllowAny])
GENERIC_SENT = {"detail": "If the details are valid, a verification code has been sent."}


def _meta(request):
    return client_ip(request), request.META.get("HTTP_USER_AGENT", "")[:300]


def _sid(request):
    try:
        return request.auth.get("sid")
    except AttributeError:
        return None


# ------------------------------------------------------------------ public auth
@extend_schema(tags=["auth"], request=RegisterSerializer, responses={201: OpenApiResponse(description="Always the same body, whether or not the email was already registered")})
@throttled("register")
class RegisterView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = RegisterSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = dict(ser.validated_data)
        with transaction.atomic():
            services.register(role=d["role"], name=d["name"], email=d["email"], password=d["password"], mobile=d.get("mobile", ""), accept_terms=d["accept_terms"],
                              accept_privacy=d["accept_privacy"], ip=client_ip(request), marketing=d.get("marketing", False), teacher=d.get("teacher"))
        return Response(GENERIC_SENT, status=status.HTTP_201_CREATED)


@extend_schema(tags=["auth"], request=EmailCodeSerializer, responses={200: dict})
@throttled("otp_verify")
class VerifyEmailView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = EmailCodeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.verify_email(ser.validated_data["email"], ser.validated_data["code"])
        return Response({"detail": "Email verified. You can now log in."})


@extend_schema(tags=["auth"], request=EmailOnlySerializer, responses={200: dict})
@throttled("otp_send")
class ResendVerificationView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = EmailOnlySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.resend_verification(ser.validated_data["email"])
        return Response(GENERIC_SENT)


@extend_schema(tags=["auth"], request=LoginSerializer, responses={200: dict})
@throttled("login")
class LoginView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = LoginSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        ip, ua = _meta(request)
        return Response(services.login(identifier=d["identifier"], password=d["password"], ip=ip, ua=ua, captcha_token=d.get("captcha_token", ""),
                                       totp_code=d.get("totp_code", ""), remember_me=d["remember_me"]))


@extend_schema(tags=["auth"], request=OTPRequestSerializer, responses={200: dict})
@throttled("otp_send")
class LoginOTPRequestView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = OTPRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.request_login_otp(ser.validated_data["identifier"])
        return Response(GENERIC_SENT)


@extend_schema(tags=["auth"], request=OTPLoginSerializer, responses={200: dict})
@throttled("otp_verify")
class LoginOTPVerifyView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = OTPLoginSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        ip, ua = _meta(request)
        return Response(services.login_with_otp(identifier=d["identifier"], code=d["code"], ip=ip, ua=ua, totp_code=d.get("totp_code", ""), remember_me=d["remember_me"]))


@extend_schema(tags=["auth"], request=RefreshSerializer, responses={200: dict})
@throttled("login")
class RefreshView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = RefreshSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ip, ua = _meta(request)
        return Response(services.refresh_tokens(ser.validated_data["refresh"], {"ip": ip, "ua": ua}))


@extend_schema(tags=["auth"], request=EmailOnlySerializer, responses={200: dict})
@throttled("password_reset")
class ForgotPasswordView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = EmailOnlySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.request_password_reset(ser.validated_data["email"])
        return Response({"detail": "If an account exists for this email, a reset code has been sent."})


@extend_schema(tags=["auth"], request=PasswordResetSerializer, responses={200: dict})
@throttled("otp_verify")
class ResetPasswordView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = PasswordResetSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        services.reset_password(d["email"], d["code"], d["new_password"])
        return Response({"detail": "Password updated. Please log in."})


@extend_schema(tags=["auth"], request=AcceptInvitationSerializer, responses={201: dict})
@throttled("register")
class AcceptInvitationView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def post(self, request):
        ser = AcceptInvitationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        user = services.accept_invitation(d["token"], d["name"], d["password"], ip=client_ip(request))
        return Response({"detail": "Your teacher account is ready. You can log in.", "email": user.email}, status=status.HTTP_201_CREATED)


# ------------------------------------------------------------------ session management
@extend_schema(tags=["auth"], request=None, responses={200: dict})
class LogoutView(APIView):
    def post(self, request):
        services.revoke_session(request.user, _sid(request))
        return Response({"detail": "Logged out."})


@extend_schema(tags=["auth"], request=None, responses={200: dict})
class LogoutAllView(APIView):
    def post(self, request):
        services.revoke_all_sessions(request.user, reason="logout_all")
        return Response({"detail": "Logged out of all devices."})


@extend_schema(tags=["auth"], request=CodeSerializer, responses={200: dict})
@throttled("otp_verify")
class StepUpMFAView(APIView):
    """Upgrade the current session after a TOTP check; returns a fresh access token carrying mfa=true."""

    def post(self, request):
        ser = CodeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response({"access": services.step_up_mfa(request.user, _sid(request), ser.validated_data["code"])})


@extend_schema(tags=["account"], request=PasswordChangeSerializer, responses={200: dict})
@throttled("password_reset")
class ChangePasswordView(APIView):
    def post(self, request):
        ser = PasswordChangeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.change_password(request.user, ser.validated_data["current_password"], ser.validated_data["new_password"], keep_session_id=_sid(request))
        return Response({"detail": "Password changed. Other devices were logged out."})


# ------------------------------------------------------------------ me
@extend_schema(tags=["account"], responses=MeSerializer)
class MeView(APIView):
    def get(self, request):
        return Response(MeSerializer(request.user).data)


@extend_schema(tags=["account"], request=ProfileSerializer, responses=ProfileSerializer)
class ProfileView(APIView):
    def get(self, request):
        Profile.objects.get_or_create(user=request.user)
        return Response(ProfileSerializer(request.user).data)

    def patch(self, request):
        ser = ProfileSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        u = request.user
        with transaction.atomic():
            p, _ = Profile.objects.get_or_create(user=u)
            if "name" in d:
                u.name = d["name"]
                u.save(update_fields=["name"])
            for k in ("bio", "country", "state", "language", "timezone", "date_of_birth", "marketing_opt_in"):
                if k in d:
                    setattr(p, k, d[k])
            if "notification_preferences" in d:
                p.notification_preferences = d["notification_preferences"]
            p.save()
        return Response(ProfileSerializer(u).data)


@extend_schema(tags=["account"], request={"multipart/form-data": AvatarSerializer}, responses=MeSerializer)
@throttled("upload")
class AvatarView(APIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        ser = AvatarSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        f = ser.validated_data["file"]
        validate_upload(f, "image", max_mb=5)
        p, _ = Profile.objects.get_or_create(user=request.user)
        p.avatar.save(safe_name(f.name), f, save=True)
        return Response(MeSerializer(request.user).data)

    def delete(self, request):
        p, _ = Profile.objects.get_or_create(user=request.user)
        p.avatar = ""
        p.save(update_fields=["avatar", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["account"], request=EmailChangeSerializer, responses={200: dict})
@throttled("otp_send")
class EmailChangeRequestView(APIView):
    def post(self, request):
        ser = EmailChangeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            services.request_email_change(request.user, ser.validated_data["new_email"], ser.validated_data["password"])
        except ServiceError as e:
            if e.code != "email_change_requested":
                raise
        return Response(GENERIC_SENT)


@extend_schema(tags=["account"], request=EmailChangeConfirmSerializer, responses={200: dict})
@throttled("otp_verify")
class EmailChangeConfirmView(APIView):
    def post(self, request):
        ser = EmailChangeConfirmSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.confirm_email_change(request.user, ser.validated_data["new_email"], ser.validated_data["code"])
        return Response({"detail": "Email updated. Please log in again."})


@extend_schema(tags=["account"], request=MobileSerializer, responses={200: dict})
@throttled("otp_send")
class MobileRequestView(APIView):
    def post(self, request):
        ser = MobileSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.request_mobile_verification(request.user, ser.validated_data["mobile"])
        return Response(GENERIC_SENT)


@extend_schema(tags=["account"], request=MobileConfirmSerializer, responses={200: dict})
@throttled("otp_verify")
class MobileConfirmView(APIView):
    def post(self, request):
        ser = MobileConfirmSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.confirm_mobile(request.user, ser.validated_data["mobile"], ser.validated_data["code"])
        return Response({"detail": "Mobile number verified."})


# ------------------------------------------------------------------ 2FA
def _qr_data_uri(text: str) -> str:
    import qrcode

    buf = io.BytesIO()
    qrcode.make(text, box_size=5, border=2).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


@extend_schema(tags=["account"], request=None, responses={200: dict})
@throttled("otp_send")
class TwoFactorSetupView(APIView):
    def post(self, request):
        data = services.start_2fa(request.user)
        return Response({**data, "qr": _qr_data_uri(data["otpauth_url"])})


@extend_schema(tags=["account"], request=CodeSerializer, responses={200: dict})
@throttled("otp_verify")
class TwoFactorConfirmView(APIView):
    def post(self, request):
        ser = CodeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        codes = services.confirm_2fa(request.user, ser.validated_data["code"])
        return Response({"backup_codes": codes, "detail": "Store these backup codes now; they are shown only once."})


@extend_schema(tags=["account"], request=Disable2FASerializer, responses={200: dict})
@throttled("otp_verify")
class TwoFactorDisableView(APIView):
    def post(self, request):
        ser = Disable2FASerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.disable_2fa(request.user, ser.validated_data["password"], ser.validated_data["code"])
        return Response({"detail": "Two-factor authentication disabled. All sessions were logged out."})


# ------------------------------------------------------------------ sessions / history / privacy
@extend_schema(tags=["account"], responses=SessionSerializer(many=True))
class MySessionsView(generics.ListAPIView):
    serializer_class = SessionSerializer
    pagination_class = None

    def get_queryset(self):
        from django.utils import timezone

        return UserSession.objects.filter(user=self.request.user, revoked_at__isnull=True, expires_at__gt=timezone.now(), impersonator__isnull=True).order_by("-last_seen_at")

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "sid": _sid(self.request)}


@extend_schema(tags=["account"], request=None, responses={204: None})
class MySessionRevokeView(APIView):
    def delete(self, request, pk):
        if not services.revoke_session(request.user, pk, reason="user_revoked"):
            raise NotFound()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["account"], responses=LoginHistorySerializer(many=True))
class MyLoginHistoryView(generics.ListAPIView):
    serializer_class = LoginHistorySerializer

    def get_queryset(self):
        return LoginHistory.objects.filter(user=self.request.user).order_by("-created_at")


@extend_schema(tags=["account"], responses={200: dict})
class MyConsentsView(APIView):
    def get(self, request):
        return Response(list(request.user.consents.values("kind", "version", "granted", "created_at").order_by("-created_at")))


@extend_schema(tags=["account"], request=DeleteAccountSerializer, responses={200: dict})
@throttled("password_reset")
class DeleteAccountView(APIView):
    def post(self, request):
        ser = DeleteAccountSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.request_deletion(request.user, ser.validated_data["password"], ser.validated_data.get("reason", ""))
        return Response({"detail": "Deletion scheduled. Log in again within the grace period to cancel."})


@extend_schema(tags=["account"], request=None, responses={200: dict})
class CancelDeletionView(APIView):
    def post(self, request):
        return Response({"cancelled": services.cancel_deletion(request.user)})


@extend_schema(tags=["account"], responses={200: dict})
@throttled("bulk")
class ExportMyDataView(APIView):
    def get(self, request):
        log_action(request.user, "account.data_export", request.user)
        resp = JsonResponse(services.export_personal_data(request.user), json_dumps_params={"indent": 2, "default": str})
        resp["Content-Disposition"] = 'attachment; filename="my-data.json"'
        resp["Cache-Control"] = "private, no-store"
        return resp


# ------------------------------------------------------------------ teacher
@extend_schema(tags=["teacher-profile"], request=TeacherProfileSerializer, responses=TeacherProfileSerializer)
class TeacherProfileView(APIView):
    permission_classes = [IsAuthenticated, IsTeacher]

    def _profile(self, request):
        tp = TeacherProfile.objects.filter(user=request.user).first()
        if not tp:
            raise NotFound()
        return tp

    def get(self, request):
        return Response(TeacherProfileSerializer(self._profile(request)).data)

    def patch(self, request):
        tp = self._profile(request)
        ser = TeacherProfileSerializer(tp, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        sensitive = sorted(set(ser.validated_data) & {"bank_account_name", "bank_account_number", "bank_ifsc", "pan", "gstin", "upi_id"})
        ser.save()
        if sensitive:
            log_action(request.user, "teacher.payout_details_updated", tp, fields=sensitive)  # field names only, never values
        return Response(TeacherProfileSerializer(tp).data)


@extend_schema(tags=["teacher-profile"], request={"multipart/form-data": TeacherDocumentSerializer}, responses=TeacherDocumentSerializer(many=True))
@throttled("upload")
class TeacherDocumentsView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, IsTeacher]
    serializer_class = TeacherDocumentSerializer
    parser_classes = [MultiPartParser, FormParser]
    pagination_class = None

    def get_queryset(self):
        return TeacherDocument.objects.filter(teacher=self.request.user).order_by("-created_at")

    def perform_create(self, ser):
        f = ser.validated_data["file"]
        ext = os.path.splitext(f.name or "")[1].lower()
        name = validate_upload(f, "image" if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif"} else "document", max_mb=10)
        if self.get_queryset().count() >= 20:
            raise ServiceError("Document limit reached.", "too_many_documents", 409)
        ser.save(teacher=self.request.user, original_name=name)


@extend_schema(tags=["teachers"], responses={200: dict})
@throttled("browse")
class PublicTeacherView(APIView):
    authentication_classes, permission_classes = ANON["authentication_classes"], ANON["permission_classes"]

    def get(self, request, slug):
        from apps.catalog.models import Course
        from apps.catalog.serializers import CourseCardSerializer

        tp = TeacherProfile.objects.filter(slug=slug, approval_status="approved", user__status="active").select_related("user__profile").first()
        if not tp:
            raise NotFound()
        courses = Course.objects.filter(teacher=tp.user, status="published", deleted_at__isnull=True).select_related("teacher__teacher_profile", "category")
        return Response({**PublicTeacherSerializer(tp).data, "courses": CourseCardSerializer(courses, many=True, context={"request": request}).data})
