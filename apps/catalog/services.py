"""Course lifecycle, curriculum structure, pricing and reviews. All state changes go through here so rules live in one place."""
import logging
import math
from decimal import Decimal

from django.db import transaction
from django.db.models import Avg, Count, F, Sum
from django.utils import timezone
from django.utils.text import slugify

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.rbac.services import user_has_perm

from .models import Course, CourseStaff, CourseVersion, Lesson, RegionalPrice, Review, Section, Wishlist

logger = logging.getLogger(__name__)

TRANSITIONS = {
    "draft": {"pending", "archived"},
    "pending": {"published", "changes_requested", "rejected", "draft"},
    "changes_requested": {"pending", "draft", "archived"},
    "rejected": {"draft", "archived"},
    "published": {"unpublished", "archived"},
    "unpublished": {"published", "draft", "archived", "pending"},
    "archived": {"draft"},
}


def assert_transition(course: Course, target: str):
    if target not in TRANSITIONS.get(course.status, set()):
        raise Conflict(f"A {course.status.replace('_', ' ')} course cannot move to {target.replace('_', ' ')}.", "invalid_transition")


def unique_slug(model, text: str, field: str = "slug", max_len: int = 100) -> str:
    base = (slugify(text) or "item")[:max_len].strip("-") or "item"
    slug, n = base, 2
    while model.objects.filter(**{field: slug}).exists():
        suffix = f"-{n}"
        slug, n = f"{base[:max_len - len(suffix)]}{suffix}", n + 1
    return slug


def can_manage_course(user, course: Course, content: bool = True) -> bool:
    """Owner always; admins with course.update; co-instructors/assistants per their flags."""
    if not user or not user.pk:
        return False
    if user_has_perm(user, "course.update"):
        return True
    if course.teacher_id == user.pk:
        return True
    staff = CourseStaff.objects.filter(course=course, user=user).first()
    if not staff:
        return False
    return staff.can_edit_content if content else True


# ------------------------------------------------------------------ snapshots / versions
def snapshot_course(course: Course) -> dict:
    sections = []
    for s in course.sections.filter(is_active=True).prefetch_related("lessons"):
        sections.append({"id": s.pk, "title": s.title, "position": s.position,
                         "lessons": [{"id": l.pk, "title": l.title, "type": l.type, "position": l.position, "duration_seconds": l.duration_seconds,
                                      "is_preview": l.is_preview, "is_mandatory": l.is_mandatory} for l in s.lessons.all() if l.is_active]})
    return {"title": course.title, "subtitle": course.subtitle, "description": course.description, "level": course.level, "language": course.language,
            "price": str(course.price), "discount_price": str(course.discount_price) if course.discount_price is not None else None,
            "validity_days": course.validity_days, "category": course.category_id, "tags": list(course.tags.values_list("slug", flat=True)),
            "completion": {"min_progress": course.completion_min_progress, "min_quiz_percent": course.completion_min_quiz_percent,
                           "require_assignments": course.completion_require_assignments, "require_final_exam": course.completion_require_final_exam},
            "sections": sections}


def touch_structure(course: Course, user, note: str = "") -> Course:
    """Records a snapshot. A published course gets a new version number on every edit (edits go live immediately); other states keep
    refreshing the current version's snapshot so drafts don't create noise. Existing enrollments keep their frozen rules."""
    with transaction.atomic():
        c = Course.objects.select_for_update().get(pk=course.pk)
        if c.status == "published":
            c.version += 1
            c.save(update_fields=["version", "updated_at"])
        CourseVersion.objects.update_or_create(course=c, number=c.version, defaults={"snapshot": snapshot_course(c), "note": note[:200], "created_by": user})
        refresh_duration(c)
    course.version = c.version
    return course


# ------------------------------------------------------------------ approval workflow
def _readiness_problems(course: Course) -> list[str]:
    problems = []
    if not course.title.strip():
        problems.append("Add a title.")
    if len((course.description or "").strip()) < 30:
        problems.append("Write a description of at least 30 characters.")
    if not course.category_id:
        problems.append("Choose a category.")
    lessons = Lesson.objects.filter(section__course=course, section__is_active=True, is_active=True)
    if not lessons.exists():
        problems.append("Add at least one section with one lesson.")
    elif not lessons.filter(is_mandatory=True).exists():
        problems.append("At least one lesson must be mandatory.")
    return problems


