# Frontend/API Coverage Gap Audit

**Audit date:** 2026-12-13  
**Scope:** Static comparison of the existing Next.js frontend with the backend route inventory in [BACKEND_API_FEATURE_AUDIT.md](./BACKEND_API_FEATURE_AUDIT.md).  
**Important:** This is a source-reference audit, not a live integration test. A route path appearing in source does not prove that the correct HTTP method, request payload, response handling, role permission, or user workflow is correct.

## Executive result

- Backend inventory: **379 URL-pattern declarations** in 15 URL modules. These are route patterns, not separate HTTP-method operations.
- Current frontend inventory: **132 `page.tsx` route files** under `Lsmfrontend/src/app`.
- A fresh dynamic-template-aware source-reference scan found a frontend path reference for **350/379 URL patterns**. The remaining 29 no-literal candidates were checked against their route consumers: they are dynamically composed actions, signed/browser-returned URLs, health/webhook endpoints intended for monitoring/provider callbacks, or existing generic-resource calls. This is path-reference evidence only, not a method/serializer/runtime coverage percentage.
- The old **145 / 153 / 226** and **229 calls / 65 literal paths** figures are historical baselines; do not use them as current coverage counts.
- The prior OpenAPI generation described **377 URL shapes and 520 HTTP method operations**. Since then, RBAC added a permission-protected `GET /admin/users/{id}/roles/` so the UI can safely read assignments before updating them. Regenerate OpenAPI before quoting the current operation count. The signed-media and Razorpay webhook patterns remain intentionally absent from that prior schema because they are a tokenized binary URL and a raw-body HMAC server-to-server callback, respectively.

## Implementation progress since this audit

The original unmatched-route tables below are a historical static-scan baseline. They are retained for audit history only and must not be used as a current gap count.

The latest frontend implementation adds these source-level workflows:

- Public bundle navigation, course comparison, bundle listing/detail, course review submission/update/delete, and student wishlist listing/removal.
- Teacher review filtering/replies; per-course version history, FAQ CRUD, regional pricing, and course-staff management.
- Course curriculum section/lesson reordering, lesson moves between sections, and lesson-resource deletion.
- Admin course-category CRUD, tag create/delete, bundle/learning-path CRUD, and learner-review moderation.
- Role and permission administration, primary/additional user-role assignment, and notification inbox/preferences/device-token workflows for student, teacher, and admin roles.
- Student points history, badges, streaks, and privacy-limited weekly/all-time leaderboard.
- Admin assessment oversight: question moderation, quiz/assignment inventories, attempt detail/audit history, reasoned attempt reset and grade override, and submission review with optimistic-version grade overrides.
- Teacher question-bank CRUD, filtering, CSV/XLSX import/export, template download, duplication, retirement, and image/audio media operations.
- Teacher quiz workspaces for complete settings, fixed questions and dynamic rules, lifecycle actions, analytics, filtered attempt review/export, manual grading, and reasoned resets.
- Teacher assignment workspaces for settings, publishing/deletion, attachments, rubric CRUD, submission filters, single/bulk grading, overrides, resubmission requests, comments, plagiarism status/checks, deadline extensions, ZIP download, and CSV/XLSX grade exports.
- Teacher course-announcement management with course selection, create/edit/delete, pinning, and scheduling.
- Admin platform-announcement management, broadcast audience preview/create/edit/delete/send, notification-template defaults and override CRUD, and badge create/update/activation management.
- Admin support ticket filtering, pagination, status/priority updates, replies/internal notes, and assignment by user ID.
- Student notes/bookmarks/highlights CRUD, note export, learning-tool pagination, course announcements, learner discussion reports, and wallet/referral history.
- Teacher discussion reply, pin/resolve, accepted-answer, own-post editing/deletion, and hidden-content moderation workflows; report review has working pagination.
- Student cart item removal, coupon/referral/credit application, billing-aware quote, order creation, Razorpay checkout/verification/cancellation, and cart checkout for course bundles.
- Admin enrollment CSV dry-run/bulk processing and individual extend/revoke/transfer actions, with paginated enrollment search.
- Teacher roster management also includes per-learner access removal with confirmation and required reason; admin report jobs can refresh status through the owner-only detail route.
- Platform maintenance, system health, webhook endpoint/API-key operations, integration ping, and audit-log search/export.
- Quiz attempt palette navigation, integrity-event reporting, explicit result retrieval, and learner score comparison.
- Catalogue course suggestions with debounced search and explicit loading/error/no-result states.
- Teacher roster removal with required reason and confirmation; admin course create/edit/delete, review decisions, flags, and lifecycle actions.
- Admin report-export status refresh through the owner-only export-detail endpoint.
- Certificate template CRUD and bulk issuance, teacher certificate list, LinkedIn certificate actions, live-class attendance/recording management, student study nudges, verification-code resend, and MFA step-up.

