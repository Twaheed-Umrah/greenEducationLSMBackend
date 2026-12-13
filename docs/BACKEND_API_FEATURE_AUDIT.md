# Backend API and Feature Audit

## Executive summary

This is a Django 6.1 / Django REST Framework backend organized as 13 first-party apps and mounted under `/api/v1/`. Static inspection counted **379 URL declarations across 15 app URL modules**. These are route patterns, not 379 independently counted HTTP method operations: one route can support several methods, and a route declaration does not prove that the operation was executed successfully.

The backend has broad coverage for accounts, teacher/course authoring, course delivery, commerce, enrollment, assessment, certificates, engagement, payouts, CMS, reporting, RBAC, and platform configuration. Its documented feature matrix marks most areas complete, but some integrations are intentionally partial and several capabilities requested in the frontend brief do not have backend models/routes.

**Runtime verification remains incomplete.** The checked-in Python 3.15 virtual environment fails while importing Django (`ModuleNotFoundError: No module named 'django.utils'`). A separate Python 3.12 environment collected 22 CMS tests, but no test bodies were executed because no isolated test database is configured. The source tree contains 353 test functions; the other tests were not collected or run. No live database, Redis, payment gateway, email delivery, or API server workflow was verified. The exact route-to-view registry is included below for follow-up.

## Scope and evidence

Inspected the backend's URL modules, API URL mounts, app models/views/serializers/services, settings, README, feature matrix, security/performance notes, and test files. The audit did not read or reproduce secrets from `.env`.

The route inventory is source-derived. Behavioral descriptions below explain the apparent intended workflow based on view/service names, docstrings, serializers, and tests; they are not claims of successful production execution. Refer to the source files and test suites for exact request schemas and permission checks.

The frontend call-site comparison, likely wiring gaps, confirmed request issues, and route-pattern candidates are documented separately in [FRONTEND_API_COVERAGE_GAPS.md](./FRONTEND_API_COVERAGE_GAPS.md).

The current verified contract subset is in [API_REQUEST_RESPONSE_CONTRACT.md](./API_REQUEST_RESPONSE_CONTRACT.md), test outcomes are in [LMS_TEST_RESULTS.md](./LMS_TEST_RESULTS.md), and the consolidated in-progress status is in [COMPLETE_LMS_TECHNICAL_AUDIT.md](./COMPLETE_LMS_TECHNICAL_AUDIT.md).

## Django admin and OpenAPI coverage

- Django admin is mounted at the configurable `ADMIN_URL` (default `django-admin/`).
- This Django site is separate from the Next.js `/admin` dashboard. It requires a Django staff login; if the route returns 404, check the configured `ADMIN_URL` and `ADMIN_IP_ALLOWLIST`.
- Runtime model-registry inspection found **118/118 concrete first-party models registered**. A superuser permission probe found view/add/change/delete access for all registered first-party models except `AuditLog`, which is intentionally immutable/read-only. `ApiKey.key_hash` is excluded from its admin form.
- `manage.py check --tag admin` passes. These checks do not prove access to a particular deployed account or database.
- A Django application role named `super_admin` is not automatically a Django `is_superuser`. `create_superuser()` sets both `is_staff` and `is_superuser`; API-created staff-role accounts are only marked `is_staff`, and do not receive unrestricted Django model permissions. This separation is intentional; do not elevate every application `super_admin` role into a Django superuser.
- OpenAPI generation produced **377 URL shapes and 520 HTTP method operations**. The signed private-media route and Razorpay server-to-server webhook are explicitly excluded with `schema = None`: media is a signed binary download that is linked from API responses, while Razorpay posts a raw-body HMAC-signed server-to-server event. These exclusions are intentional, not missing frontend API wiring. Schema output is static documentation, not evidence that operations work at runtime.

## Architecture

| Concern | Implementation found |
|---|---|
| Framework | Django 6.1, Django REST Framework, `drf-spectacular` OpenAPI |
| Domain apps | `accounts`, `rbac`, `site_config`, `catalog`, `enrollments`, `assessments`, `certificates`, `engagement`, `commerce`, `payouts`, `cms`, `reports`, `common` |
| Identity | Custom `accounts.User`; roles include student, teacher, sub-admin, support, admin, super-admin |
| Database/cache | PostgreSQL, Redis cache, Redis/Celery task broker per configuration and README |
| Async work | Celery tasks and beat schedule for payment reconciliation, invoices, reminders, reports, exports, payouts, OTP/deletion cleanup |
| Media | Public media for course thumbnails/CMS assets; private media for lesson content, invoices, exports, and protected uploads using signed links |
| API conventions | JSON REST API, standard pagination, filter/search/ordering backends, custom error envelope, decimal currency values serialized as strings |
| API documentation | `/api/schema/` and `/api/docs/`; documented public in DEBUG and staff-only outside DEBUG |
| Persistence/migrations | 19 migration files found across apps; no seed management command found |

Primary source entry points: `config/api_urls.py`, `config/urls.py`, and `config/settings.py`.

## Route counts

| URL module | Declarations |
|---|---:|
| `accounts/urls.py` | 34 |
| `accounts/urls_admin.py` | 28 |
| `assessments/urls.py` | 60 |
| `catalog/urls.py` | 51 |
| `certificates/urls.py` | 11 |
| `cms/urls.py` | 34 |
| `commerce/urls.py` | 28 |
| `common/urls.py` | 1 |
| `engagement/urls.py` | 42 |
| `engagement/urls_learner.py` | 25 |
| `enrollments/urls.py` | 19 |
| `payouts/urls.py` | 13 |
| `rbac/urls.py` | 5 |
| `reports/urls.py` | 14 |
| `site_config/urls.py` | 14 |
| **Total** | **379** |

All entries in the inventory are relative to `/api/v1/`, except Django admin and OpenAPI endpoints described separately.

## Feature areas and end-to-end workflows

### 1. Registration, identity, and account security

**Models:** User, Profile, OTPCode, UserSession, TwoFactor, ConsentRecord, AccountDeletionRequest, ImpersonationSession, TeacherProfile, TeacherDocument, TeacherInvitation.

**Workflow:** A student registers, verifies email using a single-use expiring code, then logs in to receive a short-lived access JWT and rotating refresh token tied to a server-side session. Authenticated requests validate account state and session validity. Users can update profile/avatar/contact details, manage sessions and login history, enroll TOTP MFA, export their personal data, and request delayed account deletion or cancel it. Password reset/change, OTP login, logout-all, contact verification and teacher invitation acceptance have dedicated routes.

**Admin workflow:** Staff with the relevant permission can search/filter/export/import users, block/deactivate/verify/reset-password/force-logout accounts, inspect activity/orders, and process deletion requests. Support impersonation is a separate audited flow with sensitive paths restricted. Teacher applications/documents/invitations have a review/approval lifecycle and commission controls.

### 2. Catalog, curriculum authoring, and protected lesson media

**Models:** Category, Tag, Course, CourseVersion, CourseFAQ, CourseStaff, RegionalPrice, Section, Lesson, LessonResource, Subtitle, Review, CompletionSurvey, Wishlist, Bundle.

**Public workflow:** Visitors search/filter/sort published courses, fetch course details and curriculum outline, use free lesson previews, compare courses, browse categories/bundles, see public reviews, and manage wishlist when authenticated. Public endpoints filter to published/non-deleted courses.

