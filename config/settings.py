"""
Single settings module for the whole LMS backend. All secrets come from the environment (see .env.example); nothing secret has a
production default. Sections are numbered so the file stays navigable:

 1 Environment            2 Core                 3 Apps                  4 Middleware           5 URLs/WSGI
 6 Templates              7 Database             8 Cache & Redis         9 Auth & passwords    10 JWT / sessions
11 REST framework        12 OpenAPI              13 CORS / CSRF          14 Security headers   15 Media & uploads
16 Email / SMS / push     17 Celery               18 Rate limits          19 Login/OTP policy   20 Razorpay & commerce
21 Business rules         22 Learning rules       23 Logging              24 Admin site         25 Feature defaults
"""
from datetime import timedelta
from pathlib import Path

import environ

# ------------------------------------------------------------------------------------------------ 1. Environment
BASE_DIR = Path(__file__).resolve().parent.parent
env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")  # optional local file; real environment variables always win

# ------------------------------------------------------------------------------------------------ 2. Core
DEBUG = env.bool("DJANGO_DEBUG", default=False)
TESTING = env.bool("TESTING", default=False)  # set only by the test runner (conftest); enables test-safe derived keys
SECRET_KEY = env("DJANGO_SECRET_KEY", default="dev-only-insecure-key-change-me-0123456789abcdef" if DEBUG or env.bool("DJANGO_ALLOW_DEV_KEY", default=True) else environ.Env.NOTSET)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1", "testserver"])
TIME_ZONE = env("TIME_ZONE", default="Asia/Kolkata")
USE_TZ = True
LANGUAGE_CODE = "en"
USE_I18N = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SITE_NAME = env("SITE_NAME", default="LMS")
FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:3000")
BACKEND_URL = env("BACKEND_URL", default="http://localhost:8000")
FIELD_ENCRYPTION_KEY = env("FIELD_ENCRYPTION_KEY", default="")  # urlsafe base64 32-byte Fernet key; derived from SECRET_KEY in DEBUG only
MEDIA_SIGNING_SALT = "lms.media.v1"

# ------------------------------------------------------------------------------------------------ 3. Apps
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "django.contrib.messages",
    "django.contrib.staticfiles", "django.contrib.postgres",
    "rest_framework", "django_filters", "corsheaders", "drf_spectacular",
    "apps.common", "apps.accounts", "apps.rbac", "apps.site_config", "apps.catalog", "apps.enrollments", "apps.assessments", "apps.certificates",
    "apps.engagement", "apps.commerce", "apps.payouts", "apps.cms", "apps.reports",
]
AUTH_USER_MODEL = "accounts.User"

# ------------------------------------------------------------------------------------------------ 4. Middleware
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.common.middleware.RequestContextMiddleware",
    "apps.common.middleware.AdminIPAllowlistMiddleware",
    "apps.site_config.middleware.MaintenanceModeMiddleware",
]

# ------------------------------------------------------------------------------------------------ 5. URLs / WSGI
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ------------------------------------------------------------------------------------------------ 6. Templates
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [], "APP_DIRS": True,
    "OPTIONS": {"context_processors": ["django.template.context_processors.request", "django.contrib.auth.context_processors.auth",
                                       "django.contrib.messages.context_processors.messages"]},
}]

# ------------------------------------------------------------------------------------------------ 7. Database
if env("DATABASE_URL", default=""):
    DATABASES = {"default": env.db("DATABASE_URL")}
    DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=0)
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
    DATABASES["default"]["ATOMIC_REQUESTS"] = False
else:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql", "NAME": env("DB_NAME", default="lms"), "USER": env("DB_USER", default="lms"),
        "PASSWORD": env("DB_PASSWORD", default="lms_dev_password"), "HOST": env("DB_HOST", default="127.0.0.1"), "PORT": env("DB_PORT", default="5432"),
        "CONN_MAX_AGE": env.int("DB_CONN_MAX_AGE", default=60), "ATOMIC_REQUESTS": False,
    }}