The current frontend checks are recorded in [LMS_TEST_RESULTS.md](./LMS_TEST_RESULTS.md). Source-level checks do not prove live API compatibility or persistence. No live API, database, mail, payment-provider, or end-to-end tests have been run. Backend tests must use an isolated test database, not the configured production Neon database.

## Baseline coverage counts by backend URL module

These are retained as a historical scanner baseline only. They are not current coverage counts.

| Backend URL module | Route patterns | With frontend path reference | No detected path reference |
|---|---:|---:|---:|
| `apps/accounts/urls.py` | 34 | 13 | 21 |
| `apps/accounts/urls_admin.py` | 28 | 19 | 9 |
| `apps/assessments/urls.py` | 60 | 19 | 41 |
| `apps/catalog/urls.py` | 51 | 20 | 31 |
| `apps/certificates/urls.py` | 11 | 7 | 4 |
| `apps/cms/urls.py` | 34 | 13 | 21 |
| `apps/commerce/urls.py` | 28 | 9 | 19 |
| `apps/common/urls.py` | 1 | 0 | 1 |
| `apps/engagement/urls.py` | 42 | 12 | 30 |
| `apps/engagement/urls_learner.py` | 25 | 10 | 15 |
| `apps/enrollments/urls.py` | 19 | 12 | 7 |
| `apps/payouts/urls.py` | 13 | 5 | 8 |
| `apps/rbac/urls.py` | 5 | 2 | 3 |
| `apps/reports/urls.py` | 14 | 9 | 5 |
| `apps/site_config/urls.py` | 14 | 3 | 11 |

## Current coverage conclusions

The current source pass found no confirmed missing screen/action among backend features intended for browser workflows. These are source-reference findings and do not establish that all methods, payloads, permissions, and persistence work at runtime.

### Public site and CMS

- **CMS admin features now have separate screens.** The content studio links to feature-specific workspaces for blog, banners, featured sections, testimonials, partners, static pages, FAQs, navigation menus, contact inbox, and newsletter subscribers. These use the existing CMS list/detail/create/update/delete, status, and export APIs; requests remain runtime-unverified.
- **Public blog is now wired at the source level.** `/blog` uses the backend list, search, category, and pagination contract; `/blog/<slug>` reads the published detail endpoint. Live response and rendering behavior remain untested.
- **Project gallery cannot be wired to the current backend.** No project model or API route exists; the current frontend uses an honest empty state rather than invented records.
- **Public instructor directory cannot be wired to the current backend.** There is a public teacher detail route, but no public collection/list route. No frontend directory is present.
- **Homepage benefits cannot be data-driven from the current backend.** No benefits model or endpoint was found. This is a backend capability gap, not an omitted frontend call.

### Accounts and identity

- Account-security screens expose OTP login, verification-code resend, MFA setup/step-up/disable, sessions and revocation, login history, consents, email/mobile verification, account deletion/cancellation, data export, and logout-all. Admin user detail/import/deletion-request/force-logout/password-reset/contact-verification/impersonation/activity/order-history workflows are represented in the admin user workspaces.
- Teacher admin workflows include invitation management/revocation, teacher detail, document review, commission updates, suspension/reactivation, and teacher invitation acceptance.

### Catalog, assessment, learner tools

