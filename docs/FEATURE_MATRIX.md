# Feature Traceability (honest status)

| Area | Status |
|---|---|
| Accounts, OTP, MFA, sessions, deletion | Complete, tested |
| RBAC & admin user/teacher management, impersonation, bulk import | Complete, tested |
| Catalog, lessons, media (signed, range requests) | Complete, tested |
| Commerce: cart, coupons, GST, Razorpay checkout, webhooks, refunds, invoices | Complete, tested |
| Enrollments, progress, admin enrollment actions | Complete, tested |
| Assessments: quizzes, assignments, grading | Complete; coding questions manual-graded only |
| Certificates (verify, download) | Complete, tested |
| Engagement: notifications, messaging, announcements, broadcasts, live classes (Jitsi, ICS), support tickets, gamification | Complete, tested |
| Teacher payouts, TDS, clawbacks, ledger check | Complete, tested |
| CMS (banners, pages, FAQ, blog, menus, contact, newsletter) | Complete, tested |
| Reports (23), scheduled reports, async exports, dashboards | Complete, tested |
| Site config, webhooks, API keys, audit log, system health | Complete, tested |

## Partial / not implemented
- Plagiarism: provider hook only; no bundled provider.
- Coding questions: no auto-grader.
- Teacher quiz-preview endpoint; duplicate-question detection on import.
- Backup/restore controls (DevOps excluded by scope).
- Outbound webhook events limited to `enrollment.created`, `certificate.issued`, `webhook.test`.
- API keys verifiable only via `integrations/ping/`.
- `EMAIL_*` → `MAILERS` migration not done.
- Not independently re-verified: teacher-to-course assignment by admin; commerce extras (gifting, buy-now, cart quantity update) not built.
- `engagement/notifications.py`, `gamification.py`, `providers.py` not deeply bug-reviewed.
- Certification-kind quizzes do not count toward course completion rules (possibly intentional).
