"""Learner tools: notes, bookmarks, highlights and course discussions. Access is always decided here, never by the view alone."""
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.catalog.models import Course, CourseStaff, Lesson
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.enrollments import progress
from apps.enrollments.models import Enrollment
from apps.enrollments.services import effective_access
from apps.rbac.services import user_has_perm

from .models import ContentReport, Discussion, Reply, Upvote

LIVE = ("active", "completed")
MAX_NOTES_PER_LESSON = 500
MAX_BOOKMARKS_PER_LESSON = 100
MAX_HIGHLIGHTS_PER_LESSON = 500


# ------------------------------------------------------------------ access
def learner_enrollment(user, course_id):
    enr = Enrollment.objects.filter(user=user, course_id=course_id, status__in=LIVE, course__deleted_at__isnull=True).order_by("-created_at").first()
    return enr if enr and effective_access(enr) else None


def open_lesson_for(user, lesson_id) -> Lesson:
    """A lesson the learner may currently open (enrolled, access not ended, not locked). Anything else is a 404 so ids cannot be probed."""
    lesson = Lesson.objects.select_related("section").filter(pk=lesson_id, is_active=True, section__is_active=True, section__course__deleted_at__isnull=True).first()
    if not lesson:
        raise NotFound()
    enr = learner_enrollment(user, lesson.section.course_id)
    if not enr or progress.lesson_lock(enr, lesson):
        raise NotFound()
    return lesson


def _check_position(lesson, position):
    if lesson.duration_seconds and position > lesson.duration_seconds:
        raise ServiceError("The position is beyond the end of the lesson.", "validation_error", 400, {"position_seconds": ["Beyond the end of the lesson."]})


def check_lesson_position(lesson, position):
    _check_position(lesson, position)


def enforce_cap(qs, cap, what):
    if qs.count() >= cap:
        raise Conflict(f"You have reached the limit of {cap} {what} for this lesson.", "limit_reached")


# ------------------------------------------------------------------ discussions
class Access:
    """What the caller may do in a course's discussion board. role: learner | staff | moderator."""

    def __init__(self, role, course):
        self.role, self.course = role, course

    @property
    def can_moderate(self):
        return self.role in ("staff", "moderator")

    @property
    def can_post(self):
        return self.role in ("learner", "staff")


def discussion_access(user, course_id) -> Access:
    """Course learner (live access), course staff (owner / CourseStaff) or a platform moderator (content.moderate). Otherwise a 404."""
    course = Course.objects.filter(pk=course_id, deleted_at__isnull=True).first()
    if not course:
        raise NotFound()
    if course.teacher_id == user.pk or CourseStaff.objects.filter(course=course, user=user).exists():
        return Access("staff", course)
    if user.role == "student" and learner_enrollment(user, course.pk):
        return Access("learner", course)
    if user.role in ("super_admin", "admin", "sub_admin", "support") and user_has_perm(user, "content.moderate"):
        return Access("moderator", course)
    raise NotFound()


def get_discussion(user, pk):
    d = Discussion.objects.select_related("user", "course", "lesson").filter(pk=pk).first()
    if not d:
        raise NotFound()
    access = discussion_access(user, d.course_id)
    if d.is_hidden and not access.can_moderate:
        raise NotFound()
    return d, access


def get_reply(user, pk):
    r = Reply.objects.select_related("user", "discussion__course", "discussion__user").filter(pk=pk).first()
    if not r:
        raise NotFound()
    access = discussion_access(user, r.discussion.course_id)
    if (r.is_hidden or r.discussion.is_hidden) and not access.can_moderate:
        raise NotFound()
    return r, access


def require_post(access):
    if not access.can_post:
        raise Forbidden("Moderators can read and moderate but not post in this board.", "read_only")


def recount(discussion_id):
    n = Reply.objects.filter(discussion_id=discussion_id, is_hidden=False).count()
    Discussion.objects.filter(pk=discussion_id).update(reply_count=n)


def recount_upvotes(*, discussion=None, reply=None):
    if discussion:
        Discussion.objects.filter(pk=discussion.pk).update(upvote_count=Upvote.objects.filter(discussion=discussion).count())
    else:
        Reply.objects.filter(pk=reply.pk).update(upvote_count=Upvote.objects.filter(reply=reply).count())