- Teacher course authoring has screens for version history, course staff, regional prices, FAQ CRUD, curriculum reorder/move/resource deletion, and teacher review replies. Admin course management now includes create/edit/delete, review decisions, feature flags, and publish/archive/duplicate lifecycle actions.
- **Teacher question-bank and quiz workflows now have separate screens** for supported question types, import/export/template/media/duplicate, quiz rules/analytics/attempts/export, manual grading, and reset. These are source-integrated; live permission, payload, and persistence behavior remains untested.
- **Teacher assignment workflows now have a dedicated workspace** for settings, attachment deletion, rubric CRUD, extensions, bulk/single grading, ZIP download, grade exports, resubmission, comments, plagiarism, and assignment detail editing. These source-level integrations still need runtime verification.
- **Admin assessment oversight now has dedicated screens** for question moderation, quiz and assignment inventories, attempts, and submissions. Attempt reset and grade overrides require reasons and refresh the relevant data; submission overrides include the backend's `expected_version`. These flows are source-integrated but remain runtime-unverified.
- Learner tools now have separate screens for notes, bookmarks, and highlights CRUD, note export, course announcements, points, badges, streaks, leaderboard, and discussion/reply reporting. Teacher discussion moderation and report resolution are source-integrated. Runtime behavior remains unverified.
- Role-specific learner/teacher/admin notification inboxes, unread/read actions, preferences, and device-token management now have frontend coverage; runtime behavior remains unverified.
- Public course reviews, review submission/edit, comparison, bundles, wishlist, and catalog suggestions have frontend call sites; response and permission behavior still needs runtime verification.
- Learner quiz attempt screens now call the palette, event-recording, and result endpoints; a separate score-comparison screen calls `/quizzes/{id}/compare/`.

### Commerce, support, reporting, and platform administration

- **Refund request creation is wired in the student payments page**: it sends `POST /orders/items/{item_id}/refund/` with the required `reason`, shows refund history/status, suppresses duplicate open requests, and refreshes orders/refunds after success. Backend eligibility rules (refund window, payment status, and course progress) still require runtime testing.
- Student cart/checkout and wallet pages now cover cart removal, promotions/referral/credit, billing-aware quotes, order creation, Razorpay verification/cancellation, and referral/credit history. Live gateway behavior and order-detail/cancel edge cases still require isolated integration testing.
- Admin finance screens now cover order detail, payments, refunds, coupons, ledger, webhook-event retry, reconciliation, and payout state transitions; reconciliation and provider integration remain runtime-unverified.
- Teacher earnings/payout history/detail/statement and teacher report/export/scheduled report workflows have dedicated screens; runtime behavior remains unverified.
- Student support is present. Admin ticket filters, status/priority changes, replies/internal notes, and assignment by user ID are now exposed. Course/platform announcements, broadcast preview/send, notification-template overrides, and badge administration have separate screens; all remain runtime-unverified.
- Admin RBAC now includes permission catalog, role CRUD, and per-user primary/additional role assignment; authorization and replacement semantics still require integration tests.
- Platform operations now has separate maintenance, health, webhook, API-key/integration-ping, and audit-log screens. Permissions, provider connectivity, key rotation, and persistence remain runtime-unverified.
- The backend `/health/` liveness endpoint is an uptime/monitoring endpoint rather than an administrator workflow; its returned dependency state contains no secrets. It is intentionally not called from the Next.js admin health screen, which uses the authenticated and richer `/admin/system-health/` endpoint.

## Confirmed request/handler issues and repair status

