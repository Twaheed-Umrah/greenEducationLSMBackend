# API Request/Response Contract Status

**Status:** Partial; source-verified for the workflows listed here, runtime-unverified.  
**Scope:** Source-verified contracts for repaired and newly wired workflows. This is not a contract for all 379 URL declarations or 520 generated HTTP operations.

The backend API is mounted at `/api/v1/`. Frontend paths below are relative to the configured API base URL. `request()` attaches the stored bearer token for authenticated requests, JSON-encodes object bodies, and leaves `FormData` content type to the browser.

## Public blog

### `GET /blog/`

| Contract item | Expected |
|---|---|
| Authentication | Public (`AllowAny`, no authentication classes) |
| Query parameters | Optional `q` search and `category` slug; standard page-number pagination |
| Request body | None |
| Success | HTTP 200; paginated `{count, next, previous, results}` using `BlogCardSerializer` |
| Result fields | `id`, `title`, `slug`, `excerpt`, `cover`, `category`, `category_name`, `author_name`, `published_at`; article body is intentionally omitted from cards |
| Visibility | Only published posts whose `published_at` is not in the future |
| Frontend status | `/blog` uses search/category filters and next/previous pagination; runtime-unverified |

### `GET /blog/categories/` and `GET /blog/{slug}/`

| Contract item | Expected |
|---|---|
| Authentication | Public (`AllowAny`, no authentication classes) |
| Categories response | HTTP 200 raw array of `{id, name, slug, post_count}` for categories with live posts |
| Detail response | HTTP 200 `BlogDetailSerializer` fields, including sanitized `body` HTML and SEO fields |
| Missing/unpublished/future post | HTTP 404 |
| Frontend status | `/blog/{slug}` renders backend article detail; runtime-unverified |

## Admin blog and category management

Admin blog endpoints require authentication plus the specific `blog.view`, `blog.create`, `blog.update`, or `blog.delete` permission. Writes are audited and invalidate public CMS caches.

### `/admin/cms/blog/posts/`

| Method | Request | Success response |
|---|---|---|
| `GET` | Optional standard pagination query | HTTP 200 paginated `BlogPostSerializer` records |
| `POST` | JSON or multipart: `title` (required, max 200), `body` (required HTML, sanitized), optional `slug`, `excerpt` (max 300), nullable `category` ID, `status` (`draft`/`published`), optional ISO datetime `published_at`, optional `cover` image (max 5 MB) | HTTP 201 `BlogPostSerializer`; slug is generated from title if omitted, author is current user, and publishing without a date sets the current time |

### `/admin/cms/blog/posts/{id}/`

`GET` returns HTTP 200 `BlogPostSerializer`; `PATCH` accepts partial JSON or multipart fields and returns HTTP 200; `DELETE` takes no body and returns HTTP 204. Missing IDs return HTTP 404. The frontend exposes edit/publish/schedule/delete, validates basic required fields and image types, uses multipart only when a new cover is selected, and confirms destructive deletes. Runtime-unverified.

### `/admin/cms/blog/categories/` and `/admin/cms/blog/categories/{id}/`

`GET /categories/` returns an unpaginated array; `POST` accepts JSON `{name}` and returns HTTP 201 with the generated slug. Detail `GET` returns HTTP 200, `PATCH` accepts partial JSON and returns HTTP 200, and `DELETE` returns HTTP 204. Deleting a category leaves posts intact with a null category (`on_delete=SET_NULL`). The frontend implements category create/edit/delete. Runtime-unverified.

## Other admin CMS feature contracts

The feature-specific screens use the shared authenticated request helper. CMS resources require the matching `cms.view/create/update/delete` permission; FAQ CRUD uses `faq.view/create/update/delete`. List responses use standard page-number pagination unless noted. Create returns HTTP 201, detail GET/PATCH return HTTP 200, and DELETE returns HTTP 204. Validation errors are surfaced from the API.