**Teacher workflow:** Approved teachers create/update course metadata, upload thumbnails/promo media, manage sections/lessons/FAQs/resources/subtitles, reorder/move curriculum, set regional prices and course staff, review versions, submit/withdraw courses, or duplicate/archive/unpublish. Teacher permissions are scoped to owned/delegated courses.

**Content access workflow:** Lesson outline is public on course detail; lesson content is delivered through enrollment routes after access checks. Private files use protected media routes and signed user-specific URLs rather than direct public storage.

### 3. Enrollment, learner progress, and course completion

**Models:** Enrollment, EnrollmentEvent, LessonProgress, LearningActivity.

**Workflow:** A confirmed/paid checkout or authorized administrative/teacher action creates enrollment; duplicate enrollment is guarded by service/model rules. Learners list courses, fetch an outline, request lesson content, send video heartbeats, and explicitly complete eligible lessons. Progress, access expiry, completion state, activity, and course completion rules are persisted and reflected in learner dashboards. Teachers can inspect course learners, scores/progress/activity, export lists, send reminders/nudges, enroll eligible learners, and remove learners. Admins can create/bulk-enroll, extend, revoke, or transfer enrollments.

### 4. Cart, checkout, payment, refunds, invoices, wallet/referrals

**Models:** Cart, CartItem, Coupon, CouponUsage, ReferralCode, Referral, CreditLedger, Order, OrderItem, Payment, PaymentAttempt, WebhookEvent, Refund, RefundAttempt, Invoice, InvoiceSequence, LedgerEntry, ReconciliationLog.

**Paid checkout flow:** Cart/promo input → server-generated quote (price, discounts, tax, credits) → order/payment creation → Razorpay payment confirmation/signature verification and/or verified webhook → idempotent fulfillment, enrollment creation, financial ledger entries, and invoice generation. Webhooks are deduplicated and payment state is re-fetched from Razorpay before being applied. Celery reconciliation retries pending payments/refunds/invoices.

**Refund flow:** Learner requests eligible item refund → staff reviews/approves/rejects → Razorpay processing/webhook finalizes → access and earnings/ledger adjustments are applied once. Admin reconciliation surfaces events mismatches. Users can inspect orders, invoices, refunds, and wallet credits.

**Business constraints represented:** server-side prices, unique/idempotent order keys, refund caps, course/order snapshots, coupon usage locking/limits, and append-only financial ledger. Actual gateway execution cannot be confirmed without valid provider configuration.

### 5. Quizzes, question bank, assignments, and grading

**Models:** Question, QuestionOption, Quiz, QuizQuestion, QuizRule, Attempt, AttemptQuestion, AttemptAnswer, Assignment, AssignmentAttachment, RubricCriterion, AssignmentExtension, Submission, SubmissionFile, RubricScore, SubmissionComment, GradeHistory.

**Quiz workflow:** Enrolled learner lists/opens quiz, starts attempt, saves answers and event/palette state, submits, then reads results. Rules cover attempts/time/selection and scoring. Teachers create/import/export/duplicate questions, assemble course quizzes, configure rules, view analytics/attempt exports, and grade/reset attempts. Admins can moderate questions and view/override/reset quizzes/attempts/submissions.

**Assignment workflow:** Teacher creates course assignment, files/attachments/rubric/deadline/extensions; learner uploads a submission and interacts through comments/resubmission; teacher grades individually or in bulk and exports/downloads grading data. Grade history and role-specific visibility are modeled.

**Known limitations:** Coding-question grading is manual, not auto-graded. Plagiarism provider integration is an adapter hook with no bundled provider; API reports `not_configured`/`unsupported_provider` instead of fabricating a score. No teacher quiz-preview endpoint or import duplicate-question detection is documented.

### 6. Certificates

**Models:** CertificateTemplate, Certificate.

Learners list certificates and verify public certificate codes; a certificate may be shared to LinkedIn. Teachers can list their certificates. Admins manage templates, issue/bulk-issue, revoke, and reissue certificates. Issuance is associated with course completion rules; the feature matrix notes that certification-kind quizzes do not count toward course completion rules.

### 7. Messaging, announcements, notification, live classes, learner tools, support

**Models:** NotificationTemplate, Notification, DeliveryLog, DeviceToken, Broadcast, Note, Bookmark, Highlight, LearnerGoal, Discussion, Reply, Upvote, ContentReport, Announcement, Message, LiveClass, Attendance, SupportTicket, TicketReply, TicketAttachment, Badge, UserBadge, PointsLedger, StreakState.

- **Notifications:** list/unread/read, read-all, preferences, device tokens; admins manage templates, broadcasts, preview/send and badges.
- **Announcements:** platform announcements and teacher course announcements, scheduled dispatch and admin management.
- **Messages:** conversations, send, and per-user thread.
- **Live classes:** teacher creates/updates course sessions, manages attendance/recording; students list/join classes and access recordings; calendar link and iCalendar feed. Jitsi base URL is optional; teachers may need to supply meeting links.
- **Learner tools/community:** notes/export, bookmarks, highlights, daily goal; course discussion create/read/reply/upvote/pin/resolve/report/hide/restore and content reports.
- **Support:** student ticket lifecycle with replies/attachments; staff list/stats/detail/assignment.
- **Gamification:** badges, points, leaderboard, streak state.

Push/SMS/WhatsApp delivery depends on optional provider configuration; `PUSH_PROVIDER` is not bundled by default.

### 8. Teacher earnings and payout

**Models:** TeacherEarning, Payout.

Payment fulfillment accrues teacher earnings and a hold period applies. Approved teachers can see balances and earning rows, export statements, request a payout of eligible balance (with net clawbacks, threshold and TDS), and inspect payout statements with bank data masked. Admin roles approve/reject, mark paid/failed, and inspect finance summaries/ledger checks. Payout execution is an administrative recorded process; no bank transfer provider is specified in the route set.

### 9. CMS and public content

**Models:** Banner, FeaturedSection, Testimonial, Partner, StaticPage, SiteFAQ, BlogCategory, BlogPost, Menu, ContactSubmission, NewsletterSubscriber.

Homepage API returns active-window banners, configured course/category sections, active testimonials, and partners. Separate APIs provide published static pages, grouped/searchable FAQs, header/footer menus, blog listing/categories/details, sitemap, contact submission, and double-opt-in newsletter subscribe/confirm/unsubscribe. Staff APIs manage those records and inbox/subscriber exports.

**Not represented in this app:** no student project model/API and no configurable “Why learn with us?” benefit model. No public instructor-directory list endpoint was found; there is a public teacher detail route by slug, but no list/collection route. Those requested homepage sections cannot be supplied by current CMS/catalog endpoints without adding backend support or sourcing from an existing approved data source.

### 10. Reports and analytics

Admin dashboard, report catalog/run/export, scheduled reports and async export-job list/detail are implemented. Teacher dashboard/reports/exports are separate and scoped. The backend feature documentation states 23 reports. Export formats include CSV/XLSX/PDF where specified, with signed/expiring downloads. Report dates/limits are bounded in code/docs; scheduled report recipients must be active staff.

### 11. RBAC, platform configuration, audit and health