1. **Admin user block payload — fixed, runtime-unverified.** The frontend now requires a non-empty reason and sends it in the request body. This matches backend `block_user` validation; the source test covers an empty reason returning 400. The backend test body was not executed because no isolated test database is available.
2. **Admin user status action — fixed, runtime-unverified.** Only active users can be blocked; blocked and deactivated users use the backend unblock/reactivate action. Other statuses no longer get an invalid block button.
3. **Teacher assignment publish/upload errors — fixed, runtime-unverified.** Both actions now expose a busy state, catch request failures, display the backend error, clear the upload input for retry, and refresh the assignment list on success.
4. **Student refund requests — implemented, runtime-unverified.** The student page now submits the required reason, displays backend refund history, disables duplicate open requests, and refreshes after success. Actual eligibility and persistence were not exercised because the backend test environment is unavailable.
5. **CMS feature screens — implemented, runtime-unverified.** Dedicated screens now cover all admin CMS resources and their applicable CRUD, status, upload, filtering, and export operations. No live API requests or database persistence were tested.
6. **Admin assessment oversight — implemented, runtime-unverified.** Dedicated admin routes cover question moderation, quiz/assignment inventory, attempt inspection/reset/grade override, and submission review/grade override. Request bodies were compared with the serializers; permissions, audit persistence, and concurrency behavior still require isolated integration tests.
7. **Teacher assessment workspaces — implemented, runtime-unverified.** Separate question-bank, quiz, grading-queue, attempt, and assignment workspaces cover the assessment endpoints and serializer payloads inspected for this batch. File upload/import/export, permission, grading concurrency, and database effects still need isolated integration tests.
8. **Communications and badge administration — implemented, runtime-unverified.** Separate screens cover course/platform announcements, broadcast preview and send, notification-template defaults/overrides, and badge create/update/activation. Queue processing, configured delivery providers, role permissions, and persistence require isolated integration tests.
9. **Learner engagement — implemented at source level, runtime-unverified.** Notes/bookmarks/highlights, learner discussion reports, teacher community moderation, course announcements, and report pagination are wired to the inspected API contracts. Course/staff permissions and moderation persistence require isolated integration tests.
10. **Commerce contract mismatch — fixed at source level, runtime-unverified.** Course detail previously sent `{course: id}` to `/cart/` although the serializer requires `course_id`, and sent `{courses: [...]}` to checkout although it accepts `items: [{course_id}]`. Both payloads are corrected; the cart response now includes cart-item identifiers for its delete endpoint.
11. **Cart/checkout and wallet — implemented at source level, runtime-unverified.** A student cart covers the server-priced quote, promo/credit, billing fields, payment-provider verification, and cancellation; the wallet page shows credit/referral history. Do not treat this as payment acceptance evidence without testing with a non-production gateway and isolated database.
12. **Admin enrollment management — implemented at source level, runtime-unverified.** The enrollment page now includes paginated filtering, bulk CSV dry-run/processing, and extend/revoke/transfer actions. Permission-specific behavior and bulk row edge cases require isolated tests.
13. **Admin course management — implemented at source level, runtime-unverified.** Added course create/edit/delete, teacher assignment, feature/trending flags, approve/reject/request-changes decisions, and unpublish/archive/restore/duplicate actions. The course review UI now uses the backend `pending` status value and requires feedback for rejection/change requests.
14. **Assessment and roster gaps — implemented at source level, runtime-unverified.** Added learner score comparison, attempt palette/event/result calls, and reason-required teacher enrollment removal. Serializer validation, permissions, and persistence still require isolated tests.
15. **Admin report export status — implemented at source level, runtime-unverified.** Export job rows can query `/admin/reports/exports/{id}/` to refresh status/download URL.

Other request/response mismatches have not been comprehensively ruled out. Payloads for remaining calls still require serializer-level comparison and runtime tests.

## Unmatched route-pattern candidates

The lists below are backend URL-pattern rows for which the scanner found no corresponding frontend path literal. “Unmatched” means **no literal path was detected**, not that the backend route is definitely unused or broken. Some operations are intentionally server-to-server (for example payment webhooks), some are helper-built, and some may be out of the frontend's role/scope. The signed-media route is one such expected omission: API responses contain signed URLs that the browser loads directly, and the backend revalidates access on each download; it does not need a separate frontend API-client call.


### `apps/accounts/urls.py` (21 unmatched candidates)

- `/auth/resend-verification/`
- `/auth/login/otp/request/`
- `/auth/login/otp/verify/`
- `/auth/logout-all/`
- `/auth/mfa/step-up/`
- `/auth/teacher/accept-invite/`
- `/me/email/change/`
- `/me/email/confirm/`
- `/me/mobile/request/`
- `/me/mobile/confirm/`
- `/me/2fa/setup/`
- `/me/2fa/confirm/`
- `/me/2fa/disable/`
- `/me/sessions/`
- `/me/sessions/<int:pk>/`
- `/me/login-history/`
- `/me/consents/`
- `/me/delete/`
- `/me/delete/cancel/`
- `/me/export/`
- `/teachers/<slug:slug>/`