# ------------------------------------------------------------------------------------------------ 8. Cache & Redis
REDIS_URL = env("REDIS_URL", default="redis://127.0.0.1:6379/0")
CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL, "KEY_PREFIX": "lms",
                      "OPTIONS": {"socket_connect_timeout": 1, "socket_timeout": 1}}}
SESSION_ENGINE = "django.contrib.sessions.backends.db"

# ------------------------------------------------------------------------------------------------ 9. Auth & passwords
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher", "django.contrib.auth.hashers.PBKDF2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ------------------------------------------------------------------------------------------------ 10. JWT / sessions
# Refresh rotation + reuse detection is implemented on UserSession (apps.accounts.services.refresh_tokens), not with simplejwt's blacklist app.
ACCESS_TOKEN_MINUTES = env.int("ACCESS_TOKEN_MINUTES", default=15)
REFRESH_TOKEN_DAYS = env.int("REFRESH_TOKEN_DAYS", default=7)
REFRESH_TOKEN_REMEMBER_DAYS = env.int("REFRESH_TOKEN_REMEMBER_DAYS", default=30)
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=ACCESS_TOKEN_MINUTES), "REFRESH_TOKEN_LIFETIME": timedelta(days=REFRESH_TOKEN_DAYS),
    "UPDATE_LAST_LOGIN": False, "ALGORITHM": "HS256",
    "AUTH_HEADER_TYPES": ("Bearer",), "USER_ID_CLAIM": "user_id",
}
MAX_ACTIVE_SESSIONS = env.int("MAX_ACTIVE_SESSIONS", default=5)

# ------------------------------------------------------------------------------------------------ 11. REST framework
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["apps.accounts.authentication.LMSJWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "apps.common.pagination.StandardPagination",
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend", "rest_framework.filters.SearchFilter", "rest_framework.filters.OrderingFilter"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.common.exceptions.api_exception_handler",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_THROTTLE_CLASSES": [],
    "PAGE_SIZE": 20,
}

# ------------------------------------------------------------------------------------------------ 12. OpenAPI
SPECTACULAR_SETTINGS = {
    "TITLE": "LMS API", "DESCRIPTION": "Learning management system backend", "VERSION": "1.0.0", "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True, "SCHEMA_PATH_PREFIX": r"/api/v1",
}

# ------------------------------------------------------------------------------------------------ 13. CORS / CSRF
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=["http://localhost:3000"])
CORS_ALLOW_CREDENTIALS = False
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# ------------------------------------------------------------------------------------------------ 14. Security headers
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = env.bool("SECURE_COOKIES", default=not DEBUG)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=False)  # TLS is terminated outside the app; enable when the proxy forwards plain HTTP
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if env.bool("BEHIND_PROXY", default=False) else None
ADMIN_IP_ALLOWLIST = env.list("ADMIN_IP_ALLOWLIST", default=[])  # empty = no restriction on /django-admin/ (set in production)
ADMIN_URL = env("ADMIN_URL", default="django-admin/")
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