**Models:** Permission, Role, UserRole, PlatformSetting, FeatureToggle, WebhookEndpoint, ApiKey, AuditLog, ExportJob, FileAccessLog.

Admin permission/role CRUD and user-role assignment are distinct from broad account admin endpoints. The frontend integration added a permission-protected `GET /admin/users/{id}/roles/` alongside the existing `PUT`, returning current additional role codes before full-replacement assignment. The OpenAPI 520-method count recorded below predates that addition and should be regenerated before being presented as current. Site configuration supports settings/features, maintenance-mode toggles, cache clear, outbound webhook endpoints/secret rotation/test, API keys, integration ping, audit logs/export, and system-health status. Secrets are intended to be encrypted/hashed and not exposed in settings reads; outbound webhook dispatch supports only `webhook.test`, `enrollment.created`, and `certificate.issued`.

## Cross-cutting behavior

- **Authentication and authorization:** default DRF auth is the custom JWT session authentication and default permission is authenticated. Public views opt into anonymous access explicitly. Role/permission checks are performed per view/action; course-scoped teacher access intentionally returns not-found for unauthorized course IDs.
- **Validation:** serializers validate input, choice/range constraints, links, IDs, list limits, dates, and uploads. CMS HTML is sanitized. Error responses use the documented structured envelope.
- **Idempotency/concurrency:** payment/refund/webhook/enrollment/payout paths use unique constraints, row locks, or idempotency checks as appropriate per code/docs.
- **Background jobs:** time-sensitive notifications, reminders, reports, exports, reconciliation and cleanup rely on running Celery worker and beat. HTTP code alone does not ensure these run in deployment.
- **Rate limits:** configured for login/register/OTP/password reset, browsing/search, checkout/payment, uploads, bulk actions, quiz answers/submissions, messaging, webhooks, contact, heartbeat, and sensitive admin actions.
- **Uploads and data privacy:** file validation/size limits, private storage for protected files, signed URLs, masked payout data, and redaction of payment webhook PII are represented in code/docs.

## Gaps, caveats, and deployment checks

1. **No seed content:** there are no management commands under `apps/*/management/commands`; specifically no `seed_lms` command. Course content/media must currently be entered through existing authoring/admin flows.
2. **Homepage data gaps:** no projects endpoint/model, benefits model, or public instructor collection endpoint; a teacher detail-by-slug route exists only.
3. **Partial optional integrations:** no bundled plagiarism vendor, no coding auto-grader, no push provider, no backup/restore controls, and no outbound webhook events beyond the three listed above.
4. **Commerce extras:** gifting fields exist in models, but the project feature matrix says gifting, buy-now, and cart quantity update are not built or not independently re-verified. API-key support is verifiable only through integration ping per the matrix.
5. **No load testing:** the security/performance document says hot-path query counts were checked but no load test was run.
6. **Configuration:** current local `.env` flags inspected without exposing secret values show `DJANGO_DEBUG=False`, `DJANGO_ALLOW_DEV_KEY=False`, `SECURE_SSL_REDIRECT=False`, `SECURE_HSTS_SECONDS=31536000`, and `SERVE_MEDIA=True`. Production must ensure TLS is correctly enforced at the proxy, protected media is not accidentally made public, and actual secrets/provider credentials are set. `settings.py` includes development-oriented fallback values; verify those are impossible to use in production deployment.
7. **Potentially misleading documentation:** `FEATURE_MATRIX.md` calls many areas “complete, tested”; this audit could not reproduce those tests in this environment.
8. **Frontend integration is separate:** counting backend endpoints does not establish that the frontend calls them. This document audits backend surface and data flows, not a complete per-page frontend coverage matrix.

## Verification performed in this audit

| Check | Result |
|---|---|
| URL declaration count via AST | 379 across 15 URL modules |
| OpenAPI methods | 520 operations over 377 URL shapes; 2 routes absent from schema |
| Django admin registry | 118/118 concrete first-party models registered; audit log intentionally read-only |
| Django admin system check | Pass (`manage.py check --tag admin`) |
| Test functions counted statically | 353 |
| Test collection/runtime | Checked-in Python 3.15 `.venv` is broken (`django.utils` missing); isolated Python 3.12 environment collected 22 CMS tests. No database-backed tests were executed. |
| Live API/database integration | Not performed; no API/server workflow was verified |
| Management seed command search | None found |

To establish runtime readiness, repair/recreate the Python environment from `requirements.txt`, run the suite (`pytest`), run Django system checks/migrations against a safe test database, then execute workflow tests against configured PostgreSQL/Redis and provider test credentials. Never use production databases for this verification.

## Complete URL-pattern inventory

Each route below is mounted under `/api/v1/`. The right-hand column is the routed view class; it is a useful navigation index, not a substitute for each view's HTTP methods, serializer, permission, and service implementation.


### `apps/accounts/urls.py` (34 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/auth/register/` | `v.RegisterView.as_view()` |
| `/api/v1/auth/verify-email/` | `v.VerifyEmailView.as_view()` |
| `/api/v1/auth/resend-verification/` | `v.ResendVerificationView.as_view()` |
| `/api/v1/auth/login/` | `v.LoginView.as_view()` |
| `/api/v1/auth/login/otp/request/` | `v.LoginOTPRequestView.as_view()` |
| `/api/v1/auth/login/otp/verify/` | `v.LoginOTPVerifyView.as_view()` |
| `/api/v1/auth/refresh/` | `v.RefreshView.as_view()` |
| `/api/v1/auth/logout/` | `v.LogoutView.as_view()` |
| `/api/v1/auth/logout-all/` | `v.LogoutAllView.as_view()` |
| `/api/v1/auth/mfa/step-up/` | `v.StepUpMFAView.as_view()` |
| `/api/v1/auth/password/forgot/` | `v.ForgotPasswordView.as_view()` |
| `/api/v1/auth/password/reset/` | `v.ResetPasswordView.as_view()` |
| `/api/v1/auth/password/change/` | `v.ChangePasswordView.as_view()` |
| `/api/v1/auth/teacher/accept-invite/` | `v.AcceptInvitationView.as_view()` |
| `/api/v1/me/` | `v.MeView.as_view()` |
| `/api/v1/me/profile/` | `v.ProfileView.as_view()` |
| `/api/v1/me/avatar/` | `v.AvatarView.as_view()` |
| `/api/v1/me/email/change/` | `v.EmailChangeRequestView.as_view()` |
| `/api/v1/me/email/confirm/` | `v.EmailChangeConfirmView.as_view()` |
| `/api/v1/me/mobile/request/` | `v.MobileRequestView.as_view()` |
| `/api/v1/me/mobile/confirm/` | `v.MobileConfirmView.as_view()` |
| `/api/v1/me/2fa/setup/` | `v.TwoFactorSetupView.as_view()` |
| `/api/v1/me/2fa/confirm/` | `v.TwoFactorConfirmView.as_view()` |
| `/api/v1/me/2fa/disable/` | `v.TwoFactorDisableView.as_view()` |
| `/api/v1/me/sessions/` | `v.MySessionsView.as_view()` |
| `/api/v1/me/sessions/<int:pk>/` | `v.MySessionRevokeView.as_view()` |
| `/api/v1/me/login-history/` | `v.MyLoginHistoryView.as_view()` |
| `/api/v1/me/consents/` | `v.MyConsentsView.as_view()` |
| `/api/v1/me/delete/` | `v.DeleteAccountView.as_view()` |
| `/api/v1/me/delete/cancel/` | `v.CancelDeletionView.as_view()` |
| `/api/v1/me/export/` | `v.ExportMyDataView.as_view()` |
| `/api/v1/teacher/profile/` | `v.TeacherProfileView.as_view()` |
| `/api/v1/teacher/documents/` | `v.TeacherDocumentsView.as_view()` |
| `/api/v1/teachers/<slug:slug>/` | `v.PublicTeacherView.as_view()` |