@transaction.atomic
def submit_for_approval(actor, course: Course) -> Course:
    c = Course.objects.select_for_update().get(pk=course.pk)
    if c.deleted_at:
        raise NotFound()
    if c.teacher_id == actor.pk or not user_has_perm(actor, "course.update"):
        profile = getattr(c.teacher, "teacher_profile", None)
        if not profile or profile.approval_status != "approved":
            raise Forbidden("Your teacher account must be approved before you can submit courses.", "teacher_not_approved")
    if c.status not in ("draft", "changes_requested", "unpublished"):
        raise Conflict("Only draft, changes-requested or unpublished courses can be submitted.", "invalid_transition")
    problems = _readiness_problems(c)
    if problems:
        raise ServiceError("The course is not ready for review.", "course_incomplete", 400, {"problems": problems})
    c.status, c.submitted_at = "pending", timezone.now()
    c.save(update_fields=["status", "submitted_at", "updated_at"])
    log_action(actor, "course.submit", c)
    try:
        from apps.engagement.notifications import notify_permission_holders

        notify_permission_holders("course.approve", "course_submitted", {"course": c.title}, dedupe_key=f"course_submitted:{c.pk}:{int(c.submitted_at.timestamp())}")
    except Exception:
        logger.exception("could not notify approvers")
    return c


@transaction.atomic
def withdraw_submission(actor, course: Course) -> Course:
    c = Course.objects.select_for_update().get(pk=course.pk)
    if c.status != "pending":
        raise Conflict("Only a pending submission can be withdrawn.", "invalid_transition")
    c.status = "draft"
    c.save(update_fields=["status", "updated_at"])
    log_action(actor, "course.withdraw", c)
    return c


DECISIONS = {"approve": ("published", "course.approve"), "reject": ("rejected", "course.reject"), "request_changes": ("changes_requested", "course.reject")}


@transaction.atomic
def review_course(actor, course: Course, decision: str, comments: str = "") -> Course:
    if decision not in DECISIONS:
        raise ServiceError("Unknown decision.", "invalid_decision", 400)
    target, perm = DECISIONS[decision]
    if not user_has_perm(actor, perm):
        raise Forbidden("You do not have permission for this decision.", "permission_denied")
    c = Course.objects.select_for_update().select_related("teacher").get(pk=course.pk)
    if c.status != "pending":
        raise Conflict("Only courses awaiting approval can be reviewed.", "invalid_transition")
    if decision != "approve" and not (comments or "").strip():
        raise ServiceError("Please explain your decision to the teacher.", "comments_required", 400)
    if decision == "approve":
        problems = _readiness_problems(c)
        if problems:
            raise ServiceError("The course is no longer complete.", "course_incomplete", 400, {"problems": problems})
        c.published_at = c.published_at or timezone.now()
        c.version += 1
    c.status, c.review_comments = target, (comments or "")[:2000]
    c.save()
    if decision == "approve":
        CourseVersion.objects.update_or_create(course=c, number=c.version, defaults={"snapshot": snapshot_course(c), "note": "published", "created_by": actor})
        refresh_duration(c)
    log_action(actor, f"course.{decision}", c, comments=c.review_comments)
    try:
        from apps.engagement.notifications import notify

        notify(c.teacher, "course_review", {"course": c.title, "decision": decision.replace("_", " "), "comments": c.review_comments},
               dedupe_key=f"course_review:{c.pk}:{c.version}:{decision}:{int(timezone.now().timestamp())}")
    except Exception:
        logger.exception("could not notify teacher")
    return c


def _simple_transition(actor, course, target, action, reason=""):
    with transaction.atomic():
        c = Course.objects.select_for_update().get(pk=course.pk)
        assert_transition(c, target)
        c.status = target
        c.save(update_fields=["status", "updated_at"])
        log_action(actor, action, c, reason=reason)
    return c


def unpublish(actor, course: Course, reason: str = "") -> Course:
    """Hides the course from the catalogue. Existing students keep access (enrollments are untouched)."""
    return _simple_transition(actor, course, "unpublished", "course.unpublish", reason)


def archive(actor, course: Course, reason: str = "") -> Course:
    return _simple_transition(actor, course, "archived", "course.archive", reason)


def restore_to_draft(actor, course: Course) -> Course:
    return _simple_transition(actor, course, "draft", "course.restore")


def enrollment_impact(course: Course) -> dict:
    from apps.enrollments.models import Enrollment

    qs = Enrollment.objects.filter(course=course)
    return {"active_enrollments": qs.filter(status="active").count(), "completed_enrollments": qs.filter(status="completed").count(),
            "total_enrollments": qs.count(), "paid_order_items": course.order_items.filter(order__status="paid").count()}