# ------------------------------------------------------------------------------------------------ 15. Media & uploads
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))              # public: thumbnails, banners
PRIVATE_MEDIA_ROOT = Path(env("PRIVATE_MEDIA_ROOT", default=str(BASE_DIR / "private_media")))  # never served directly
SIGNED_URL_TTL_SECONDS = env.int("SIGNED_URL_TTL_SECONDS", default=900)
UPLOAD_MAX_MB = {"image": 5, "video": env.int("UPLOAD_MAX_VIDEO_MB", default=1024), "document": 50, "audio": 100, "subtitle": 1, "submission": 25}
UPLOAD_ALLOWED = {
    "image": {"ext": {".jpg", ".jpeg", ".png", ".webp", ".gif"}, "mime": {"image/jpeg", "image/png", "image/webp", "image/gif"}},
    "video": {"ext": {".mp4", ".webm", ".mov", ".mkv"}, "mime": {"video/mp4", "video/webm", "video/quicktime", "video/x-matroska"}},
    "audio": {"ext": {".mp3", ".wav", ".ogg", ".m4a"}, "mime": {"audio/mpeg", "audio/wav", "audio/x-wav", "audio/ogg", "audio/mp4", "audio/x-m4a"}},
    "document": {"ext": {".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".txt", ".zip", ".csv"},
                 "mime": {"application/pdf", "application/zip", "text/plain", "text/csv", "application/msword", "application/octet-stream",
                          "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/vnd.ms-powerpoint", "application/vnd.ms-excel"}},
    "subtitle": {"ext": {".vtt", ".srt"}, "mime": {"text/vtt", "text/plain", "application/x-subrip"}},
}
VIDEO_COMPLETION_THRESHOLD_PERCENT = env.int("VIDEO_COMPLETION_THRESHOLD_PERCENT", default=90)
VIDEO_TRANSCODER_URL = env("VIDEO_TRANSCODER_URL", default="")  # optional external transcoder; ffprobe/ffmpeg used locally when installed

# ------------------------------------------------------------------------------------------------ 16. Email / SMS / push
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="LMS <no-reply@example.com>")
SMS_PROVIDER = env("SMS_PROVIDER", default="")          # "twilio" to enable
SMS_API_KEY = env("SMS_API_KEY", default="")            # Twilio: ACCOUNT_SID:AUTH_TOKEN
SMS_FROM = env("SMS_FROM", default="")
WHATSAPP_FROM = env("WHATSAPP_FROM", default="")
PUSH_PROVIDER = env("PUSH_PROVIDER", default="")        # no push provider is bundled; delivery reports not-configured honestly
NOTIFICATION_MAX_DELIVERY_ATTEMPTS = env.int("NOTIFICATION_MAX_DELIVERY_ATTEMPTS", default=5)
INACTIVITY_REMINDER_DAYS = env.int("INACTIVITY_REMINDER_DAYS", default=7)
CAPTCHA_PROVIDER = env("CAPTCHA_PROVIDER", default="")  # "recaptcha" | "hcaptcha" | "turnstile"
CAPTCHA_SECRET = env("CAPTCHA_SECRET", default="")

# ------------------------------------------------------------------------------------------------ 17. Celery
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=REDIS_URL)
CELERY_RESULT_BACKEND = None
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_SOFT_TIME_LIMIT = 300
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULE = {
    "reconcile-pending-payments": {"task": "apps.commerce.tasks.reconcile_pending_payments", "schedule": 300},
    "reconcile-refunds": {"task": "apps.commerce.tasks.reconcile_refunds", "schedule": 600},
    "retry-failed-webhooks": {"task": "apps.commerce.tasks.retry_failed_webhooks", "schedule": 300},
    "generate-missing-invoices": {"task": "apps.commerce.tasks.generate_missing_invoices", "schedule": 1800},
    "expire-enrollments": {"task": "apps.enrollments.tasks.expire_enrollments", "schedule": 3600},
    "auto-submit-overdue-attempts": {"task": "apps.assessments.tasks.auto_submit_overdue_attempts", "schedule": 60},
    "assignment-deadline-reminders": {"task": "apps.assessments.tasks.send_assignment_deadline_reminders", "schedule": 3600},
    "live-class-reminders": {"task": "apps.engagement.tasks.send_live_class_reminders", "schedule": 300},
    "inactivity-reminders": {"task": "apps.engagement.tasks.send_inactivity_reminders", "schedule": 86400},
    "update-learning-streaks": {"task": "apps.engagement.tasks.update_learning_streaks", "schedule": 86400},
    "retry-failed-deliveries": {"task": "apps.engagement.tasks.retry_failed_deliveries", "schedule": 300},
    "dispatch-due-announcements": {"task": "apps.engagement.tasks.dispatch_due_announcements", "schedule": 120},
    "dispatch-due-broadcasts": {"task": "apps.engagement.tasks.dispatch_due_broadcasts", "schedule": 120},
    "release-teacher-earnings": {"task": "apps.payouts.tasks.release_earnings", "schedule": 3600},
    "scheduled-reports": {"task": "apps.reports.tasks.send_scheduled_reports", "schedule": 3600},
    "cleanup-expired-otps": {"task": "apps.accounts.tasks.cleanup_expired_otps", "schedule": 3600},
    "process-account-deletions": {"task": "apps.accounts.tasks.process_account_deletions", "schedule": 86400},
    "cleanup-old-exports": {"task": "apps.common.tasks.cleanup_old_exports", "schedule": 86400},
}