### `apps/accounts/urls_admin.py` (28 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/auth/impersonation/end/` | `V.ImpersonationEndView.as_view()` |
| `/api/v1/admin/users/` | `V.UsersView.as_view()` |
| `/api/v1/admin/users/export/` | `V.UserExportView.as_view()` |
| `/api/v1/admin/users/import/` | `V.UserImportView.as_view()` |
| `/api/v1/admin/users/deletion-requests/` | `V.DeletionQueueView.as_view()` |
| `/api/v1/admin/users/deletion-requests/<int:pk>/process/` | `V.DeletionProcessView.as_view()` |
| `/api/v1/admin/users/deletion-requests/<int:pk>/cancel/` | `V.DeletionCancelView.as_view()` |
| `/api/v1/admin/users/impersonations/` | `V.ImpersonationLogView.as_view()` |
| `/api/v1/admin/users/<int:pk>/` | `V.UserDetailView.as_view()` |
| `/api/v1/admin/users/<int:pk>/block/` | `V.BlockView.as_view()` |
| `/api/v1/admin/users/<int:pk>/unblock/` | `V.UnblockView.as_view()` |
| `/api/v1/admin/users/<int:pk>/deactivate/` | `V.DeactivateView.as_view()` |
| `/api/v1/admin/users/<int:pk>/force-logout/` | `V.ForceLogoutView.as_view()` |
| `/api/v1/admin/users/<int:pk>/reset-password/` | `V.ResetPasswordView.as_view()` |
| `/api/v1/admin/users/<int:pk>/verify/` | `V.VerifyContactView.as_view()` |
| `/api/v1/admin/users/<int:pk>/impersonate/` | `V.ImpersonateView.as_view()` |
| `/api/v1/admin/users/<int:pk>/activity/` | `V.UserActivityView.as_view()` |
| `/api/v1/admin/users/<int:pk>/orders/` | `V.UserOrdersView.as_view()` |
| `/api/v1/admin/teachers/` | `V.TeachersView.as_view()` |
| `/api/v1/admin/teachers/invitations/` | `V.InvitationsView.as_view()` |
| `/api/v1/admin/teachers/invitations/<int:pk>/revoke/` | `V.InvitationRevokeView.as_view()` |
| `/api/v1/admin/teachers/documents/<int:doc_id>/review/` | `V.DocumentReviewView.as_view()` |
| `/api/v1/admin/teachers/<int:pk>/` | `V.TeacherDetailView.as_view()` |
| `/api/v1/admin/teachers/<int:pk>/approve/` | `V.TeacherApproveView.as_view()` |
| `/api/v1/admin/teachers/<int:pk>/reject/` | `V.TeacherRejectView.as_view()` |
| `/api/v1/admin/teachers/<int:pk>/suspend/` | `V.TeacherSuspendView.as_view()` |
| `/api/v1/admin/teachers/<int:pk>/reactivate/` | `V.TeacherReactivateView.as_view()` |
| `/api/v1/admin/teachers/<int:pk>/commission/` | `V.TeacherCommissionView.as_view()` |


### `apps/assessments/urls.py` (60 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/quizzes/` | `S.QuizListView.as_view()` |
| `/api/v1/quizzes/<int:pk>/` | `S.QuizDetailView.as_view()` |
| `/api/v1/quizzes/<int:pk>/attempts/` | `S.QuizAttemptsView.as_view()` |
| `/api/v1/quizzes/<int:pk>/compare/` | `S.QuizCompareView.as_view()` |
| `/api/v1/attempts/<int:pk>/` | `S.AttemptDetailView.as_view()` |
| `/api/v1/attempts/<int:pk>/answers/<int:position>/` | `S.AttemptAnswerView.as_view()` |
| `/api/v1/attempts/<int:pk>/palette/` | `S.AttemptPaletteView.as_view()` |
| `/api/v1/attempts/<int:pk>/events/` | `S.AttemptEventView.as_view()` |
| `/api/v1/attempts/<int:pk>/submit/` | `S.AttemptSubmitView.as_view()` |
| `/api/v1/attempts/<int:pk>/result/` | `S.AttemptResultView.as_view()` |
| `/api/v1/assignments/` | `S.AssignmentListView.as_view()` |
| `/api/v1/assignments/<int:pk>/` | `S.AssignmentDetailView.as_view()` |
| `/api/v1/assignments/<int:pk>/submissions/` | `S.AssignmentSubmissionsView.as_view()` |
| `/api/v1/assignments/<int:pk>/submissions/<int:submission_id>/` | `S.SubmissionEditView.as_view()` |
| `/api/v1/submissions/<int:submission_id>/comments/` | `S.SubmissionCommentsView.as_view()` |
| `/api/v1/teacher/questions/` | `T.TeacherQuestionListCreateView.as_view()` |
| `/api/v1/teacher/questions/import/` | `T.TeacherQuestionImportView.as_view()` |
| `/api/v1/teacher/questions/export/` | `T.TeacherQuestionExportView.as_view()` |
| `/api/v1/teacher/questions/template/` | `T.TeacherQuestionTemplateView.as_view()` |
| `/api/v1/teacher/questions/<int:pk>/` | `T.TeacherQuestionDetailView.as_view()` |
| `/api/v1/teacher/questions/<int:pk>/duplicate/` | `T.TeacherQuestionDuplicateView.as_view()` |
| `/api/v1/teacher/questions/<int:pk>/media/` | `T.TeacherQuestionMediaView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/quizzes/` | `T.TeacherCourseQuizListCreateView.as_view()` |
| `/api/v1/teacher/quizzes/<int:pk>/` | `T.TeacherQuizDetailView.as_view()` |
| `/api/v1/teacher/quizzes/<int:pk>/questions/` | `T.TeacherQuizQuestionsView.as_view()` |
| `/api/v1/teacher/quizzes/<int:pk>/rules/` | `T.TeacherQuizRulesView.as_view()` |
| `/api/v1/teacher/quizzes/<int:pk>/actions/<str:action>/` | `T.TeacherQuizActionView.as_view()` |
| `/api/v1/teacher/quizzes/<int:pk>/analytics/` | `T.TeacherQuizAnalyticsView.as_view()` |
| `/api/v1/teacher/quizzes/<int:pk>/attempts/` | `T.TeacherQuizAttemptsView.as_view()` |
| `/api/v1/teacher/quizzes/<int:pk>/attempts/export/` | `T.TeacherQuizAttemptsExportView.as_view()` |
| `/api/v1/teacher/grading-queue/` | `T.TeacherGradingQueueView.as_view()` |
| `/api/v1/teacher/attempts/<int:pk>/` | `T.TeacherAttemptDetailView.as_view()` |
| `/api/v1/teacher/attempts/<int:pk>/grade/` | `T.TeacherAttemptGradeView.as_view()` |
| `/api/v1/teacher/attempts/<int:pk>/reset/` | `T.TeacherAttemptResetView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/assignments/` | `T.TeacherCourseAssignmentListCreateView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/` | `T.TeacherAssignmentDetailView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/actions/<str:action>/` | `T.TeacherAssignmentActionView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/attachments/` | `T.TeacherAssignmentAttachmentView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/attachments/<int:attachment_id>/` | `T.TeacherAssignmentAttachmentDeleteView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/rubric/` | `T.TeacherAssignmentRubricView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/submissions/` | `T.TeacherAssignmentSubmissionsView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/bulk-grade/` | `T.TeacherAssignmentBulkGradeView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/extensions/` | `T.TeacherAssignmentExtensionsView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/download-zip/` | `T.TeacherAssignmentZipView.as_view()` |
| `/api/v1/teacher/assignments/<int:pk>/grades-export/` | `T.TeacherAssignmentGradesExportView.as_view()` |
| `/api/v1/teacher/submissions/<int:pk>/` | `T.TeacherSubmissionDetailView.as_view()` |
| `/api/v1/teacher/submissions/<int:pk>/grade/` | `T.TeacherSubmissionGradeView.as_view()` |
| `/api/v1/teacher/submissions/<int:pk>/resubmission/` | `T.TeacherSubmissionResubmitView.as_view()` |
| `/api/v1/teacher/submissions/<int:pk>/comments/` | `T.TeacherSubmissionCommentsView.as_view()` |
| `/api/v1/teacher/submissions/<int:pk>/plagiarism/` | `T.TeacherSubmissionPlagiarismView.as_view()` |
| `/api/v1/admin/questions/` | `A.AdminQuestionListView.as_view()` |
| `/api/v1/admin/questions/<int:pk>/moderate/` | `A.AdminQuestionModerateView.as_view()` |
| `/api/v1/admin/quizzes/` | `A.AdminQuizListView.as_view()` |
| `/api/v1/admin/assignments/` | `A.AdminAssignmentListView.as_view()` |
| `/api/v1/admin/attempts/` | `A.AdminAttemptListView.as_view()` |
| `/api/v1/admin/attempts/<int:pk>/` | `A.AdminAttemptDetailView.as_view()` |
| `/api/v1/admin/attempts/<int:pk>/reset/` | `A.AdminAttemptResetView.as_view()` |
| `/api/v1/admin/attempts/<int:pk>/grade/` | `A.AdminAttemptGradeOverrideView.as_view()` |
| `/api/v1/admin/submissions/` | `A.AdminSubmissionListView.as_view()` |
| `/api/v1/admin/submissions/<int:pk>/grade/` | `A.AdminSubmissionGradeOverrideView.as_view()` |


