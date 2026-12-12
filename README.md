# LMS Backend (Django 6.1 + DRF)

Production-grade LMS API: auth/RBAC, catalog, Razorpay commerce, enrollments & progress, assessments, certificates,
engagement (notifications, messaging, live classes, support), teacher payouts, CMS, reports, site config.

## Run locally
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# PostgreSQL 16 and Redis must be running; create DB/user matching DB_* env vars
export DB_NAME=lms DB_USER=lms DB_PASSWORD=... REDIS_URL=redis://127.0.0.1:6379/0
python manage.py migrate
python manage.py createsuperuser  # then enable MFA (required for super_admin)
python manage.py runserver
celery -A config worker -l info   # background tasks (emails, invoices, exports, payouts)
celery -A config beat -l info     # schedules (announcements, earnings release, reports)
```
API docs: `/api/schema/` (OpenAPI) and Swagger UI via drf-spectacular. Tests: `pytest`.

## Environment variables (secrets are env-only, never stored in DB)
Core: `DJANGO_SECRET_KEY`, `DEBUG`, `ADMIN_URL`, `BACKEND_URL`, `FRONTEND_URL`, `TIME_ZONE`.
Data: `DB_HOST/PORT/NAME/USER/PASSWORD`, `REDIS_URL`, `CELERY_BROKER_URL`.
Payments (Razorpay only): `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`.
Security: `FIELD_ENCRYPTION_KEY`, `CERTIFICATE_SIGNING_KEY`, `CAPTCHA_PROVIDER/SECRET`.
Business: `GST_RATE_PERCENT`, `TDS_PERCENT`, `MIN_PAYOUT_AMOUNT`, `DEFAULT_COMMISSION_PERCENT`, `INVOICE_PREFIX`, `COMPANY_NAME/ADDRESS/GSTIN/STATE`, referral values.
Mail/SMS/push: `EMAIL_*`, `DEFAULT_FROM_EMAIL`, `SMS_*`, `WHATSAPP_FROM`, `PUSH_PROVIDER`.
Other: `JITSI_BASE_URL`, `PLAGIARISM_*`, `VIDEO_TRANSCODER_URL`, `MEDIA_ROOT`, `PRIVATE_MEDIA_ROOT`, rate limits `RL_*`.
All variables with defaults are in `config/settings.py` (single file, 25 numbered sections).

## Conventions
Error envelope `{"success":false,"error":{"code","message","details"}}`; money is `Decimal` and serialized as strings;
prices are always computed server-side; payment/enrollment/payout flows are idempotent; private files are served only via
signed, per-user media URLs.

See `docs/SECURITY_PERFORMANCE.md` and `docs/FEATURE_MATRIX.md`.