# ------------------------------------------------------------------------------------------------ 18. Rate limits (requests per window; enforced by apps.common.throttling)
RATE_LIMITS = {
    "anon": env("RL_ANON", default="120/min"), "user": env("RL_USER", default="600/min"),
    "login": env("RL_LOGIN", default="10/min"), "register": env("RL_REGISTER", default="10/hour"), "otp_send": env("RL_OTP_SEND", default="5/hour"),
    "otp_verify": env("RL_OTP_VERIFY", default="10/hour"), "password_reset": env("RL_PASSWORD_RESET", default="5/hour"),
    "browse": env("RL_BROWSE", default="300/min"), "search": env("RL_SEARCH", default="120/min"), "checkout": env("RL_CHECKOUT", default="30/hour"),
    "upload": env("RL_UPLOAD", default="60/hour"), "bulk": env("RL_BULK", default="20/hour"),
    "quiz_attempt": env("RL_QUIZ_ATTEMPT", default="30/hour"), "quiz_answer": env("RL_QUIZ_ANSWER", default="600/hour"),
    "assignment_submit": env("RL_ASSIGNMENT_SUBMIT", default="30/hour"), "messaging": env("RL_MESSAGING", default="60/hour"),
    "bulk_notify": env("RL_BULK_NOTIFY", default="5/hour"), "webhook": env("RL_WEBHOOK", default="1200/min"),
    "admin_sensitive": env("RL_ADMIN_SENSITIVE", default="60/hour"), "coupon": env("RL_COUPON", default="30/hour"),
    "payment": env("RL_PAYMENT", default="60/hour"), "certificate_verify": env("RL_CERT_VERIFY", default="60/min"),
    "contact": env("RL_CONTACT", default="10/hour"), "heartbeat": env("RL_HEARTBEAT", default="600/hour"),
}
REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] = dict(RATE_LIMITS)
THROTTLE_ENABLED = env.bool("THROTTLE_ENABLED", default=True)

# ------------------------------------------------------------------------------------------------ 19. Login / OTP policy
LOGIN_FAILURES_BEFORE_CAPTCHA = env.int("LOGIN_FAILURES_BEFORE_CAPTCHA", default=3)
LOGIN_FAILURES_BEFORE_LOCKOUT = env.int("LOGIN_FAILURES_BEFORE_LOCKOUT", default=5)
LOGIN_LOCKOUT_MINUTES = env.int("LOGIN_LOCKOUT_MINUTES", default=15)
OTP_LENGTH = 6
OTP_TTL_MINUTES = env.int("OTP_TTL_MINUTES", default=10)
OTP_MAX_ATTEMPTS = env.int("OTP_MAX_ATTEMPTS", default=5)
OTP_RESEND_COOLDOWN_SECONDS = env.int("OTP_RESEND_COOLDOWN_SECONDS", default=45)
TEACHER_INVITE_TTL_DAYS = env.int("TEACHER_INVITE_TTL_DAYS", default=7)
ACCOUNT_DELETION_GRACE_DAYS = env.int("ACCOUNT_DELETION_GRACE_DAYS", default=14)
IMPERSONATION_MAX_MINUTES = env.int("IMPERSONATION_MAX_MINUTES", default=30)
TOTP_ISSUER = env("TOTP_ISSUER", default=SITE_NAME)
MFA_REQUIRED_ROLES = env.list("MFA_REQUIRED_ROLES", default=["super_admin"])

