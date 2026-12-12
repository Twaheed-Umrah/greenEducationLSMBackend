from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from apps.common.crypto import EncryptedTextField
from apps.common.models import TimeStampedModel
from apps.common.uploads import private_storage


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create(self, email, password, **extra):
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("role", "student")
        return self._create(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.update(role="super_admin", is_staff=True, is_superuser=True, email_verified_at=timezone.now())
        extra.setdefault("name", "Super Admin")
        return self._create(email, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    class Role(models.TextChoices):
        STUDENT = "student"
        TEACHER = "teacher"
        SUB_ADMIN = "sub_admin"
        SUPPORT = "support"
        ADMIN = "admin"
        SUPER_ADMIN = "super_admin"

    class Status(models.TextChoices):
        ACTIVE = "active"
        BLOCKED = "blocked"
        DEACTIVATED = "deactivated"
        PENDING_DELETION = "pending_deletion"
        DELETED = "deleted"

    email = models.EmailField(unique=True, max_length=254)
    name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=20, blank=True, db_index=True)
    role = models.CharField(max_length=12, choices=Role.choices, default=Role.STUDENT, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    mobile_verified_at = models.DateTimeField(null=True, blank=True)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(default=timezone.now)
    last_login_ip = models.GenericIPAddressField(null=True, blank=True)
    tokens_valid_after = models.DateTimeField(null=True, blank=True)  # any token issued before this is rejected (global logout)
    perm_version = models.PositiveIntegerField(default=1)             # bumped when roles change -> cached permissions refresh
    block_reason = models.CharField(max_length=300, blank=True)
    password_changed_at = models.DateTimeField(null=True, blank=True)

    objects = UserManager()
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]

    class Meta:
        constraints = [models.UniqueConstraint(Lower("email"), name="user_email_lower_unique")]
        indexes = [models.Index(fields=["role", "status"])]

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} <{self.email}>"

    @property
    def is_staff_role(self):
        return self.role in ("super_admin", "admin", "sub_admin", "support")


class Profile(TimeStampedModel):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    avatar = models.ImageField(upload_to="avatars/", blank=True)
    bio = models.CharField(max_length=500, blank=True)
    country = models.CharField(max_length=2, blank=True)
    state = models.CharField(max_length=80, blank=True)
    language = models.CharField(max_length=10, default="en")
    timezone = models.CharField(max_length=40, default="Asia/Kolkata")
    date_of_birth = models.DateField(null=True, blank=True)
    notification_preferences = models.JSONField(default=dict, blank=True)  # {category: {channel: bool}}
    marketing_opt_in = models.BooleanField(default=False)


class TeacherProfile(TimeStampedModel):
    class Approval(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        REJECTED = "rejected"
        SUSPENDED = "suspended"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="teacher_profile")
    slug = models.SlugField(max_length=80, unique=True)
    headline = models.CharField(max_length=150, blank=True)
    bio = models.TextField(blank=True)
    expertise = models.JSONField(default=list, blank=True)
    experience_years = models.PositiveSmallIntegerField(default=0)
    qualifications = models.TextField(blank=True)
    website = models.URLField(blank=True)
    social_links = models.JSONField(default=dict, blank=True)
    approval_status = models.CharField(max_length=10, choices=Approval.choices, default=Approval.PENDING, db_index=True)
    approval_note = models.CharField(max_length=500, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)  # platform share; null = default
    # sensitive payout data is encrypted at rest and never returned in full by any API
    bank_account_name = models.CharField(max_length=150, blank=True)
    bank_account_number = EncryptedTextField(blank=True)
    bank_ifsc = EncryptedTextField(blank=True)
    pan = EncryptedTextField(blank=True)
    gstin = EncryptedTextField(blank=True)
    upi_id = EncryptedTextField(blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(commission_percent__isnull=True) | (models.Q(commission_percent__gte=0) & models.Q(commission_percent__lte=100)),
                                              name="teacher_commission_0_100")]


class TeacherDocument(TimeStampedModel):
    class Kind(models.TextChoices):
        ID_PROOF = "id_proof"
        QUALIFICATION = "qualification"
        PAN = "pan"
        OTHER = "other"

    class Status(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        REJECTED = "rejected"

    teacher = models.ForeignKey(User, on_delete=models.CASCADE, related_name="documents")
    kind = models.CharField(max_length=15, choices=Kind.choices)
    file = models.FileField(upload_to="teacher_docs/", storage=private_storage)
    original_name = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_note = models.CharField(max_length=300, blank=True)
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)


class TeacherAgreement(TimeStampedModel):
    teacher = models.ForeignKey(User, on_delete=models.CASCADE, related_name="agreements")
    version = models.CharField(max_length=20)
    accepted_at = models.DateTimeField(default=timezone.now)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["teacher", "version"], name="uniq_teacher_agreement")]


class TeacherInvitation(TimeStampedModel):
    email = models.EmailField()
    name = models.CharField(max_length=150, blank=True)
    token_hash = models.CharField(max_length=64, unique=True)
    invited_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)


class OTPCode(TimeStampedModel):
    """One-time code. Only an HMAC of the code is stored; codes are single-use, purpose-bound and attempt-limited."""

    target = models.CharField(max_length=254, db_index=True)
    channel = models.CharField(max_length=10)
    purpose = models.CharField(max_length=30)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["target", "purpose", "-created_at"])]


class LoginHistory(models.Model):
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.CASCADE, related_name="login_history")
    identifier = models.CharField(max_length=254, blank=True, db_index=True)
    success = models.BooleanField()
    reason = models.CharField(max_length=40, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at",)


class UserSession(TimeStampedModel):
    """One row per login (refresh-token family). Revoking it invalidates both its refresh token and its access tokens."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sessions")
    refresh_jti = models.CharField(max_length=64, unique=True)
    device = models.CharField(max_length=200, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    last_seen_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    revoke_reason = models.CharField(max_length=40, blank=True)
    mfa_verified = models.BooleanField(default=False)
    impersonator = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class TwoFactor(TimeStampedModel):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="two_factor")
    secret = EncryptedTextField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    backup_codes = models.JSONField(default=list, blank=True)  # list of sha256 hashes of unused codes


class ConsentRecord(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="consents")
    kind = models.CharField(max_length=20)  # terms | privacy | marketing
    version = models.CharField(max_length=20, default="1")
    granted = models.BooleanField(default=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)


class AccountDeletionRequest(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="deletion_requests")
    scheduled_for = models.DateTimeField(db_index=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=300, blank=True)


class ImpersonationSession(TimeStampedModel):
    admin = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    target = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=300)
    session = models.OneToOneField(UserSession, null=True, on_delete=models.SET_NULL, related_name="+")
    ended_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