### `apps/accounts/urls_admin.py` (9 unmatched candidates)

- `/auth/impersonation/end/`
- `/admin/users/import/`
- `/admin/users/deletion-requests/`
- `/admin/users/deletion-requests/<int:pk>/process/`
- `/admin/users/deletion-requests/<int:pk>/cancel/`
- `/admin/users/impersonations/`
- `/admin/teachers/`
- `/admin/teachers/invitations/<int:pk>/revoke/`
- `/admin/teachers/documents/<int:doc_id>/review/`

### `apps/assessments/urls.py` (41 unmatched candidates)

- `/quizzes/<int:pk>/`
- `/quizzes/<int:pk>/compare/`
- `/attempts/<int:pk>/palette/`
- `/attempts/<int:pk>/events/`
- `/attempts/<int:pk>/result/`
- `/submissions/<int:submission_id>/comments/`
- `/teacher/questions/import/`
- `/teacher/questions/export/`
- `/teacher/questions/template/`
- `/teacher/questions/<int:pk>/`
- `/teacher/questions/<int:pk>/duplicate/`
- `/teacher/questions/<int:pk>/media/`
- `/teacher/quizzes/<int:pk>/`
- `/teacher/quizzes/<int:pk>/rules/`
- `/teacher/quizzes/<int:pk>/analytics/`
- `/teacher/quizzes/<int:pk>/attempts/`
- `/teacher/quizzes/<int:pk>/attempts/export/`
- `/teacher/attempts/<int:pk>/`
- `/teacher/attempts/<int:pk>/grade/`
- `/teacher/attempts/<int:pk>/reset/`
- `/teacher/assignments/<int:pk>/`
- `/teacher/assignments/<int:pk>/attachments/<int:attachment_id>/`
- `/teacher/assignments/<int:pk>/rubric/`
- `/teacher/assignments/<int:pk>/bulk-grade/`
- `/teacher/assignments/<int:pk>/extensions/`
- `/teacher/assignments/<int:pk>/download-zip/`
- `/teacher/assignments/<int:pk>/grades-export/`
- `/teacher/submissions/<int:pk>/`
- `/teacher/submissions/<int:pk>/resubmission/`
- `/teacher/submissions/<int:pk>/comments/`
- `/teacher/submissions/<int:pk>/plagiarism/`
- `/admin/questions/`
- `/admin/questions/<int:pk>/moderate/`
- `/admin/quizzes/`
- `/admin/assignments/`
- `/admin/attempts/`
- `/admin/attempts/<int:pk>/`
- `/admin/attempts/<int:pk>/reset/`
- `/admin/attempts/<int:pk>/grade/`
- `/admin/submissions/`
- `/admin/submissions/<int:pk>/grade/`

### `apps/catalog/urls.py` (31 unmatched candidates)

- `/courses/<slug:slug>/reviews/`
- `/courses/<slug:slug>/my-review/`
- `/bundles/`
- `/bundles/<slug:slug>/`
- `/wishlist/`
- `/media/secure/<str:token>/`
- `/teacher/courses/<int:pk>/versions/`
- `/teacher/courses/<int:course_id>/sections/reorder/`
- `/teacher/courses/<int:course_id>/faqs/`
- `/teacher/courses/<int:course_id>/regional-prices/`
- `/teacher/courses/<int:course_id>/regional-prices/<str:country>/`
- `/teacher/courses/<int:course_id>/staff/`
- `/teacher/courses/<int:course_id>/staff/<int:pk>/`
- `/teacher/faqs/<int:pk>/`
- `/teacher/sections/<int:section_id>/lessons/reorder/`
- `/teacher/lessons/<int:pk>/move/`
- `/teacher/lessons/<int:pk>/resources/<int:resource_id>/`
- `/teacher/reviews/`
- `/teacher/reviews/<int:pk>/reply/`
- `/admin/courses/create/`
- `/admin/courses/<int:pk>/`
- `/admin/courses/<int:pk>/flags/`
- `/admin/courses/<int:pk>/actions/<str:action>/`
- `/admin/categories/`
- `/admin/categories/<int:pk>/`
- `/admin/tags/`
- `/admin/tags/<int:pk>/`
- `/admin/bundles/`
- `/admin/bundles/<int:pk>/`
- `/admin/reviews/`
- `/admin/reviews/<int:pk>/moderate/`