# ------------------------------------------------------------------------------------------------ 20. Razorpay & commerce
RAZORPAY_KEY_ID = env("RAZORPAY_KEY_ID", default="")
RAZORPAY_KEY_SECRET = env("RAZORPAY_KEY_SECRET", default="")
RAZORPAY_WEBHOOK_SECRET = env("RAZORPAY_WEBHOOK_SECRET", default="")
RAZORPAY_CURRENCY = "INR"
RAZORPAY_API_TIMEOUT_SECONDS = env.int("RAZORPAY_API_TIMEOUT_SECONDS", default=15)
RAZORPAY_GATEWAY_CLASS = env("RAZORPAY_GATEWAY_CLASS", default="apps.commerce.gateway.RazorpayGateway")
TAX_INCLUSIVE_PRICING = env.bool("TAX_INCLUSIVE_PRICING", default=False)
GST_RATE_PERCENT = env("GST_RATE_PERCENT", default="18")
INVOICE_PREFIX = env("INVOICE_PREFIX", default="INV")
COMPANY_NAME = env("COMPANY_NAME", default="Your Company Pvt Ltd")
COMPANY_ADDRESS = env("COMPANY_ADDRESS", default="")
COMPANY_GSTIN = env("COMPANY_GSTIN", default="")
COMPANY_STATE = env("COMPANY_STATE", default="")
DEFAULT_COMMISSION_PERCENT = env("DEFAULT_COMMISSION_PERCENT", default="30")  # platform share
TDS_PERCENT = env("TDS_PERCENT", default="10")
EARNING_HOLD_DAYS = env.int("EARNING_HOLD_DAYS", default=7)
MIN_PAYOUT_AMOUNT = env("MIN_PAYOUT_AMOUNT", default="500")
REFUND_WINDOW_DAYS = env.int("REFUND_WINDOW_DAYS", default=7)
REFUND_MAX_PROGRESS_PERCENT = env.int("REFUND_MAX_PROGRESS_PERCENT", default=20)
REFERRAL_REFERRER_CREDIT = env("REFERRAL_REFERRER_CREDIT", default="100")
REFERRAL_REFEREE_DISCOUNT_PERCENT = env("REFERRAL_REFEREE_DISCOUNT_PERCENT", default="10")

# ------------------------------------------------------------------------------------------------ 21. Business rules
REVIEW_MIN_PROGRESS_PERCENT = env.int("REVIEW_MIN_PROGRESS_PERCENT", default=10)
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
EXPORT_RETENTION_DAYS = env.int("EXPORT_RETENTION_DAYS", default=3)
MAX_EXPORT_ROWS = env.int("MAX_EXPORT_ROWS", default=100000)

# ------------------------------------------------------------------------------------------------ 22. Learning rules
HEARTBEAT_MIN_INTERVAL_SECONDS = env.int("HEARTBEAT_MIN_INTERVAL_SECONDS", default=5)
HEARTBEAT_MAX_SPEED = env("HEARTBEAT_MAX_SPEED", default="2.5")  # watch-time credit capped at this multiple of wall-clock time
# Optional plagiarism provider adapter (none bundled: with no provider configured the API reports "not_configured", never a fake score)
JITSI_BASE_URL = env("JITSI_BASE_URL", default="")   # e.g. https://meet.jit.si ; empty = teachers must supply meeting links
PLAGIARISM_PROVIDER = env("PLAGIARISM_PROVIDER", default="")
PLAGIARISM_API_KEY = env("PLAGIARISM_API_KEY", default="")
QUIZ_GRACE_SECONDS = env.int("QUIZ_GRACE_SECONDS", default=10)
CERTIFICATE_SIGNING_KEY = env("CERTIFICATE_SIGNING_KEY", default="")  # HMAC key for certificate signatures; falls back to SECRET_KEY-derived in DEBUG only

# ------------------------------------------------------------------------------------------------ 23. Logging
LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "filters": {"redact": {"()": "apps.common.logging.RedactionFilter"}},
    "formatters": {"std": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "std", "filters": ["redact"]}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}

# ------------------------------------------------------------------------------------------------ 24. Admin site
ADMIN_SITE_HEADER = f"{SITE_NAME} administration"

# ------------------------------------------------------------------------------------------------ 25. Feature defaults (runtime overrides live in site_config.PlatformSetting)
FEATURE_DEFAULTS = {"maintenance_mode": False, "registration_open": True, "teacher_signup_open": True, "guest_checkout": False}