| Feature and endpoint | Request fields / behavior |
|---|---|
| Banners: `/admin/cms/banners/` and `/{id}/` | JSON or multipart; `title`, `image` (required on create; max 5 MB), optional `mobile_image`, `subtitle`, safe `link_url`, `cta_label`, `placement` (`hero`/`strip`/`sidebar`), `position`, optional `starts_at`/`ends_at`, and `is_active`. End date must follow start date. |
| Featured sections: `/admin/cms/sections/` and `/{id}/` | JSON; `title`, `kind` (`courses`/`collection`/`categories`), `collection` (`featured`/`trending`/`new`/`top-rated`, required for collection kind), course/category ID arrays, `position`, and `is_active`. Backend rejects unpublished/deleted courses. |
| Testimonials: `/admin/cms/testimonials/` and `/{id}/` | JSON or multipart; `name`, `quote`, optional `designation`, optional `avatar` (max 5 MB), optional `rating` 1–5, `position`, and `is_active`. |
| Partners: `/admin/cms/partners/` and `/{id}/` | JSON or multipart; `name`, `logo` (required on create; max 5 MB), safe HTTPS `website`, `position`, and `is_active`. |
| Static pages: `/admin/cms/pages/` and `/{id}/` | JSON or multipart; `title`, `body` (sanitized HTML), optional `slug` (generated from title), `kind`, `is_published`, SEO fields, optional `og_image`, `canonical_url`, `noindex`, and `structured_data` JSON object under 20 KB. `version` and `updated_at` are read-only; version increments when title/body changes. |
| FAQs: `/admin/cms/faqs/` and `/{id}/` | JSON; `question`, sanitized HTML `answer`, optional `category`, `position`, and `is_active`. |
| Menus: `/admin/cms/menus/` | `GET` returns both header/footer menus. `PUT` creates or replaces one `{location, items, footer_text, social_links}` record. Items support up to 30 links and two levels; links are restricted to site-relative, HTTPS, mailto, or tel schemes. |
| Contact inbox: `/admin/cms/contact/` and `/{id}/` | `GET` list accepts optional `q` (name/email/subject) and `status` filters; detail `GET` returns a submission. `PATCH` accepts `{status}` where status is `new`, `handled`, or `spam`; message content is read-only. |
| Newsletter subscribers: `/admin/cms/subscribers/` and `/export/` | `GET` list accepts optional `status=confirmed|pending|unsubscribed`. Export `GET` accepts `fmt=csv|xlsx` and includes confirmed, non-unsubscribed addresses only. There are no admin create/update/delete operations for subscriber rows. |

Frontend screens: `../../Lsmfrontend/src/app/admin/cms/banners/page.tsx`, `featured-sections/page.tsx`, `testimonials/page.tsx`, `partners/page.tsx`, `pages/page.tsx`, `faqs/page.tsx`, `menus/page.tsx`, `inbox/page.tsx`, `subscribers/page.tsx`, and `blog/page.tsx`. Their runtime API behavior remains untested.

Evidence: `apps/cms/views_public.py`, `apps/cms/views_admin.py`, `apps/cms/serializers.py`, `apps/cms/models.py`, and `apps/cms/tests/test_cms.py`; CMS screen sources listed above.

## Public newsletter and sitemap

| Endpoint | Contract and frontend integration |
|---|---|
| `POST /cms/newsletter/subscribe/` | Public; JSON `{email}`; validates and normalizes email, returns HTTP 202 with a non-enumerating detail message, and sends a double-opt-in email. The email link points to `FRONTEND_URL/newsletter/confirm?token=...`. The footer submits this endpoint. |
| `POST /cms/newsletter/confirm/` | Public; JSON `{token}`; HTTP 200 on success or idempotent repeat; invalid/expired token returns HTTP 404. `/newsletter/confirm` shows an explicit confirmation button and submits the token. |
| `POST /cms/newsletter/unsubscribe/` | Public; JSON `{token}` using the signed unsubscribe token; HTTP 200 on success/repeat, HTTP 404 for invalid token. `/newsletter/unsubscribe` provides the confirmation action for links carrying this token. |
| `GET /cms/sitemap/` | Public; no body; returns `{pages, posts, courses}`, each with `slug` and `updated_at`; only published/indexable content is included. `src/app/sitemap.ts` maps these records into the Next.js `/sitemap.xml`. |

These are source-verified but were not exercised against a running backend or email provider.

## Admin: block or reactivate a user

### `POST /admin/users/{id}/block/`

| Contract item | Expected |
|---|---|
| Authentication | Authenticated staff with `user.block` permission |
| Request content type | `application/json` |
| Request body | `{"reason": "..."}`; non-empty after cleaning, maximum 300 characters |
| Success | HTTP 200; `AdminUserListSerializer` representation (`id`, `name`, `email`, `mobile`, `role`, `status`, contact verification timestamps, `date_joined`, `last_login`, `block_reason`) |
| Important effects | Sets status to blocked and revokes existing sessions |
| Invalid body | Empty/missing reason returns HTTP 400 (`reason_required`) |
| Frontend status | The admin UI now collects and sends a trimmed reason; dynamic request/database result is untested |