### `apps/catalog/urls.py` (51 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/courses/` | `P.CourseListView.as_view()` |
| `/api/v1/courses/collections/<str:name>/` | `P.CourseCollectionView.as_view()` |
| `/api/v1/courses/suggest/` | `P.CourseSuggestView.as_view()` |
| `/api/v1/courses/compare/` | `P.CourseCompareView.as_view()` |
| `/api/v1/courses/<slug:slug>/` | `P.CourseDetailView.as_view()` |
| `/api/v1/courses/<slug:slug>/preview/<int:lesson_id>/` | `P.FreePreviewLessonView.as_view()` |
| `/api/v1/courses/<slug:slug>/reviews/` | `P.CourseReviewsView.as_view()` |
| `/api/v1/courses/<slug:slug>/my-review/` | `P.MyReviewView.as_view()` |
| `/api/v1/categories/` | `P.CategoryTreeView.as_view()` |
| `/api/v1/bundles/` | `P.BundleListView.as_view()` |
| `/api/v1/bundles/<slug:slug>/` | `P.BundleDetailView.as_view()` |
| `/api/v1/wishlist/` | `P.WishlistView.as_view()` |
| `/api/v1/wishlist/<int:course_id>/` | `P.WishlistToggleView.as_view()` |
| `/api/v1/media/secure/<str:token>/` | `SecureMediaView.as_view()` |
| `/api/v1/teacher/courses/` | `T.TeacherCourseListCreateView.as_view()` |
| `/api/v1/teacher/courses/<int:pk>/` | `T.TeacherCourseDetailView.as_view()` |
| `/api/v1/teacher/courses/<int:pk>/actions/<str:action>/` | `T.TeacherCourseActionView.as_view()` |
| `/api/v1/teacher/courses/<int:pk>/media/` | `T.TeacherCourseMediaView.as_view()` |
| `/api/v1/teacher/courses/<int:pk>/versions/` | `T.TeacherCourseVersionsView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/sections/` | `T.TeacherSectionListCreateView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/sections/reorder/` | `T.TeacherSectionReorderView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/faqs/` | `T.TeacherFAQView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/regional-prices/` | `T.TeacherRegionalPriceView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/regional-prices/<str:country>/` | `T.TeacherRegionalPriceDeleteView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/staff/` | `T.TeacherCourseStaffView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/staff/<int:pk>/` | `T.TeacherCourseStaffDeleteView.as_view()` |
| `/api/v1/teacher/faqs/<int:pk>/` | `T.TeacherFAQDetailView.as_view()` |
| `/api/v1/teacher/sections/<int:pk>/` | `T.TeacherSectionDetailView.as_view()` |
| `/api/v1/teacher/sections/<int:section_id>/lessons/` | `T.TeacherSectionLessonsView.as_view()` |
| `/api/v1/teacher/sections/<int:section_id>/lessons/reorder/` | `T.TeacherLessonReorderView.as_view()` |
| `/api/v1/teacher/lessons/` | `T.TeacherLessonCreateView.as_view()` |
| `/api/v1/teacher/lessons/<int:pk>/` | `T.TeacherLessonDetailView.as_view()` |
| `/api/v1/teacher/lessons/<int:pk>/move/` | `T.TeacherLessonMoveView.as_view()` |
| `/api/v1/teacher/lessons/<int:pk>/upload/` | `T.TeacherLessonUploadView.as_view()` |
| `/api/v1/teacher/lessons/<int:pk>/resources/<int:resource_id>/` | `T.TeacherLessonResourceDeleteView.as_view()` |
| `/api/v1/teacher/reviews/` | `T.TeacherReviewListView.as_view()` |
| `/api/v1/teacher/reviews/<int:pk>/reply/` | `T.TeacherReviewReplyView.as_view()` |
| `/api/v1/admin/courses/` | `A.AdminCourseListView.as_view()` |
| `/api/v1/admin/courses/create/` | `A.AdminCourseCreateView.as_view()` |
| `/api/v1/admin/courses/<int:pk>/` | `A.AdminCourseDetailView.as_view()` |
| `/api/v1/admin/courses/<int:pk>/review/` | `A.AdminCourseReviewView.as_view()` |
| `/api/v1/admin/courses/<int:pk>/flags/` | `A.AdminCourseFlagsView.as_view()` |
| `/api/v1/admin/courses/<int:pk>/actions/<str:action>/` | `A.AdminCourseActionView.as_view()` |
| `/api/v1/admin/categories/` | `A.AdminCategoryListCreateView.as_view()` |
| `/api/v1/admin/categories/<int:pk>/` | `A.AdminCategoryDetailView.as_view()` |
| `/api/v1/admin/tags/` | `A.AdminTagListCreateView.as_view()` |
| `/api/v1/admin/tags/<int:pk>/` | `A.AdminTagDeleteView.as_view()` |
| `/api/v1/admin/bundles/` | `A.AdminBundleListCreateView.as_view()` |
| `/api/v1/admin/bundles/<int:pk>/` | `A.AdminBundleDetailView.as_view()` |
| `/api/v1/admin/reviews/` | `A.AdminReviewListView.as_view()` |
| `/api/v1/admin/reviews/<int:pk>/moderate/` | `A.AdminReviewModerateView.as_view()` |


