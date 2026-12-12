"""Assignment submissions, grading (rubric + late penalty + optimistic locking), resubmission and extensions."""
import logging
import os
import re
from decimal import Decimal, InvalidOperation
from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.common.sanitize import clean_text
from apps.common.uploads import validate_upload

from .access import can_grade
from .models import Assignment, AssignmentExtension, GradeHistory, RubricCriterion, RubricScore, Submission, SubmissionComment, SubmissionFile
from .quiz import can_override, learner_enrollment

logger = logging.getLogger(__name__)
Q2 = Decimal("0.01")
MAX_FILES = 10
MAX_TEXT = 50_000
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".mkv"}
GITHUB_HOSTS = {"github.com", "www.github.com", "gist.github.com"}
DRIVE_HOSTS = {"drive.google.com", "docs.google.com"}
DRIVE_PATH = re.compile(r"/(file/d/|folders/|document/d/|presentation/d/|spreadsheets/d/|drive/folders/)[\w-]+|/open$|/uc$")


def effective_due(assignment: Assignment, user):
    ext = AssignmentExtension.objects.filter(assignment=assignment, user=user).first()
    return ext.new_due_at if ext else assignment.due_at


def validate_link(url: str) -> tuple[str, str]:
    """Returns (clean_url, provider). Accepts http(s) links with a real hostname; GitHub and Google Drive/Docs links must point at a resource."""
    url = (url or "").strip()
    if not url:
        return "", ""
    if len(url) > 500 or any(c.isspace() for c in url):
        raise ServiceError("Enter a valid link (up to 500 characters, no spaces).", "invalid_link", 400)
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        raise ServiceError("Enter a valid link.", "invalid_link", 400)
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise ServiceError("Links must be http(s) URLs without credentials.", "invalid_link", 400)
    try:
        ip_address(host)
        raise ServiceError("Links must use a domain name, not an IP address.", "invalid_link", 400)
    except ValueError:
        pass
    if "." not in host or host.endswith(".local") or host == "localhost":
        raise ServiceError("Enter a public link.", "invalid_link", 400)
    segments = [x for x in parts.path.split("/") if x]
    if host in GITHUB_HOSTS:
        if len(segments) < (1 if host == "gist.github.com" else 2):
            raise ServiceError("GitHub links must point to a repository, gist or file.", "invalid_github_link", 400)
        return url, "github"
    if host in DRIVE_HOSTS:
        if not DRIVE_PATH.search(parts.path) and "id=" not in parts.query:
            raise ServiceError("Google Drive links must point to a file or folder.", "invalid_drive_link", 400)
        return url, "drive"
    return url, "other"


GATE_MESSAGES = {"assignment_closed": "The deadline has passed and late submissions are not accepted.",
                 "resubmission_not_allowed": "You have already submitted this assignment."}


def submission_gate(assignment: Assignment, subs: list, due, now):
    """May the learner create a NEW submission now? Returns (allowed, error_code, is_late, attempt_no). `subs` is ordered by attempt_no."""
    last = subs[-1] if subs else None
    explicit = bool(last and last.status == "resubmit_requested")
    late = bool(due and now > due) and not explicit  # a resubmission the teacher asked for is never late
    if late and assignment.late_policy == "deny":
        return False, "assignment_closed", late, None
    if last and not explicit and not (assignment.allow_resubmission and last.attempt_no - 1 < assignment.max_resubmissions):
        return False, "resubmission_not_allowed", late, None
    return True, None, late, (last.attempt_no + 1 if last else 1)


def _validate_files(assignment: Assignment, files) -> list[tuple]:
    if len(files) > MAX_FILES:
        raise ServiceError(f"At most {MAX_FILES} files.", "too_many_files", 400)
    out = []
    allowed = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in (assignment.allowed_extensions or [])}
    for f in files:
        ext = os.path.splitext(f.name or "")[1].lower()
        if allowed and ext not in allowed:
            raise ServiceError(f"File type {ext or '(none)'} is not allowed for this assignment.", "invalid_file_type", 400)
        cat = "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else "document"
        cap = min(assignment.max_file_mb, settings.UPLOAD_MAX_MB.get(cat, 25))  # a teacher can lower the platform limit, never raise it
        out.append((f, validate_upload(f, cat, max_mb=cap), f.size))
    return out