### `apps/certificates/urls.py` (4 unmatched candidates)

- `/teacher/certificates/`
- `/admin/certificates/`
- `/admin/certificates/bulk-issue/`
- `/admin/certificate-templates/<int:pk>/`

### `apps/cms/urls.py` (21 unmatched candidates)

- `/cms/pages/<slug:slug>/`
- `/cms/sitemap/`
- `/cms/newsletter/confirm/`
- `/cms/newsletter/unsubscribe/`
- `/admin/cms/menus/`
- `/admin/cms/contact/`
- `/admin/cms/contact/<int:pk>/`
- `/admin/cms/subscribers/`
- `/admin/cms/subscribers/export/`
- `/admin/cms/banners/`
- `/admin/cms/banners/<int:pk>/`
- `/admin/cms/testimonials/`
- `/admin/cms/testimonials/<int:pk>/`
- `/admin/cms/partners/`
- `/admin/cms/partners/<int:pk>/`
- `/admin/cms/sections/`
- `/admin/cms/sections/<int:pk>/`
- `/admin/cms/pages/`
- `/admin/cms/pages/<int:pk>/`
- `/admin/cms/faqs/`
- `/admin/cms/faqs/<int:pk>/`

### `apps/commerce/urls.py` (19 unmatched candidates)

- `/cart/items/<int:pk>/`
- `/cart/promo/`
- `/checkout/quote/`
- `/checkout/verify/`
- `/checkout/orders/<int:pk>/cancel/`
- `/webhooks/razorpay/`
- `/orders/<int:pk>/`
- `/me/wallet/`
- `/admin/orders/`
- `/admin/orders/<int:pk>/`
- `/admin/payments/`
- `/admin/refunds/create/`
- `/admin/coupons/`
- `/admin/coupons/<int:pk>/`
- `/admin/ledger/`
- `/admin/webhook-events/`
- `/admin/webhook-events/<int:pk>/retry/`
- `/admin/reconciliation/`
- `/admin/reconciliation/run/`

### `apps/common/urls.py` (1 unmatched candidates)

- `/health/`

### `apps/engagement/urls.py` (30 unmatched candidates)

- `/notifications/`
- `/notifications/unread-count/`
- `/notifications/read-all/`
- `/notifications/<int:pk>/read/`
- `/notifications/preferences/`
- `/notifications/devices/`
- `/notifications/devices/<int:pk>/`
- `/announcements/`
- `/teacher/courses/<int:course_id>/announcements/`
- `/teacher/announcements/<int:pk>/`
- `/student/badges/`
- `/student/points/`
- `/leaderboard/`
- `/teacher/live-classes/<int:pk>/attendance/`
- `/teacher/live-classes/<int:pk>/recording/`
- `/calendar/<str:token>.ics`
- `/support/tickets/<int:pk>/`
- `/admin/support/tickets/`
- `/admin/support/tickets/<int:pk>/assign/`
- `/admin/announcements/`
- `/admin/announcements/<int:pk>/`
- `/admin/broadcasts/`
- `/admin/broadcasts/preview/`
- `/admin/broadcasts/<int:pk>/`
- `/admin/broadcasts/<int:pk>/send/`
- `/admin/notification-templates/`
- `/admin/notification-templates/defaults/`
- `/admin/notification-templates/<int:pk>/`
- `/admin/badges/`
- `/admin/badges/<int:pk>/`

### `apps/engagement/urls_learner.py` (15 unmatched candidates)