### `apps/certificates/urls.py` (11 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/certificates/` | `v.MyCertificatesView.as_view()` |
| `/api/v1/certificates/<int:pk>/linkedin/` | `v.CertificateLinkedInView.as_view()` |
| `/api/v1/certificates/verify/<str:code>/` | `v.VerifyCertificateView.as_view()` |
| `/api/v1/teacher/certificates/` | `v.TeacherCertificatesView.as_view()` |
| `/api/v1/admin/certificates/` | `v.AdminCertificateListView.as_view()` |
| `/api/v1/admin/certificates/issue/` | `v.AdminCertificateIssueView.as_view()` |
| `/api/v1/admin/certificates/bulk-issue/` | `v.AdminCertificateBulkIssueView.as_view()` |
| `/api/v1/admin/certificates/<int:pk>/revoke/` | `v.AdminCertificateRevokeView.as_view()` |
| `/api/v1/admin/certificates/<int:pk>/reissue/` | `v.AdminCertificateReissueView.as_view()` |
| `/api/v1/admin/certificate-templates/` | `v.AdminTemplateListCreateView.as_view()` |
| `/api/v1/admin/certificate-templates/<int:pk>/` | `v.AdminTemplateDetailView.as_view()` |


### `apps/cms/urls.py` (34 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/cms/home/` | `P.HomeView.as_view()` |
| `/api/v1/cms/pages/` | `P.PageListView.as_view()` |
| `/api/v1/cms/pages/<slug:slug>/` | `P.PageDetailView.as_view()` |
| `/api/v1/cms/faqs/` | `P.FAQListView.as_view()` |
| `/api/v1/cms/menus/` | `P.MenuView.as_view()` |
| `/api/v1/cms/sitemap/` | `P.SitemapView.as_view()` |
| `/api/v1/cms/contact/` | `P.ContactView.as_view()` |
| `/api/v1/cms/newsletter/subscribe/` | `P.NewsletterSubscribeView.as_view()` |
| `/api/v1/cms/newsletter/confirm/` | `P.NewsletterConfirmView.as_view()` |
| `/api/v1/cms/newsletter/unsubscribe/` | `P.NewsletterUnsubscribeView.as_view()` |
| `/api/v1/blog/` | `P.BlogListView.as_view()` |
| `/api/v1/blog/categories/` | `P.BlogCategoriesView.as_view()` |
| `/api/v1/blog/<slug:slug>/` | `P.BlogDetailView.as_view()` |
| `/api/v1/admin/cms/menus/` | `A.MenuAdminView.as_view()` |
| `/api/v1/admin/cms/contact/` | `A.ContactInboxView.as_view()` |
| `/api/v1/admin/cms/contact/<int:pk>/` | `A.ContactDetailView.as_view()` |
| `/api/v1/admin/cms/subscribers/` | `A.SubscribersView.as_view()` |
| `/api/v1/admin/cms/subscribers/export/` | `A.SubscribersExportView.as_view()` |
| `/api/v1/admin/cms/banners/` | `A.BannerList.as_view()` |
| `/api/v1/admin/cms/banners/<int:pk>/` | `A.BannerDetail.as_view()` |
| `/api/v1/admin/cms/testimonials/` | `A.TestimonialList.as_view()` |
| `/api/v1/admin/cms/testimonials/<int:pk>/` | `A.TestimonialDetail.as_view()` |
| `/api/v1/admin/cms/partners/` | `A.PartnerList.as_view()` |
| `/api/v1/admin/cms/partners/<int:pk>/` | `A.PartnerDetail.as_view()` |
| `/api/v1/admin/cms/sections/` | `A.SectionList.as_view()` |
| `/api/v1/admin/cms/sections/<int:pk>/` | `A.SectionDetail.as_view()` |
| `/api/v1/admin/cms/pages/` | `A.PageList.as_view()` |
| `/api/v1/admin/cms/pages/<int:pk>/` | `A.PageDetail.as_view()` |
| `/api/v1/admin/cms/faqs/` | `A.FAQList.as_view()` |
| `/api/v1/admin/cms/faqs/<int:pk>/` | `A.FAQDetail.as_view()` |
| `/api/v1/admin/cms/blog/posts/` | `A.PostList.as_view()` |
| `/api/v1/admin/cms/blog/posts/<int:pk>/` | `A.PostDetail.as_view()` |
| `/api/v1/admin/cms/blog/categories/` | `A.BlogCatList.as_view()` |
| `/api/v1/admin/cms/blog/categories/<int:pk>/` | `A.BlogCatDetail.as_view()` |


### `apps/commerce/urls.py` (28 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/cart/` | `v.CartView.as_view()` |
| `/api/v1/cart/items/<int:pk>/` | `v.CartItemDeleteView.as_view()` |
| `/api/v1/cart/promo/` | `v.CartPromoView.as_view()` |
| `/api/v1/checkout/quote/` | `v.CheckoutQuoteView.as_view()` |
| `/api/v1/checkout/orders/` | `v.CreateOrderView.as_view()` |
| `/api/v1/checkout/verify/` | `v.VerifyPaymentView.as_view()` |
| `/api/v1/checkout/orders/<int:pk>/cancel/` | `v.CancelOrderView.as_view()` |
| `/api/v1/webhooks/razorpay/` | `v.RazorpayWebhookView.as_view()` |
| `/api/v1/orders/` | `v.MyOrdersView.as_view()` |
| `/api/v1/orders/<int:pk>/` | `v.MyOrderDetailView.as_view()` |
| `/api/v1/orders/<int:pk>/invoice/` | `v.InvoiceLinkView.as_view()` |
| `/api/v1/orders/items/<int:item_id>/refund/` | `v.RequestRefundView.as_view()` |
| `/api/v1/refunds/` | `v.MyRefundsView.as_view()` |
| `/api/v1/me/wallet/` | `v.MyWalletView.as_view()` |
| `/api/v1/admin/orders/` | `v.AdminOrderListView.as_view()` |
| `/api/v1/admin/orders/<int:pk>/` | `v.AdminOrderDetailView.as_view()` |
| `/api/v1/admin/payments/` | `v.AdminPaymentListView.as_view()` |
| `/api/v1/admin/refunds/` | `v.AdminRefundListView.as_view()` |
| `/api/v1/admin/refunds/create/` | `v.AdminRefundCreateView.as_view()` |
| `/api/v1/admin/refunds/<int:pk>/approve/` | `v.AdminRefundApproveView.as_view()` |
| `/api/v1/admin/refunds/<int:pk>/reject/` | `v.AdminRefundRejectView.as_view()` |
| `/api/v1/admin/coupons/` | `v.AdminCouponListCreateView.as_view()` |
| `/api/v1/admin/coupons/<int:pk>/` | `v.AdminCouponDetailView.as_view()` |
| `/api/v1/admin/ledger/` | `v.AdminLedgerListView.as_view()` |
| `/api/v1/admin/webhook-events/` | `v.AdminWebhookEventListView.as_view()` |
| `/api/v1/admin/webhook-events/<int:pk>/retry/` | `v.AdminWebhookRetryView.as_view()` |
| `/api/v1/admin/reconciliation/` | `v.AdminReconciliationListView.as_view()` |
| `/api/v1/admin/reconciliation/run/` | `v.AdminReconcileNowView.as_view()` |