def _check_content(assignment: Assignment, text, link, files):
    if text and not assignment.allow_text or link and not assignment.allow_link or files and not assignment.allow_files:
        raise ServiceError("This submission type is not accepted for this assignment.", "submission_type_not_allowed", 400)
    if len(text) > MAX_TEXT:
        raise ServiceError(f"Text is too long (limit {MAX_TEXT} characters).", "text_too_long", 400)


def _load_assignment(assignment: Assignment) -> Assignment:
    a = Assignment.objects.select_related("course").filter(pk=assignment.pk).first()
    if not a or not a.is_published or a.course.deleted_at:
        raise NotFound("Assignment not found.")
    return a


def _queue_plagiarism(sub: Submission, assignment: Assignment):
    if not assignment.plagiarism_enabled:
        return
    from .plagiarism import configured

    Submission.objects.filter(pk=sub.pk).update(plagiarism_status="pending" if configured() else "not_configured", plagiarism_score=None)
    if configured():
        from .tasks import check_plagiarism

        transaction.on_commit(lambda: check_plagiarism.delay(sub.pk))


@transaction.atomic
def submit(user, assignment: Assignment, *, text="", link="", files=()) -> Submission:
    assignment = _load_assignment(assignment)
    learner_enrollment(user, assignment.course, lock=True)  # serialises concurrent submits per learner
    text, files = clean_text(text) if text else "", list(files or [])
    link, provider = validate_link(link)
    _check_content(assignment, text, link, files)
    if not (text or link or files):
        raise ServiceError("Submit text, a link or a file.", "empty_submission", 400)
    checked = _validate_files(assignment, files)
    subs = list(Submission.objects.filter(assignment=assignment, user=user).order_by("attempt_no"))
    ok, code, late, attempt_no = submission_gate(assignment, subs, effective_due(assignment, user), timezone.now())
    if not ok:
        raise Conflict(GATE_MESSAGES[code], code)
    try:
        with transaction.atomic():
            sub = Submission.objects.create(assignment=assignment, user=user, attempt_no=attempt_no, text=text, link_url=link, link_provider=provider, is_late=late,
                                            status="late" if late else "submitted")
    except IntegrityError:
        raise Conflict("Your submission was already received.", "duplicate_submission")
    for f, name, size in checked:
        SubmissionFile.objects.create(submission=sub, file=f, original_name=name, size_bytes=size)
    _queue_plagiarism(sub, assignment)
    return sub


@transaction.atomic
def edit_submission(user, submission_id, *, text=None, link=None, files=(), remove_file_ids=()) -> Submission:
    """The learner may amend their latest, not-yet-graded submission until the (effective) deadline."""
    s = Submission.objects.select_for_update().select_related("assignment__course").filter(pk=submission_id, user=user).first()
    if not s:
        raise NotFound("Submission not found.")
    a = _load_assignment(s.assignment)
    learner_enrollment(user, a.course)
    latest = Submission.objects.filter(assignment=a, user=user).aggregate(m=Max("attempt_no"))["m"]
    due = effective_due(a, user)
    if s.attempt_no != latest or s.status != "submitted" or (due and timezone.now() > due):
        raise Conflict("This submission can no longer be edited.", "edit_not_allowed")
    new_text = clean_text(text) if text is not None else s.text
    new_link, provider = validate_link(link) if link is not None else (s.link_url, s.link_provider)
    files = list(files or [])
    keep = s.files.exclude(pk__in=list(remove_file_ids or []))
    if len(files) + keep.count() > MAX_FILES:
        raise ServiceError(f"At most {MAX_FILES} files.", "too_many_files", 400)
    _check_content(a, new_text, new_link if link is not None else "", files)
    checked = _validate_files(a, files)
    if not (new_text or new_link or files or keep.exists()):
        raise ServiceError("A submission cannot be empty.", "empty_submission", 400)
    s.files.filter(pk__in=list(remove_file_ids or [])).delete()
    for f, name, size in checked:
        SubmissionFile.objects.create(submission=s, file=f, original_name=name, size_bytes=size)
    s.text, s.link_url, s.link_provider, s.edited_at = new_text, new_link, provider, timezone.now()
    s.save()
    _queue_plagiarism(s, a)
    return s