Evidence: `apps/accounts/views_admin.py`, `apps/accounts/services_admin.py`, `apps/accounts/serializers_admin.py`, and `apps/accounts/tests/test_admin_users.py`. Frontend: `../../Lsmfrontend/src/app/admin/users/page.tsx`.

### `POST /admin/users/{id}/unblock/`

| Contract item | Expected |
|---|---|
| Authentication | Authenticated staff with `user.unblock` permission |
| Request body | None required |
| Success | HTTP 200; `AdminUserListSerializer` representation |
| Accepted current states | `blocked` and `deactivated` |
| Frontend status | The UI now offers Reactivate only for these two states; dynamic result is untested |

## Student: request and inspect a refund

### `POST /orders/items/{item_id}/refund/`

| Contract item | Expected |
|---|---|
| Authentication | Authenticated student; request is scoped to an order item owned by that student |
| Request content type | `application/json` |
| Request body | `{"reason": "..."}`; string, maximum 500 characters, non-empty after trimming |
| Success | HTTP 201; `RefundSerializer`: `id`, `order`, `order_number`, `order_item`, `amount`, `reason`, `status`, `reject_reason`, `failure_reason`, `created_at`, `processed_at` |
| Business validation | Order must be paid/partially refunded and within the configured refund window; progress and available refundable amount are checked; one open refund per item |
| Frontend status | UI now submits the reason, presents response history, hides duplicate open requests, and refreshes both lists; eligibility and persistence are untested |

### `GET /refunds/` and `GET /orders/`

Both are authenticated list views. Order records include `items` with `id`, `title`, and server-calculated `refundable` amount. Refund records use the serializer above. The frontend accepts either a raw list or a paginated `{count, next, previous, results}` shape using `listResults()`.

Evidence: `apps/commerce/views.py`, `apps/commerce/serializers.py`, `apps/commerce/refunds.py`, `apps/commerce/models.py`. Frontend: `../../Lsmfrontend/src/app/student/payments/page.tsx`.

## Teacher: assignment publish and attachment upload

### `POST /teacher/assignments/{id}/actions/{publish|unpublish}/`

| Contract item | Expected |
|---|---|
| Authentication | Authenticated teacher authorized for the assignment/course |
| Request body | Empty JSON object accepted |
| Success | HTTP 200; `AssignmentTeacherSerializer`, including assignment fields, attachments, rubric, and submission count |
| Frontend status | Existing request retained; publish/unpublish now show busy state and surface API errors; runtime-unverified |

### `POST /teacher/assignments/{id}/attachments/`

| Contract item | Expected |
|---|---|
| Authentication | Authenticated teacher authorized for the assignment/course |
| Request content type | `multipart/form-data` |
| Request body | File field named `file` |
| Success | HTTP 201; `AttachmentSerializer` with `id`, `original_name`, and signed `url` |
| Validation | Upload validation is applied; at most 10 attachments per assignment |
| Frontend status | Existing multipart request retained; now displays upload state/errors and clears the file input so a failed upload can be retried; runtime-unverified |

Evidence: `apps/assessments/views_teacher.py`, `apps/assessments/serializers.py`, and `apps/assessments/authoring.py`. Frontend: `../../Lsmfrontend/src/app/teacher/assignments/page.tsx`.

## Admin: additional role assignments

### `GET /admin/users/{id}/roles/`

| Contract item | Expected |
|---|---|
| Authentication | Authenticated administrator with `role.assign` |
| Success | HTTP 200; `{"roles": ["role_code", ...]}` containing the user's additional role assignments (not their primary account role) |
| Frontend status | Used to prepopulate the full-replacement role assignment form; runtime-unverified |

### `PUT /admin/users/{id}/roles/`

| Contract item | Expected |
|---|---|
| Request body | `{"roles": ["role_code", ...]}`; the submitted list replaces the user's additional role assignments |
| Success | HTTP 200; `{"roles": ["role_code", ...]}` |
| Guardrails | Self-assignment, unknown roles, and permission grants the actor does not hold are rejected by the backend |

Evidence: `apps/rbac/views.py`, `apps/rbac/services.py`. Frontend: `../../Lsmfrontend/src/app/admin/users/page.tsx`.

## Course catalogue and administration