### `apps/common/urls.py` (1 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/health/` | `HealthView.as_view()` |


### `apps/engagement/urls.py` (42 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/notifications/` | `V.NotificationListView.as_view()` |
| `/api/v1/notifications/unread-count/` | `V.UnreadCountView.as_view()` |
| `/api/v1/notifications/read-all/` | `V.NotificationReadAllView.as_view()` |
| `/api/v1/notifications/<int:pk>/read/` | `V.NotificationReadView.as_view()` |
| `/api/v1/notifications/preferences/` | `V.PreferencesView.as_view()` |
| `/api/v1/notifications/devices/` | `V.DeviceListView.as_view()` |
| `/api/v1/notifications/devices/<int:pk>/` | `V.DeviceDeleteView.as_view()` |
| `/api/v1/announcements/` | `V.PlatformAnnouncementsView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/announcements/` | `V.TeacherAnnouncementsView.as_view()` |
| `/api/v1/teacher/announcements/<int:pk>/` | `V.TeacherAnnouncementDetailView.as_view()` |
| `/api/v1/messages/` | `V.ConversationsView.as_view()` |
| `/api/v1/messages/send/` | `V.SendMessageView.as_view()` |
| `/api/v1/messages/with/<int:user_id>/` | `V.ThreadView.as_view()` |
| `/api/v1/student/badges/` | `V.BadgesView.as_view()` |
| `/api/v1/student/points/` | `V.PointsView.as_view()` |
| `/api/v1/leaderboard/` | `V.LeaderboardView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/live-classes/` | `L.TeacherLiveClassesView.as_view()` |
| `/api/v1/teacher/live-classes/<int:pk>/` | `L.TeacherLiveClassDetailView.as_view()` |
| `/api/v1/teacher/live-classes/<int:pk>/attendance/` | `L.TeacherAttendanceView.as_view()` |
| `/api/v1/teacher/live-classes/<int:pk>/recording/` | `L.TeacherRecordingView.as_view()` |
| `/api/v1/student/live-classes/` | `L.StudentLiveClassesView.as_view()` |
| `/api/v1/live-classes/<int:pk>/join/` | `L.JoinLiveClassView.as_view()` |
| `/api/v1/live-classes/<int:pk>/recording/` | `L.LiveClassRecordingView.as_view()` |
| `/api/v1/student/calendar/link/` | `L.CalendarLinkView.as_view()` |
| `/api/v1/calendar/<str:token>.ics` | `L.CalendarFeedView.as_view()` |
| `/api/v1/support/tickets/` | `S.MyTicketsView.as_view()` |
| `/api/v1/support/tickets/<int:pk>/` | `S.MyTicketDetailView.as_view()` |
| `/api/v1/admin/support/tickets/` | `S.StaffTicketsView.as_view()` |
| `/api/v1/admin/support/tickets/stats/` | `S.StaffTicketStatsView.as_view()` |
| `/api/v1/admin/support/tickets/<int:pk>/` | `S.StaffTicketDetailView.as_view()` |
| `/api/v1/admin/support/tickets/<int:pk>/assign/` | `S.StaffTicketAssignView.as_view()` |
| `/api/v1/admin/announcements/` | `A.AdminAnnouncementsView.as_view()` |
| `/api/v1/admin/announcements/<int:pk>/` | `A.AdminAnnouncementDetailView.as_view()` |
| `/api/v1/admin/broadcasts/` | `A.BroadcastListView.as_view()` |
| `/api/v1/admin/broadcasts/preview/` | `A.BroadcastPreviewView.as_view()` |
| `/api/v1/admin/broadcasts/<int:pk>/` | `A.BroadcastDetailView.as_view()` |
| `/api/v1/admin/broadcasts/<int:pk>/send/` | `A.BroadcastSendView.as_view()` |
| `/api/v1/admin/notification-templates/` | `A.TemplateListView.as_view()` |
| `/api/v1/admin/notification-templates/defaults/` | `A.TemplateDefaultsView.as_view()` |
| `/api/v1/admin/notification-templates/<int:pk>/` | `A.TemplateDetailView.as_view()` |
| `/api/v1/admin/badges/` | `A.AdminBadgesView.as_view()` |
| `/api/v1/admin/badges/<int:pk>/` | `A.AdminBadgeDetailView.as_view()` |


### `apps/engagement/urls_learner.py` (25 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/learn/notes/` | `L.NoteListView.as_view()` |
| `/api/v1/learn/notes/export/` | `L.NoteExportView.as_view()` |
| `/api/v1/learn/notes/<int:pk>/` | `L.NoteDetailView.as_view()` |
| `/api/v1/learn/bookmarks/` | `L.BookmarkListView.as_view()` |
| `/api/v1/learn/bookmarks/<int:pk>/` | `L.BookmarkDetailView.as_view()` |
| `/api/v1/learn/highlights/` | `L.HighlightListView.as_view()` |
| `/api/v1/learn/highlights/<int:pk>/` | `L.HighlightDetailView.as_view()` |
| `/api/v1/learn/goal/` | `L.GoalView.as_view()` |
| `/api/v1/learn/courses/<int:course_id>/discussions/` | `L.CourseDiscussionsView.as_view()` |
| `/api/v1/learn/courses/<int:course_id>/reports/` | `L.CourseReportsView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/` | `L.DiscussionDetailView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/replies/` | `L.ReplyCreateView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/upvote/` | `L.DiscussionUpvoteView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/pin/` | `L.DiscussionPinView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/resolve/` | `L.DiscussionResolveView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/report/` | `L.DiscussionReportView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/hide/` | `L.DiscussionHideView.as_view()` |
| `/api/v1/learn/discussions/<int:pk>/restore/` | `L.DiscussionRestoreView.as_view()` |
| `/api/v1/learn/replies/<int:pk>/` | `L.ReplyDetailView.as_view()` |
| `/api/v1/learn/replies/<int:pk>/upvote/` | `L.ReplyUpvoteView.as_view()` |
| `/api/v1/learn/replies/<int:pk>/answer/` | `L.ReplyAnswerView.as_view()` |
| `/api/v1/learn/replies/<int:pk>/report/` | `L.ReplyReportView.as_view()` |
| `/api/v1/learn/replies/<int:pk>/hide/` | `L.ReplyHideView.as_view()` |
| `/api/v1/learn/replies/<int:pk>/restore/` | `L.ReplyRestoreView.as_view()` |
| `/api/v1/learn/reports/<int:pk>/resolve/` | `L.ReportResolveView.as_view()` |