def _dec(v, what="Marks") -> Decimal:
    try:
        d = Decimal(str(v)).quantize(Q2)
    except (InvalidOperation, ValueError, TypeError):
        raise ServiceError(f"{what} must be a number.", "invalid_marks", 400)
    if not d.is_finite():
        raise ServiceError(f"{what} must be a number.", "invalid_marks", 400)
    return d


def _rubric_marks(a: Assignment, rubric) -> tuple[Decimal, list]:
    """rubric: {criterion_id: points | {points, comment}}. Every criterion must be scored; weightage = each criterion's max points."""
    crits = {c.pk: c for c in RubricCriterion.objects.filter(assignment=a)}
    scores, got = {}, Decimal("0")
    for cid, v in rubric.items():
        try:
            c = crits.get(int(cid))
        except (TypeError, ValueError):
            c = None
        if not c:
            raise ServiceError("Unknown rubric criterion.", "invalid_rubric", 400)
        pts = _dec(v.get("points") if isinstance(v, dict) else v, "Rubric points")
        if pts < 0 or pts > c.max_points:
            raise ServiceError(f"Points for '{c.title}' must be between 0 and {c.max_points}.", "invalid_rubric", 400)
        scores[c.pk] = (c, pts, (v.get("comment", "") if isinstance(v, dict) else "")[:500])
        got += pts
    if set(scores) != set(crits):
        raise ServiceError("Score every rubric criterion.", "invalid_rubric", 400)
    total = sum((c.max_points for c in crits.values()), Decimal("0"))
    return (got * a.total_marks / total).quantize(Q2), list(scores.values())


@transaction.atomic
def grade_submission(actor, submission: Submission, *, marks=None, rubric: dict | None = None, feedback="", expected_version=None, override=False, reason="") -> Submission:
    s = Submission.objects.select_for_update().select_related("assignment__course", "user").get(pk=submission.pk)
    a = s.assignment
    if not can_grade(actor, a.course):
        raise NotFound()
    if expected_version is not None and s.version != expected_version:
        raise Conflict("Someone else graded this submission. Reload and review before saving.", "stale_grade", details={"current_version": s.version})
    if s.status == "resubmit_requested":
        raise Conflict("A resubmission was requested for this submission.", "invalid_state")
    if Submission.objects.filter(assignment=a, user=s.user, attempt_no__gt=s.attempt_no).exists():
        raise Conflict("A newer submission replaced this one.", "superseded")
    if s.status == "graded" and not override:
        raise Conflict("Already graded. Use an override with a reason to change it.", "already_graded")
    if override:
        if not (reason or "").strip():
            raise ServiceError("A reason is required for an override.", "reason_required", 400)
        if not can_override(actor, a.course):
            raise Forbidden("You do not have permission to override grades.", "override_forbidden")
    scores = []
    if rubric:
        raw, scores = _rubric_marks(a, rubric)
    else:
        if marks is None:
            raise ServiceError("Provide marks or rubric scores.", "marks_required", 400)
        raw = _dec(marks)
        if raw < 0 or raw > a.total_marks:
            raise ServiceError(f"Marks must be between 0 and {a.total_marks}.", "invalid_marks", 400)
    final = raw
    if s.is_late and a.late_policy == "penalty" and a.late_penalty_percent:
        final = (raw * (Decimal(100) - a.late_penalty_percent) / 100).quantize(Q2)
    old = s.marks
    s.raw_marks, s.marks, s.feedback = raw, final, (feedback or s.feedback or "")[:5000]
    s.status, s.graded_by, s.graded_at, s.version = "graded", actor, timezone.now(), s.version + 1
    s.save()
    if scores:
        RubricScore.objects.filter(submission=s).delete()
        RubricScore.objects.bulk_create([RubricScore(submission=s, criterion=c, points=p, comment=cm) for c, p, cm in scores])
    GradeHistory.objects.create(submission=s, old_marks=old, new_marks=final, changed_by=actor, reason=(reason or "graded")[:300], is_override=override)
    log_action(actor, "grade.override" if override else "submission.grade", s, old=str(old), new=str(final), reason=reason, assignment=a.pk)
    passed = a.pass_marks is None or final >= a.pass_marks

    def hooks():
        try:
            from apps.engagement.notifications import notify
            from apps.enrollments import progress

            notify(s.user, "assignment_graded", {"assignment": a.title, "score": f"{final}/{a.total_marks}"}, dedupe_key=f"assignment_graded:{s.pk}:{s.version}")
            if passed:
                progress.on_assessment_passed(s.user, assignment=a)
            else:
                from apps.enrollments.models import Enrollment

                enr = Enrollment.objects.filter(user=s.user, course=a.course, status="active").first()
                if enr:
                    progress.evaluate_completion(enr)
        except Exception:
            logger.exception("post-grading hooks failed for submission %s", s.pk)

    transaction.on_commit(hooks)
    return s