@transaction.atomic
def delete_course(actor, course: Course):
    """A course that anyone enrolled in or paid for can never be deleted - archive it instead."""
    c = Course.objects.select_for_update().get(pk=course.pk)
    impact = enrollment_impact(c)
    if impact["total_enrollments"] or c.order_items.exists():
        raise Conflict("This course has enrollments or orders and cannot be deleted. Archive it instead.", "course_in_use", details=impact)
    if c.status in ("published", "pending"):
        raise Conflict("Unpublish the course before deleting it.", "course_live")
    c.deleted_at = timezone.now()
    c.save(update_fields=["deleted_at", "updated_at"])
    log_action(actor, "course.delete", c)


# ------------------------------------------------------------------ curriculum
def _has_progress(**flt) -> bool:
    from apps.enrollments.models import LessonProgress

    return LessonProgress.objects.filter(**flt).exists()


def _recalc_later(course_id):
    def run():
        try:
            from .tasks import recalc_course_progress

            recalc_course_progress.delay(course_id)
        except Exception:
            logger.exception("could not queue progress recalculation")

    transaction.on_commit(run)


@transaction.atomic
def reorder_sections(actor, course: Course, ids: list[int]):
    current = set(course.sections.filter(is_active=True).values_list("pk", flat=True))
    if len(ids) != len(set(ids)) or set(ids) != current:
        raise ServiceError("Provide every active section id exactly once.", "invalid_order", 400)
    for pos, pk in enumerate(ids):
        Section.objects.filter(pk=pk, course=course).update(position=pos)
    touch_structure(course, actor, "sections reordered")


@transaction.atomic
def reorder_lessons(actor, section: Section, ids: list[int]):
    current = set(section.lessons.filter(is_active=True).values_list("pk", flat=True))
    if len(ids) != len(set(ids)) or set(ids) != current:
        raise ServiceError("Provide every active lesson id exactly once.", "invalid_order", 400)
    for pos, pk in enumerate(ids):
        Lesson.objects.filter(pk=pk, section=section).update(position=pos)
    touch_structure(section.course, actor, "lessons reordered")


@transaction.atomic
def move_lesson(actor, lesson: Lesson, target: Section, position: int):
    if target.course_id != lesson.section.course_id:
        raise ServiceError("A lesson can only be moved within its own course.", "cross_course_move", 400)
    old_section = lesson.section
    siblings = [l for l in target.lessons.filter(is_active=True).exclude(pk=lesson.pk).order_by("position", "id")]
    position = max(0, min(position, len(siblings)))
    siblings.insert(position, lesson)
    lesson.section = target
    lesson.save(update_fields=["section", "updated_at"])
    for pos, l in enumerate(siblings):
        Lesson.objects.filter(pk=l.pk).update(position=pos, section=target)
    if old_section.pk != target.pk:
        for pos, l in enumerate(old_section.lessons.filter(is_active=True).order_by("position", "id")):
            Lesson.objects.filter(pk=l.pk).update(position=pos)
    touch_structure(target.course, actor, "lesson moved")


@transaction.atomic
def delete_lesson(actor, lesson: Lesson) -> str:
    """Returns 'deleted' or 'hidden'. Lessons with learner progress are hidden so history and certificates stay intact."""
    course = lesson.section.course
    Lesson.objects.filter(prerequisite=lesson).update(prerequisite=None)  # never leave learners locked behind a removed lesson
    if _has_progress(lesson=lesson):
        Lesson.objects.filter(pk=lesson.pk).update(is_active=False)
        result = "hidden"
    else:
        lesson.delete()
        result = "deleted"
    log_action(actor, "lesson.delete", None, lesson=lesson.pk, course=course.pk, result=result)
    touch_structure(course, actor, f"lesson {result}")
    _recalc_later(course.pk)
    return result


@transaction.atomic
def delete_section(actor, section: Section) -> str:
    course = section.course
    lesson_ids = list(section.lessons.values_list("pk", flat=True))
    Lesson.objects.filter(prerequisite_id__in=lesson_ids).exclude(section=section).update(prerequisite=None)
    if _has_progress(lesson_id__in=lesson_ids):
        Section.objects.filter(pk=section.pk).update(is_active=False)
        Lesson.objects.filter(section=section).update(is_active=False)
        result = "hidden"
    else:
        section.delete()
        result = "deleted"
    log_action(actor, "section.delete", None, section=section.pk, course=course.pk, result=result)
    touch_structure(course, actor, f"section {result}")
    _recalc_later(course.pk)
    return result