### `apps/enrollments/urls.py` (19 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/student/dashboard/` | `v.DashboardView.as_view()` |
| `/api/v1/my-courses/` | `v.MyCoursesView.as_view()` |
| `/api/v1/my-courses/<int:course_id>/outline/` | `v.OutlineView.as_view()` |
| `/api/v1/my-courses/<int:course_id>/announcements/` | `v.CourseAnnouncementsView.as_view()` |
| `/api/v1/my-courses/<int:course_id>/lessons/<int:lesson_id>/` | `v.LessonContentView.as_view()` |
| `/api/v1/my-courses/<int:course_id>/lessons/<int:lesson_id>/heartbeat/` | `v.HeartbeatView.as_view()` |
| `/api/v1/my-courses/<int:course_id>/lessons/<int:lesson_id>/complete/` | `v.LessonCompleteView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/students/` | `t.StudentsView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/students/export/` | `t.StudentsExportView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/students/remind/` | `t.RemindView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/students/<int:enrollment_id>/` | `t.StudentDetailView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/students/<int:enrollment_id>/nudge/` | `t.NudgeView.as_view()` |
| `/api/v1/teacher/courses/<int:course_id>/students/<int:enrollment_id>/remove/` | `t.RemoveStudentView.as_view()` |
| `/api/v1/admin/enrollments/` | `a.EnrollmentListCreateView.as_view()` |
| `/api/v1/admin/enrollments/bulk/` | `a.BulkEnrollView.as_view()` |
| `/api/v1/admin/enrollments/<int:pk>/` | `a.EnrollmentDetailView.as_view()` |
| `/api/v1/admin/enrollments/<int:pk>/extend/` | `a.EnrollmentExtendView.as_view()` |
| `/api/v1/admin/enrollments/<int:pk>/revoke/` | `a.EnrollmentRevokeView.as_view()` |
| `/api/v1/admin/enrollments/<int:pk>/transfer/` | `a.EnrollmentTransferView.as_view()` |


### `apps/payouts/urls.py` (13 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/teacher/earnings/summary/` | `V.EarningSummaryView.as_view()` |
| `/api/v1/teacher/earnings/export/` | `V.EarningExportView.as_view()` |
| `/api/v1/teacher/earnings/` | `V.EarningListView.as_view()` |
| `/api/v1/teacher/payouts/` | `V.TeacherPayoutsView.as_view()` |
| `/api/v1/teacher/payouts/<int:pk>/` | `V.TeacherPayoutDetailView.as_view()` |
| `/api/v1/teacher/payouts/<int:pk>/export/` | `V.TeacherPayoutStatementExportView.as_view()` |
| `/api/v1/admin/payouts/` | `V.AdminPayoutsView.as_view()` |
| `/api/v1/admin/payouts/<int:pk>/` | `V.AdminPayoutDetailView.as_view()` |
| `/api/v1/admin/payouts/<int:pk>/approve/` | `V.AdminPayoutApproveView.as_view()` |
| `/api/v1/admin/payouts/<int:pk>/reject/` | `V.AdminPayoutRejectView.as_view()` |
| `/api/v1/admin/payouts/<int:pk>/paid/` | `V.AdminPayoutPaidView.as_view()` |
| `/api/v1/admin/payouts/<int:pk>/failed/` | `V.AdminPayoutFailedView.as_view()` |
| `/api/v1/admin/finance/summary/` | `V.AdminFinanceSummaryView.as_view()` |


### `apps/rbac/urls.py` (5 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/admin/permissions/` | `v.PermissionListView.as_view()` |
| `/api/v1/admin/roles/` | `v.RoleListCreateView.as_view()` |
| `/api/v1/admin/roles/<int:pk>/` | `v.RoleDetailView.as_view()` |
| `/api/v1/admin/users/<int:pk>/roles/` | `v.UserRolesView.as_view()` |
| `/api/v1/admin/users/<int:pk>/primary-role/` | `v.UserPrimaryRoleView.as_view()` |


### `apps/reports/urls.py` (14 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/admin/dashboard/` | `V.AdminDashboardView.as_view()` |
| `/api/v1/admin/reports/` | `V.AdminReportListView.as_view()` |
| `/api/v1/admin/reports/scheduled/` | `V.ScheduledListView.as_view()` |
| `/api/v1/admin/reports/scheduled/<int:pk>/` | `V.ScheduledDetailView.as_view()` |
| `/api/v1/admin/reports/exports/` | `V.AdminExportListView.as_view()` |
| `/api/v1/admin/reports/exports/<int:pk>/` | `V.AdminExportDetailView.as_view()` |
| `/api/v1/admin/reports/<slug:key>/` | `V.AdminReportRunView.as_view()` |
| `/api/v1/admin/reports/<slug:key>/export/` | `V.AdminExportView.as_view()` |
| `/api/v1/teacher/dashboard/` | `V.TeacherDashboardView.as_view()` |
| `/api/v1/teacher/reports/` | `V.TeacherReportListView.as_view()` |
| `/api/v1/teacher/reports/exports/` | `V.TeacherExportListView.as_view()` |
| `/api/v1/teacher/reports/exports/<int:pk>/` | `V.TeacherExportDetailView.as_view()` |
| `/api/v1/teacher/reports/<slug:key>/` | `V.TeacherReportRunView.as_view()` |
| `/api/v1/teacher/reports/<slug:key>/export/` | `V.TeacherExportView.as_view()` |


### `apps/site_config/urls.py` (14 declarations)

| Full route pattern | Handler |
|---|---|
| `/api/v1/admin/settings/` | `V.SettingsView.as_view()` |
| `/api/v1/admin/features/` | `V.FeaturesView.as_view()` |
| `/api/v1/admin/maintenance/` | `V.MaintenanceView.as_view()` |
| `/api/v1/admin/cache/clear/` | `V.CacheClearView.as_view()` |
| `/api/v1/admin/webhooks/` | `V.WebhooksView.as_view()` |
| `/api/v1/admin/webhooks/<int:pk>/` | `V.WebhookDetailView.as_view()` |
| `/api/v1/admin/webhooks/<int:pk>/rotate-secret/` | `V.WebhookRotateView.as_view()` |
| `/api/v1/admin/webhooks/<int:pk>/test/` | `V.WebhookTestView.as_view()` |
| `/api/v1/admin/api-keys/` | `V.ApiKeysView.as_view()` |
| `/api/v1/admin/api-keys/<int:pk>/` | `V.ApiKeyDetailView.as_view()` |
| `/api/v1/integrations/ping/` | `V.IntegrationPingView.as_view()` |
| `/api/v1/admin/audit-logs/` | `V.AuditLogView.as_view()` |
| `/api/v1/admin/audit-logs/export/` | `V.AuditLogExportView.as_view()` |
| `/api/v1/admin/system-health/` | `V.SystemHealthView.as_view()` |

### Non-versioned Django endpoints

- Admin UI: configured at `ADMIN_URL` (default `django-admin/`).
- OpenAPI schema: `/api/schema/`.
- Swagger UI: `/api/docs/`.
- In DEBUG, Django serves media from `MEDIA_ROOT`; outside DEBUG, this occurs only if `SERVE_MEDIA` is enabled.