@transaction.atomic
def request_resubmission(actor, submission: Submission, note: str = "") -> Submission:
    s = Submission.objects.select_for_update().select_related("assignment__course", "user").get(pk=submission.pk)
    if not can_grade(actor, s.assignment.course):
        raise NotFound()
    if s.status == "resubmit_requested":
        return s
    if Submission.objects.filter(assignment=s.assignment, user=s.user, attempt_no__gt=s.attempt_no).exists():
        raise Conflict("A newer submission replaced this one.", "superseded")
    s.status, s.feedback = "resubmit_requested", clean_text(note or s.feedback)[:5000]
    s.save(update_fields=["status", "feedback", "updated_at"])
    GradeHistory.objects.create(submission=s, old_marks=s.marks, new_marks=s.marks, changed_by=actor, reason="resubmission requested")
    log_action(actor, "submission.resubmit_requested", s, assignment=s.assignment_id)
    try:
        from apps.engagement.notifications import notify

        notify(s.user, "assignment_graded", {"assignment": s.assignment.title, "score": "resubmission requested"}, dedupe_key=f"resubmit:{s.pk}")
    except Exception:
        logger.exception("notify failed")
    return s


@transaction.atomic
def grant_extension(actor, assignment: Assignment, user, new_due_at, reason="") -> AssignmentExtension:
    if not can_grade(actor, assignment.course):
        raise NotFound()
    from apps.enrollments.models import Enrollment
    from apps.enrollments.services import LIVE

    if not Enrollment.objects.filter(user=user, course=assignment.course, status__in=LIVE).exists():
        raise ServiceError("That learner is not enrolled.", "not_enrolled", 400)
    if not assignment.due_at:
        raise ServiceError("This assignment has no deadline to extend.", "no_deadline", 400)
    if new_due_at <= assignment.due_at:
        raise ServiceError("An extension must be later than the original deadline.", "invalid_extension", 400)
    ext, _ = AssignmentExtension.objects.update_or_create(assignment=assignment, user=user, defaults={"new_due_at": new_due_at, "granted_by": actor, "reason": clean_text(reason or "")[:300]})
    log_action(actor, "assignment.extension", assignment, user=user.pk, until=new_due_at.isoformat())
    try:
        from apps.engagement.notifications import notify

        notify(user, "assignment_due", {"assignment": assignment.title, "course": assignment.course.title, "due": new_due_at.strftime("%d %b %Y %H:%M %Z")},
               dedupe_key=f"assignment_ext:{assignment.pk}:{user.pk}:{new_due_at.isoformat()}")
    except Exception:
        logger.exception("notify failed")
    return ext


@transaction.atomic
def add_comment(author, submission: Submission, text: str, anchor="") -> SubmissionComment:
    is_owner = submission.user_id == author.pk
    if not is_owner and not can_grade(author, submission.assignment.course):
        raise NotFound()
    text = clean_text(text)
    if not text:
        raise ServiceError("Comment is empty.", "empty_comment", 400)
    return SubmissionComment.objects.create(submission=submission, author=author, text=text[:3000], anchor=clean_text(anchor or "")[:200])
