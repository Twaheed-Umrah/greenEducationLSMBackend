# LMS Technical Audit — Current Status

**Audit status: IN PROGRESS — NOT ACCEPTANCE-COMPLETE**  
**Date:** 2026-12-13

This document consolidates the current source audit and recent repairs. It intentionally does not declare the LMS complete: live backend integration, per-method contract verification for all APIs, database persistence, and full role workflows remain untested.

## Project architecture

- **Backend:** Django 6.1 and Django REST Framework, organized into 13 first-party apps and mounted under `/api/v1/`. PostgreSQL, Redis, and Celery are part of the documented architecture.
- **Frontend:** Next.js 16, React 19, TypeScript, Tailwind CSS 4. The frontend currently has 132 `page.tsx` route files under `src/app`.
- **API surface:** Static backend inventory lists 379 URL-pattern declarations across 15 URL modules. Generated OpenAPI contains 377 URL shapes and 520 HTTP method operations. Route-pattern counts are not operation counts.
- **Detailed references:** [Backend API and feature audit](./BACKEND_API_FEATURE_AUDIT.md), [frontend API coverage gaps](./FRONTEND_API_COVERAGE_GAPS.md), and [request/response contract status](./API_REQUEST_RESPONSE_CONTRACT.md).

## Coverage status

The prior path-match figures and 229-call/65-literal AST pass are historical and must not be used as current coverage counts. A fresh dynamic-template-aware source-reference scan found frontend path references for 350/379 backend URL patterns; the 29 no-literal candidates were checked and correspond to dynamic actions, returned URLs, generic resources, or monitoring/provider endpoints. This is path-reference coverage only and does not prove methods, payloads, permissions, response shapes, or persistence.

## Repairs made in this pass

1. **Admin user blocking:** added a reason dialog, sends the required `reason`, shows backend failures in the dialog, and limits block/reactivate actions to supported statuses.
2. **Student refund requests:** adds the reasoned request flow, refund history, duplicate-open-request suppression, and order/refund refresh after submission.
3. **Teacher assignments:** publish and attachment-upload handlers now show pending state, catch/display request errors, and permit retry after upload failure.
4. **Public blog:** added backend-driven `/blog` listing/search/category/pagination and `/blog/[slug]` detail pages; added a public navbar fallback link.
5. **CMS admin:** added a content-studio hub and separate screens for banners, featured sections, testimonials, partners, static pages, FAQs, navigation menus, contact inbox, newsletter subscribers, and blog posts/categories. Screens use feature-specific controls and existing CMS CRUD, filtering, status, image upload, scheduling, and export endpoints.
6. **Public newsletter and sitemap:** added explicit double-opt-in confirmation and unsubscribe pages that submit emailed tokens to the backend, plus a dynamic Next.js sitemap sourced from published backend content.
7. **Assessment learner flows:** wired quiz attempt palette, integrity events, explicit result retrieval, and added a quiz score-comparison screen.
8. **Catalog and enrollment management:** added public course autocomplete, reason-required teacher roster removal, and admin course create/edit/delete, review decisions, feature flags, and lifecycle actions. Corrected the admin course pending status to match the backend `pending` choice.
9. **Reporting and certificates:** wired admin export-job status refresh, certificate bulk issuance/template CRUD, teacher certificates, LinkedIn actions, and live-class attendance/recording workflows.

These changes pass frontend type-check/build/lint, but their backend behavior remains runtime-unverified.

## Confirmed remaining gaps

- No confirmed missing browser-facing feature screen/action was identified in the latest route-reference audit; dynamic path calls and returned browser URLs were checked rather than counted as omissions.
- Projects, a public instructor directory, and homepage benefits have no corresponding backend API/model in this project, so there is no backend capability for the frontend to consume.
- Projects, a public instructor directory, and homepage benefits have no corresponding backend API/model in the current backend.
- Some backend capabilities are intentionally partial or depend on external providers; details and route candidates are in the coverage report.

## Django admin access

- Runtime inspection confirms **118/118 concrete first-party models are registered** in Django admin. A superuser has view/add/change/delete access for all except `AuditLog`, which is intentionally read-only.
- Django admin is at `ADMIN_URL` (default `/django-admin/`), separate from the Next.js `/admin` dashboard. If it returns 404, check the configured URL and `ADMIN_IP_ALLOWLIST`; it requires a Django staff login.
- The application role `super_admin` does not itself mean Django `is_superuser`. `createsuperuser` sets `is_staff=True` and `is_superuser=True`; API-created staff-role accounts do not get unrestricted Django model permissions. This separation is intentional and should not be changed into automatic privilege escalation.

## Verification state

- Frontend type-check: **PASS**.
- Frontend lint: **PASS with 8 image-optimization warnings**.
- Frontend production build: **PASS**, Next.js generated 122 route data entries (latest route output is recorded in [LMS_TEST_RESULTS.md](./LMS_TEST_RESULTS.md)).
- Django admin system check: **PASS**; model registration/permission probe **PASS** for the 118 models.
- Backend CMS test collection: **22 collected** in an isolated Python 3.12 environment; test bodies were not run.
- OpenAPI generation: **PASS with non-fatal schema warnings**, 377 URL shapes / 520 operations.
- Backend pytest execution: **NOT RUN** because only the live application database is configured; do not use it as a test database.
- Live API, database persistence, payment/refund, email, Redis/Celery, role authorization, browser E2E, and responsive viewport checks: **NOT RUN**.

Full test output and limitations are recorded in [LMS_TEST_RESULTS.md](./LMS_TEST_RESULTS.md). The project must not be declared complete until a safe isolated test database and test services are configured, and the remaining workflows are exercised end-to-end.
