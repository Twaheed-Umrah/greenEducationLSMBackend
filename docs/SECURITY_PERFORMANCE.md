# Security & Performance Review

## Security controls (implemented and tested)
- Auth: Argon2 hashing, short-lived JWT access tokens, refresh rotation tracked per `UserSession`, forced logout, TOTP MFA (mandatory for super_admin), OTP/login/password-reset throttles.
- RBAC: permission codes per resource; admin cannot touch role/secret/delete-user powers; rank hierarchy prevents lower roles acting on higher ones.
- Impersonation: super_admin only, read-only for sensitive paths (password, email/mobile, 2FA, checkout, refund, payouts, documents).
- Payments: server-side pricing, Razorpay signature + webhook HMAC verification, idempotent order/payment/enrollment, ledger append-only, refund clawbacks netted into payouts.
- Files: private storage; downloads via signed per-user URLs with entitlement checks (invoice resolver added in final audit).
- Input: HTML sanitised with nh3; CSV exports guard formula injection; uploads validated for type/size.
- Webhooks (outbound): SSRF guard re-validated at send time, HMAC-signed, secrets shown once. API keys stored hashed.
- Secrets only via env vars; settings API exposes non-secret values only; logs never include passwords/OTP/tokens.
- Maintenance mode, scoped rate limits (`RL_*`), audit log on admin actions.

## Performance
- Redis cache for CMS home, admin KPIs (60 s), RBAC permission sets (versioned invalidation).
- Row locks (`select_for_update`) on payouts, enrollments, payments; `skip_locked` for scheduled sends.
- Heavy work (invoice PDFs, exports, notifications, report mail) runs in Celery.
- Report parameter caps (max 366 days, bounded limits); bulk import capped at 1000 rows.

## Known limits
- Query counts were checked on hot paths but no load test was run.
- Django 6.1 `EMAIL_*` settings emit deprecation warnings (valid until 2028; MAILERS not migrated).