- `/learn/bookmarks/<int:pk>/`
- `/learn/highlights/`
- `/learn/highlights/<int:pk>/`
- `/learn/courses/<int:course_id>/reports/`
- `/learn/discussions/<int:pk>/pin/`
- `/learn/discussions/<int:pk>/resolve/`
- `/learn/discussions/<int:pk>/report/`
- `/learn/discussions/<int:pk>/hide/`
- `/learn/discussions/<int:pk>/restore/`
- `/learn/replies/<int:pk>/`
- `/learn/replies/<int:pk>/answer/`
- `/learn/replies/<int:pk>/report/`
- `/learn/replies/<int:pk>/hide/`
- `/learn/replies/<int:pk>/restore/`
- `/learn/reports/<int:pk>/resolve/`

### `apps/enrollments/urls.py` (7 unmatched candidates)

- `/my-courses/<int:course_id>/announcements/`
- `/teacher/courses/<int:course_id>/students/`
- `/teacher/courses/<int:course_id>/students/<int:enrollment_id>/nudge/`
- `/teacher/courses/<int:course_id>/students/<int:enrollment_id>/remove/`
- `/admin/enrollments/<int:pk>/extend/`
- `/admin/enrollments/<int:pk>/revoke/`
- `/admin/enrollments/<int:pk>/transfer/`

### `apps/payouts/urls.py` (8 unmatched candidates)

- `/teacher/payouts/<int:pk>/`
- `/teacher/payouts/<int:pk>/export/`
- `/admin/payouts/`
- `/admin/payouts/<int:pk>/`
- `/admin/payouts/<int:pk>/approve/`
- `/admin/payouts/<int:pk>/reject/`
- `/admin/payouts/<int:pk>/paid/`
- `/admin/payouts/<int:pk>/failed/`

### `apps/rbac/urls.py` (3 unmatched candidates)

- `/admin/permissions/`
- `/admin/roles/`
- `/admin/roles/<int:pk>/`

### `apps/reports/urls.py` (5 unmatched candidates)

- `/teacher/reports/`
- `/teacher/reports/exports/`
- `/teacher/reports/exports/<int:pk>/`
- `/teacher/reports/<slug:key>/`
- `/teacher/reports/<slug:key>/export/`

### `apps/site_config/urls.py` (11 unmatched candidates)

- `/admin/maintenance/`
- `/admin/webhooks/`
- `/admin/webhooks/<int:pk>/`
- `/admin/webhooks/<int:pk>/rotate-secret/`
- `/admin/webhooks/<int:pk>/test/`
- `/admin/api-keys/`
- `/admin/api-keys/<int:pk>/`
- `/integrations/ping/`
- `/admin/audit-logs/`
- `/admin/audit-logs/export/`
- `/admin/system-health/`

## Backend capabilities that do not exist to wire

The backend audit documents these as absent, optional, or partial. They should not be reported as frontend bugs unless a frontend UI requirement is separately approved and backend support is added.

- No projects API/model; no homepage-benefits API/model; no public instructor directory/list API.
- No bundled plagiarism-check vendor/provider; teacher plagiarism endpoint is an adapter and may return unsupported/not-configured.
- No coding-question automatic grader; coding grading is manual.
- No built-in push provider; push/SMS/WhatsApp depend on optional provider configuration.
- No backup/restore controls.
- Outbound webhook event dispatch is limited to `webhook.test`, `enrollment.created`, and `certificate.issued`.
- Gifting, buy-now and cart-quantity update are marked unbuilt or not independently verified in the backend feature matrix.
- No seed management command was found; course/CMS content requires authoring or another approved content import mechanism.

## Verification limits and follow-up

- This was static source inspection only. No live frontend-to-Django request, database transaction, payment-provider flow, email, Redis, or Celery job was tested.
- The checked-in Python 3.15 virtual environment is broken (`ModuleNotFoundError: No module named 'django.utils'`). A separate Python 3.12 environment successfully collected 22 CMS tests without a database connection; test execution remains unrun because only the live Neon database is configured and must not be used for tests.
- To close the remaining gap: compare each frontend call's HTTP method and payload with its DRF view/serializer, verify the response shape, add role-specific error/empty/loading handling, then run focused API tests and end-to-end workflows against a safe test environment.