@transaction.atomic
def duplicate_course(actor, course: Course, new_teacher=None) -> Course:
    """Copies details and curriculum into a new DRAFT. Enrollments, reviews, quizzes and assignments are not copied."""
    src = Course.objects.get(pk=course.pk)
    new = Course.objects.get(pk=src.pk)
    new.pk = None
    new._state.adding = True
    new.teacher = new_teacher or src.teacher
    new.title = f"{src.title} (Copy)"[:200]
    new.slug = unique_slug(Course, new.title, max_len=200)
    new.status, new.version, new.published_at, new.submitted_at, new.review_comments = "draft", 1, None, None, ""
    new.rating_avg, new.rating_count, new.enrolled_count = Decimal("0"), 0, 0
    new.is_featured = new.is_trending = False
    new.deleted_at = None
    new.save()
    new.tags.set(src.tags.all())
    for f in src.faqs.all():
        new.faqs.create(question=f.question, answer=f.answer, position=f.position)
    for rp in src.regional_prices.all():
        RegionalPrice.objects.create(course=new, country=rp.country, price=rp.price)
    lesson_map = {}
    for s in src.sections.filter(is_active=True):
        ns = Section.objects.create(course=new, title=s.title, description=s.description, position=s.position)
        for l in s.lessons.filter(is_active=True):
            old_id = l.pk
            l.pk, l._state.adding = None, True
            l.section, l.quiz, l.assignment, l.live_class = ns, None, None, None
            l.save()
            lesson_map[old_id] = l.pk
    for old_id, new_id in lesson_map.items():
        pre = Lesson.objects.filter(pk=old_id).values_list("prerequisite_id", flat=True).first()
        if pre in lesson_map:
            Lesson.objects.filter(pk=new_id).update(prerequisite_id=lesson_map[pre])
    touch_structure(new, actor, f"duplicated from #{src.pk}")
    log_action(actor, "course.duplicate", new, source=src.pk)
    return new


# ------------------------------------------------------------------ pricing
def unit_price(course: Course, country: str | None = None) -> Decimal:
    """What one learner pays before discounts/tax. A regional price, when set for the country, replaces the sale price."""
    if country:
        rp = RegionalPrice.objects.filter(course=course, country=country.upper()).first()
        if rp:
            return rp.price
    return course.current_price


# ------------------------------------------------------------------ reviews / wishlist
def refresh_rating(course: Course):
    agg = Review.objects.filter(course=course, status="published").aggregate(avg=Avg("rating"), n=Count("id"))
    avg = Decimal(str(agg["avg"] or 0)).quantize(Decimal("0.01"))
    Course.objects.filter(pk=course.pk).update(rating_avg=avg, rating_count=agg["n"])


def refresh_duration(course: Course):
    secs = Lesson.objects.filter(section__course=course, section__is_active=True, is_active=True).aggregate(t=Sum("duration_seconds"))["t"] or 0
    Course.objects.filter(pk=course.pk).update(duration_minutes=math.ceil(secs / 60))


@transaction.atomic
def upsert_review(user, course: Course, rating: int, comment: str = ""):
    from apps.enrollments.models import Enrollment
    from apps.site_config.services import review_min_progress

    enr = Enrollment.objects.filter(user=user, course=course, status__in=("active", "completed")).first()
    if not enr:
        raise Forbidden("Only enrolled students can review this course.", "not_enrolled")
    if enr.progress_percent < review_min_progress():
        raise Forbidden(f"Complete at least {review_min_progress()}% of the course to leave a review.", "progress_too_low")
    review, created = Review.objects.select_for_update().get_or_create(course=course, user=user, defaults={"rating": rating, "comment": comment})
    if not created:
        review.rating, review.comment = rating, comment
        review.save(update_fields=["rating", "comment", "updated_at"])
    refresh_rating(course)
    return review, created


@transaction.atomic
def delete_review(actor, review: Review):
    if review.user_id != actor.pk and not user_has_perm(actor, "review.delete"):
        raise Forbidden("You cannot delete this review.", "permission_denied")
    course = review.course
    review.delete()
    refresh_rating(course)
    if review.user_id != actor.pk:
        log_action(actor, "review.delete", None, course=course.pk)


@transaction.atomic
def reply_to_review(actor, review: Review, reply: str) -> Review:
    review.reply, review.replied_at, review.replied_by = reply, timezone.now(), actor
    review.save(update_fields=["reply", "replied_at", "replied_by", "updated_at"])
    return review


@transaction.atomic
def moderate_review(actor, review: Review, status: str) -> Review:
    if status not in ("published", "hidden"):
        raise ServiceError("Invalid status.", "invalid_status", 400)
    review.status = status
    review.save(update_fields=["status", "updated_at"])
    refresh_rating(review.course)
    log_action(actor, "review.moderate", review, status=status)
    return review


def toggle_wishlist(user, course: Course, on: bool) -> bool:
    if on:
        Wishlist.objects.get_or_create(user=user, course=course)
    else:
        Wishlist.objects.filter(user=user, course=course).delete()
    return on