def create_discussion(user, access, title, body, lesson_id=None) -> Discussion:
    require_post(access)
    lesson = None
    if lesson_id:
        lesson = Lesson.objects.filter(pk=lesson_id, section__course=access.course, is_active=True).first()
        if not lesson:
            raise ServiceError("That lesson is not part of this course.", "validation_error", 400, {"lesson": ["Not part of this course."]})
    return Discussion.objects.create(course=access.course, lesson=lesson, user=user, title=title, body=body)


def create_reply(user, discussion, access, body) -> Reply:
    require_post(access)
    if discussion.is_hidden:
        raise NotFound()
    with transaction.atomic():
        r = Reply.objects.create(discussion=discussion, user=user, body=body)
        recount(discussion.pk)
    return r


def set_upvote(user, *, discussion=None, reply=None, on=True) -> bool:
    """Idempotent: PUT twice = one vote, DELETE twice = no vote. Returns whether the vote now exists."""
    target = discussion or reply
    if target.user_id == user.pk:
        raise Conflict("You cannot vote on your own post.", "own_content")
    kw = {"discussion": discussion} if discussion else {"reply": reply}
    with transaction.atomic():
        if on:
            try:
                with transaction.atomic():
                    Upvote.objects.get_or_create(user=user, **kw)
            except IntegrityError:
                pass
        else:
            Upvote.objects.filter(user=user, **kw).delete()
        recount_upvotes(discussion=discussion, reply=reply)
    return on


def mark_answer(user, reply, access, on=True):
    d = reply.discussion
    if not (access.can_moderate or d.user_id == user.pk):
        raise Forbidden("Only the asker or the course staff can mark an answer.")
    if reply.is_hidden:
        raise Conflict("A hidden reply cannot be the answer.", "invalid_state")
    with transaction.atomic():
        Reply.objects.filter(discussion=d).update(is_answer=False)
        if on:
            Reply.objects.filter(pk=reply.pk).update(is_answer=True)
        Discussion.objects.filter(pk=d.pk).update(is_resolved=on)


def set_flag(user, d, access, field, value):
    """pin: moderators only. resolve: asker or moderators."""
    if field == "is_pinned" and not access.can_moderate:
        raise Forbidden("Only the course staff can pin discussions.")
    if field == "is_resolved" and not (access.can_moderate or d.user_id == user.pk):
        raise Forbidden("Only the asker or the course staff can change this.")
    Discussion.objects.filter(pk=d.pk).update(**{field: value})
    setattr(d, field, value)


def report(user, access, *, discussion=None, reply=None, reason, details):
    target = discussion or reply
    if target.user_id == user.pk:
        raise Conflict("You cannot report your own post.", "own_content")
    kw = {"discussion": discussion} if discussion else {"reply": reply}
    try:
        with transaction.atomic():
            ContentReport.objects.create(reporter=user, reason=reason, details=details, **kw)
        return True
    except IntegrityError:
        return False   # already reported by this user: idempotent


def moderate(actor, access, *, discussion=None, reply=None, hide=True):
    """Hide / restore. Hiding also closes the open reports against the item as actioned."""
    if not access.can_moderate:
        raise Forbidden("Only the course staff or a moderator can do this.")
    target = discussion or reply
    with transaction.atomic():
        target.is_hidden = hide
        target.save(update_fields=["is_hidden", "updated_at"])
        if reply:
            recount(reply.discussion_id)
        if hide:
            qs = ContentReport.objects.filter(status="open", **({"discussion": discussion} if discussion else {"reply": reply}))
            qs.update(status="actioned", resolved_by=actor, resolved_at=timezone.now())
    log_action(actor, "content.hide" if hide else "content.restore", target, course=access.course.pk, by=access.role)
    return target


def resolve_report(actor, rep: ContentReport, access, decision):
    if not access.can_moderate:
        raise Forbidden("Only the course staff or a moderator can do this.")
    if rep.status != "open":
        raise Conflict("This report was already handled.", "already_resolved")
    if decision == "hide":
        moderate(actor, access, discussion=rep.discussion, reply=rep.reply, hide=True)
        rep.refresh_from_db()
        return rep
    rep.status, rep.resolved_by, rep.resolved_at = "dismissed", actor, timezone.now()
    rep.save(update_fields=["status", "resolved_by", "resolved_at", "updated_at"])
    log_action(actor, "content.report_dismissed", rep, course=access.course.pk)
    return rep
