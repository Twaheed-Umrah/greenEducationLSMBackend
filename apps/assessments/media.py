"""Private-file resolvers for the signed media endpoint. Access is re-validated on every request (see apps.catalog.media)."""
from apps.catalog.media import register_resolver
from apps.rbac.services import user_has_perm

from .access import can_author, can_grade


def _question_media(field):
    def resolve(user, oid):
        from .models import AttemptQuestion, Question

        if user is None:
            return None
        q = Question.objects.select_related("course__teacher").filter(pk=oid).first()
        f = getattr(q, field, None) if q else None
        if not q or not f:
            return None
        if q.owner_id == user.pk or (q.course_id and can_author(user, q.course)) or user_has_perm(user, "question.view"):
            return f
        if AttemptQuestion.objects.filter(question_id=oid, attempt__user=user).exclude(attempt__status="reset").exists():
            return f  # the learner was served this question
        return None
    return resolve


def _assignment_attachment(user, oid):
    from apps.enrollments.services import has_access

    from .models import AssignmentAttachment

    if user is None:
        return None
    att = AssignmentAttachment.objects.select_related("assignment__course__teacher").filter(pk=oid).first()
    if not att:
        return None
    a = att.assignment
    if can_author(user, a.course) or can_grade(user, a.course) or user_has_perm(user, "assignment.view"):
        return att.file
    if a.is_published and not a.course.deleted_at and has_access(user, a.course):
        return att.file
    return None


def _submission_file(user, oid):
    from .models import SubmissionFile

    if user is None:
        return None
    f = SubmissionFile.objects.select_related("submission__assignment__course__teacher").filter(pk=oid).first()
    if not f:
        return None
    s = f.submission
    if s.user_id == user.pk or can_grade(user, s.assignment.course) or user_has_perm(user, "submission.view"):
        return f.file
    return None


register_resolver("question_image", _question_media("image"))
register_resolver("question_audio", _question_media("audio"))
register_resolver("assignment_attachment", _assignment_attachment)
register_resolver("submission_file", _submission_file)