| Endpoint | Contract and frontend integration |
|---|---|
| `GET /courses/suggest/?q=...` | Public; `q` shorter than 2 characters returns `[]`; otherwise returns up to 8 `{title, slug}` matches. `/courses` calls this after a short debounce and displays result, empty, loading, and error states. |
| `GET /admin/courses/` | Authenticated staff with `course.view`; supports backend search and status filters. Admin course management lists and filters these records. |
| `POST /admin/courses/create/` | Requires `course.create`; `CourseWriteSerializer` fields plus `teacher` (approved active teacher user ID). Frontend selects a teacher and submits editable course metadata, tags, pricing, sale window, and completion rules. |
| `GET/PATCH/DELETE /admin/courses/{id}/` | Granular `course.view/update/delete` permissions. PATCH uses writable `CourseWriteSerializer` fields; GET includes enrollment impact. DELETE soft-deletes and is rejected for live courses or courses with enrollment/order history. Frontend exposes edit and guarded delete. |
| `POST /admin/courses/{id}/review/` | Request `{decision: approve|reject|request_changes, comments?}`; non-approval decisions require comments. Admin UI requires feedback for rejection/change requests and recognizes backend status `pending`. |
| `POST /admin/courses/{id}/flags/` | Requires `course.feature`; accepts optional `is_featured` and `is_trending` booleans. |
| `POST /admin/courses/{id}/actions/{action}/` | Actions are `unpublish`, `archive`, `restore`, and `duplicate`; optional `{reason}`. Granular publish/archive/update/create permissions apply. |

Evidence: `apps/catalog/views_public.py`, `apps/catalog/views_admin.py`, `apps/catalog/serializers.py`, and `apps/catalog/services.py`. Frontend: `../../Lsmfrontend/src/app/courses/page.tsx` and `../../Lsmfrontend/src/app/admin/courses/page.tsx`.

## Assessment learner workflows

| Endpoint | Contract and frontend integration |
|---|---|
| `GET /attempts/{id}/palette/` | Owner-only; returns `{attempt, status, palette:[{position, answered, marked_for_review}], answered, marked_for_review, total}`. Attempt screen displays question navigation and reloads the palette after saving an answer. |
| `POST /attempts/{id}/events/` | Owner-only; body `{kind}` where kind is one of `tab_blur`, `fullscreen_exit`, `copy`, `paste`, `ip_change`, or `devtools`. Attempt screen reports supported tab-visibility, fullscreen-exit, copy, and paste events. |
| `GET /attempts/{id}/result/` | Owner-only; returns attempt payload after submission; returns `409 attempt_in_progress` while active. The attempt screen retrieves this endpoint after submit. |
| `GET /quizzes/{id}/compare/` | Owner-only; returns graded attempt history and personal best/latest/improvement. Cohort average and percentile remain null until the backend minimum cohort threshold is met. `/student/quizzes/compare/{id}` displays these results and the threshold state. |

Evidence: `apps/assessments/views_student.py` and `apps/assessments/quiz.py`. Frontend: `../../Lsmfrontend/src/app/student/quizzes/page.tsx`, `../../Lsmfrontend/src/app/student/quizzes/attempt/[id]/page.tsx`, and `../../Lsmfrontend/src/app/student/quizzes/compare/[id]/page.tsx`.

## Teacher roster and report-export status

| Endpoint | Contract and frontend integration |
|---|---|
| `POST /teacher/courses/{course_id}/students/{enrollment_id}/remove/` | Course owner/co-instructor with content-management permission; requires `{reason}` (non-empty, max 300 characters); revokes the enrollment and returns `{id, status}`. The student roster requires a reason and a confirmation before submitting. |
| `GET /admin/reports/exports/{id}/` | Authenticated admin; owner-only job detail returning export status and a signed download URL while ready. Recent export rows can refresh this endpoint to display a newly available download. |

Evidence: `apps/enrollments/views_teacher.py` and `apps/reports/views.py`. Frontend: `../../Lsmfrontend/src/app/teacher/students/page.tsx` and `../../Lsmfrontend/src/app/admin/reports/page.tsx`.

## Remaining contract work

No HTTP method/payload/response contract is asserted for every remaining backend operation in this document. The prior OpenAPI generation identified 520 method operations across 377 URL shapes; later endpoint additions mean the schema must be regenerated for a current count. Generated schemas and source comparisons are not runtime verification. The current route-reference scan is summarized in [FRONTEND_API_COVERAGE_GAPS.md](./FRONTEND_API_COVERAGE_GAPS.md); executable API tests still require a safe isolated test environment.
