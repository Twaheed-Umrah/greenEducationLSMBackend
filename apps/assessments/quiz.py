"""Quiz attempt lifecycle. The server owns the clock (deadline is fixed at start), serves a FROZEN copy of each question, keeps the answer key
private until the release rule allows it, and finalises each attempt exactly once."""
import logging
import random
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, Forbidden, NotFound, ServiceError
from apps.common.uploads import signed_media_url
from apps.enrollments.models import Enrollment
from apps.enrollments.services import LIVE, effective_access
from apps.rbac.services import user_has_perm

from . import grading
from .access import can_grade
from .models import Attempt, AttemptAnswer, AttemptQuestion, GradeHistory, Question, Quiz

logger = logging.getLogger(__name__)
Q2 = Decimal("0.01")
EVENT_KINDS = {"tab_blur", "fullscreen_exit", "copy", "paste", "ip_change", "devtools"}
UNSET = object()


def _grace():
    return timedelta(seconds=settings.QUIZ_GRACE_SECONDS)


def question_pool(quiz: Quiz) -> Q:
    """Questions a quiz may draw on: its course's questions plus the course teacher's / quiz author's global (course-less) ones."""
    return Q(is_active=True, moderation="approved") & (Q(course_id=quiz.course_id) | (Q(course__isnull=True) & Q(owner_id__in=[quiz.created_by_id, quiz.course.teacher_id])))


def learner_enrollment(user, course, *, lock=False) -> Enrollment:
    """The learner's live enrollment. No enrollment at all -> 404 (do not reveal the quiz); expired access -> 403."""
    qs = Enrollment.objects.select_for_update() if lock else Enrollment.objects
    enr = qs.filter(user=user, course=course, status__in=LIVE).first()
    if not enr:
        raise NotFound()
    if not effective_access(enr):
        raise Forbidden("Your access to this course has expired.", "access_expired")
    return enr


def start_blocker(quiz: Quiz, attempts, now=None):
    """Why the learner cannot begin a NEW attempt right now: (code, message, details) or None. `attempts` = this learner's attempts for the quiz."""
    now = now or timezone.now()
    if quiz.starts_at and now < quiz.starts_at:
        return "quiz_not_open", "This quiz has not opened yet.", {"starts_at": quiz.starts_at.isoformat()}
    if quiz.ends_at and now > quiz.ends_at:
        return "quiz_closed", "This quiz is closed.", None
    counted = [a for a in attempts if a.status != "reset"]
    if quiz.max_attempts is not None and len(counted) >= quiz.max_attempts:
        return "attempts_exhausted", "You have used all attempts for this quiz.", None
    if quiz.retake_only_if_failed and any(a.passed for a in counted):
        return "already_passed", "You have already passed this quiz.", None
    done = [a.submitted_at for a in counted if a.submitted_at]
    if quiz.retake_cooldown_minutes and done:
        retry = max(done) + timedelta(minutes=quiz.retake_cooldown_minutes)
        if now < retry:
            return "retake_cooldown", "Please wait before retaking this quiz.", {"retry_at": retry.isoformat()}
    return None


# ------------------------------------------------------------------ building an attempt
def _pick_questions(quiz: Quiz):
    """Fixed questions first, then random picks per rule. Returns [(Question, marks)]."""
    picked, seen = [], set()
    for qq in quiz.quiz_questions.select_related("question").prefetch_related("question__options"):
        q = qq.question
        if q.is_active and q.moderation == "approved" and q.pk not in seen:
            picked.append((q, qq.marks_override if qq.marks_override is not None else q.marks))
            seen.add(q.pk)
    pool_filter = question_pool(quiz)
    rng = random.SystemRandom()
    for rule in quiz.rules.all():
        qs = Question.objects.filter(pool_filter).exclude(pk__in=seen).prefetch_related("options")
        if rule.difficulty:
            qs = qs.filter(difficulty=rule.difficulty)
        if rule.topic:
            qs = qs.filter(topic__iexact=rule.topic)
        if rule.tag:
            qs = qs.filter(tags__contains=[rule.tag])
        pool = list(qs)
        for q in rng.sample(pool, min(rule.count, len(pool))):
            picked.append((q, rule.marks_override if rule.marks_override is not None else q.marks))
            seen.add(q.pk)
    return picked


def available_question_count(quiz: Quiz) -> int:
    return len(_pick_questions(quiz))


@transaction.atomic
def start_attempt(user, quiz: Quiz, ip=None, ua="") -> tuple[Attempt, bool]:
    """Returns (attempt, created). Resumes an open attempt instead of burning another one."""
    quiz = Quiz.objects.select_related("course").get(pk=quiz.pk)
    if not quiz.is_published or quiz.course.deleted_at:
        raise NotFound("Quiz not found.")
    enr = learner_enrollment(user, quiz.course, lock=True)  # row lock serialises concurrent starts per learner
    now = timezone.now()
    open_ = Attempt.objects.select_for_update().filter(quiz=quiz, user=user, status="in_progress").first()
    if open_:
        if open_.deadline_at and now > open_.deadline_at + _grace():
            _finalize_submit(open_, auto=True)
            transaction.on_commit(lambda a=open_: _after_grading(a))
        else:
            return open_, False
    history = list(Attempt.objects.filter(quiz=quiz, user=user))
    blocker = start_blocker(quiz, history, now)
    if blocker:
        raise Conflict(blocker[1], blocker[0], details=blocker[2])
    picked = _pick_questions(quiz)
    if not picked:
        raise Conflict("This quiz has no questions yet.", "quiz_empty")
    if quiz.shuffle_questions:
        random.SystemRandom().shuffle(picked)
    number = (Attempt.objects.filter(quiz=quiz, user=user).aggregate(m=Max("number"))["m"] or 0) + 1
    deadline = now + timedelta(minutes=quiz.duration_minutes) if quiz.duration_minutes else None
    if quiz.ends_at and (deadline is None or quiz.ends_at < deadline):
        deadline = quiz.ends_at
    try:
        with transaction.atomic():
            attempt = Attempt.objects.create(quiz=quiz, user=user, enrollment=enr, number=number, deadline_at=deadline, ip_address=ip, user_agent=(ua or "")[:300],
                                             max_score=sum((Decimal(m) for _, m in picked), Decimal("0")))
    except IntegrityError:
        return Attempt.objects.get(quiz=quiz, user=user, status="in_progress"), False
    rows = []
    for pos, (q, marks) in enumerate(picked, start=1):
        snap, key = grading.build_snapshot(q, shuffle_options=quiz.shuffle_options)
        rows.append(AttemptQuestion(attempt=attempt, question=q, position=pos, type=q.type, marks=marks, negative_marks=q.negative_marks, snapshot=snap, answer_key=key,
                                    explanation=q.explanation))
    AttemptQuestion.objects.bulk_create(rows)
    return attempt, True


# ------------------------------------------------------------------ answering
def _expired(attempt: Attempt) -> bool:
    return bool(attempt.deadline_at and timezone.now() > attempt.deadline_at + _grace())


def _locked_open(attempt_id, user) -> Attempt:
    a = Attempt.objects.select_for_update().select_related("quiz__course").filter(pk=attempt_id, user=user).first()
    if not a:
        raise NotFound("Attempt not found.")
    return a


def get_own_attempt(user, attempt_id) -> Attempt:
    """The learner's own attempt (anyone else's -> 404). An overdue in-progress attempt is finalised on the spot."""
    a = Attempt.objects.select_related("quiz__course").filter(pk=attempt_id, user=user).first()
    if not a:
        raise NotFound("Attempt not found.")
    if a.status == "in_progress" and _expired(a):
        a = submit_attempt(user, a.pk, auto=True)
    return a


def save_answer(user, attempt_id, position: int, answer=UNSET, *, marked=None, ip=None) -> AttemptAnswer:
    """Stores the answer (and/or the review flag). `answer=None` clears it; omitting `answer` leaves it untouched."""
    expired = False
    with transaction.atomic():
        a = _locked_open(attempt_id, user)
        if a.status != "in_progress":
            raise Conflict("This attempt has already been submitted.", "attempt_closed")
        if _expired(a):
            expired = True
        else:
            aq = AttemptQuestion.objects.filter(attempt=a, position=position).first()
            if not aq:
                raise NotFound("Question not found in this attempt.")
            ans, _ = AttemptAnswer.objects.get_or_create(attempt_question=aq)
            if answer is not UNSET:
                try:
                    ans.answer = grading.validate_answer_shape(aq.type, aq.snapshot, answer)
                except ValueError as e:
                    raise ServiceError(str(e), "invalid_answer", 400)
            if marked is not None:
                ans.marked_for_review = bool(marked)
            ans.save()
            if ip and a.ip_address and ip != a.ip_address and not any(f.get("kind") == "ip_change" for f in (a.suspicious_flags or [])):
                _flag(a, "ip_change")
            return ans
    if expired:  # the clock ran out: lock in what was saved, outside the failed transaction
        submit_attempt(user, attempt_id, auto=True)
        raise Conflict("Time is up. Your attempt was submitted automatically.", "attempt_expired")


def record_event(user, attempt_id, kind: str):
    if kind not in EVENT_KINDS:
        raise ServiceError("Unknown event.", "invalid_event", 400)
    with transaction.atomic():
        a = _locked_open(attempt_id, user)
        if a.status == "in_progress":
            _flag(a, kind)


def _flag(a: Attempt, kind: str):
    flags = list(a.suspicious_flags or [])
    if len(flags) < 100:
        flags.append({"kind": kind, "at": timezone.now().isoformat()})
        a.suspicious_flags = flags
        a.save(update_fields=["suspicious_flags", "updated_at"])


# ------------------------------------------------------------------ submitting / grading
def submit_attempt(user, attempt_id, *, auto=False) -> Attempt:
    with transaction.atomic():
        a = _locked_open(attempt_id, user)
        if a.status != "in_progress":
            return a  # idempotent
        if not auto and a.deadline_at and timezone.now() > a.deadline_at + _grace():
            auto = True
        _finalize_submit(a, auto=auto)
    _after_grading(a)
    return a


def system_submit(attempt_id) -> bool:
    """Used by the overdue sweeper (no user context)."""
    with transaction.atomic():
        a = Attempt.objects.select_for_update().select_related("quiz__course").filter(pk=attempt_id).first()
        if not a or a.status != "in_progress":
            return False
        _finalize_submit(a, auto=True)
    _after_grading(a)
    return True


def _finalize_submit(a: Attempt, *, auto: bool):
    now = timezone.now()
    create, update, manual = [], [], False
    for aq in a.questions.select_related("answer"):
        ans = getattr(aq, "answer", None)
        is_new = ans is None
        if is_new:
            ans = AttemptAnswer(attempt_question=aq)
        ok, marks = grading.grade(aq.type, aq.answer_key, ans.answer, aq.marks, aq.negative_marks)
        if ok is None:
            manual = True
        else:
            ans.is_correct, ans.marks_awarded, ans.graded_at = ok, marks, now
        if is_new:
            create.append(ans)
        elif ok is not None:
            ans.updated_at = now
            update.append(ans)
    AttemptAnswer.objects.bulk_create(create)
    if update:
        AttemptAnswer.objects.bulk_update(update, ["is_correct", "marks_awarded", "graded_at", "updated_at"])
    a.submitted_at = now
    a.needs_manual_grading = manual
    a.status = "submitted" if manual else "graded"
    if auto:  # grading outcome is independent of HOW it was submitted; the flag records the latter
        a.suspicious_flags = [*(a.suspicious_flags or []), {"kind": "auto_submitted", "at": now.isoformat()}]
    a.save()
    if not manual:
        _compute_totals(a)


def _compute_totals(a: Attempt):
    total = AttemptAnswer.objects.filter(attempt_question__attempt=a).aggregate(t=Sum("marks_awarded"))["t"] or Decimal("0")
    total = min(max(Decimal("0"), total), a.max_score)
    a.score = total.quantize(Q2)
    a.percent = (total * 100 / a.max_score).quantize(Q2) if a.max_score else Decimal("0")
    a.passed = a.percent >= a.quiz.pass_percent
    a.needs_manual_grading = False
    a.status = "graded"
    a.save()


def _after_grading(a: Attempt):
    """Notify and let progress/completion rules react. Never raises into the caller."""
    if a.status != "graded":
        return
    try:
        from apps.engagement.notifications import notify
        from apps.enrollments import progress

        notify(a.user, "quiz_graded", {"score": f"{a.percent}%", "quiz": a.quiz.title}, dedupe_key=f"quiz_graded:{a.pk}:{a.score}")
        if a.passed:
            progress.on_assessment_passed(a.user, quiz=a.quiz)
            from apps.engagement.gamification import POINTS, award_points

            award_points(a.user, POINTS["quiz_pass"], "quiz_passed", f"quiz:{a.user_id}:{a.quiz_id}")
        else:
            enr = Enrollment.objects.filter(user=a.user, course_id=a.quiz.course_id, status="active").first()
            if enr:
                progress.evaluate_completion(enr)
    except Exception:
        logger.exception("post-grading hooks failed for attempt %s", a.pk)


def can_override(actor, course) -> bool:
    return course.teacher_id == actor.pk or user_has_perm(actor, "grade.override")


def _marks(v) -> Decimal:
    try:
        d = Decimal(str(v)).quantize(Q2)
    except (InvalidOperation, ValueError, TypeError):
        raise ServiceError("Marks must be a number.", "invalid_marks", 400)
    if not d.is_finite():
        raise ServiceError("Marks must be a number.", "invalid_marks", 400)
    return d


def grade_answer_manually(actor, attempt: Attempt, position: int, marks, feedback="", *, override=False, reason="") -> Attempt:
    """Subjective answers are graded once by a grader; changing an auto-graded or already-graded mark is an OVERRIDE (reason + audit + history)."""
    with transaction.atomic():
        a = Attempt.objects.select_for_update().select_related("quiz__course", "user").get(pk=attempt.pk)
        if not can_grade(actor, a.quiz.course):
            raise NotFound()
        if a.status in ("in_progress", "reset"):
            raise Conflict("This attempt cannot be graded in its current state.", "invalid_state")
        aq = AttemptQuestion.objects.filter(attempt=a, position=position).first()
        if not aq:
            raise NotFound("Question not found in this attempt.")
        ans, _ = AttemptAnswer.objects.get_or_create(attempt_question=aq)
        objective = not grading.is_manual(aq.type, aq.answer_key or {})
        needs_override = objective or ans.graded_by_id is not None
        if needs_override and not override:
            raise ServiceError("This mark is final. Use an override with a reason to change it.", "override_required", 400)
        if override:
            if not (reason or "").strip():
                raise ServiceError("A reason is required for an override.", "reason_required", 400)
            if not can_override(actor, a.quiz.course):
                raise Forbidden("You do not have permission to override grades.", "override_forbidden")
        marks = _marks(marks)
        if marks > aq.marks or marks < -aq.negative_marks:
            raise ServiceError(f"Marks must be between {-aq.negative_marks} and {aq.marks}.", "invalid_marks", 400)
        old = ans.marks_awarded
        ans.marks_awarded, ans.is_correct, ans.graded_by, ans.graded_at, ans.feedback = marks, marks >= aq.marks, actor, timezone.now(), (feedback or ans.feedback or "")[:2000]
        ans.save()
        GradeHistory.objects.create(attempt=a, old_marks=old, new_marks=marks, changed_by=actor, reason=(reason or "manual grading")[:300], is_override=override)
        log_action(actor, "grade.override" if override else "attempt.grade", a, question=position, old=str(old), new=str(marks), reason=reason)
        pending = AttemptAnswer.objects.filter(attempt_question__attempt=a, marks_awarded__isnull=True).exists()
        if not pending:
            _compute_totals(a)  # last pending answer graded, or an override on an already graded attempt: recompute
    _after_grading(a)
    return a


@transaction.atomic
def reset_attempt(actor, attempt: Attempt, reason: str) -> Attempt:
    a = Attempt.objects.select_for_update().select_related("quiz__course").get(pk=attempt.pk)
    if not (can_grade(actor, a.quiz.course) or user_has_perm(actor, "attempt.reset")):
        raise NotFound()
    if not (reason or "").strip():
        raise ServiceError("A reason is required.", "reason_required", 400)
    if a.status == "reset":
        raise Conflict("Attempt already reset.", "invalid_state")
    GradeHistory.objects.create(attempt=a, old_marks=a.score, new_marks=None, changed_by=actor, reason=reason[:300], is_override=True)
    a.status, a.reset_by, a.reset_reason = "reset", actor, reason[:300]
    a.save()
    log_action(actor, "attempt.reset", a, reason=reason, user=a.user_id, quiz=a.quiz_id)
    return a


# ------------------------------------------------------------------ result visibility
def answers_visible(a: Attempt) -> bool:
    """May the learner see the correct answers / explanations for this attempt now?"""
    if a.status in ("in_progress", "reset"):
        return False
    q, now = a.quiz, timezone.now()
    v = q.answer_visibility
    if v in ("immediate", "after_submit"):
        return a.status == "graded"
    if v == "after_end":
        return a.status == "graded" and (q.ends_at is None or now >= q.ends_at)
    if v == "scheduled":
        return a.status == "graded" and bool(q.results_release_at and now >= q.results_release_at)
    return False


def attempt_payload(a: Attempt, *, staff=False, viewer=None) -> dict:
    """Learner-safe representation. The answer key, explanations, per-question correctness and per-question marks (which would reveal
    correctness) are included only when `staff` or the release rule allows it."""
    reveal = staff or answers_visible(a)
    qs, palette = [], []
    for aq in a.questions.select_related("answer"):
        ans = getattr(aq, "answer", None)
        has = bool(ans and ans.answer not in (None, "", [], {}))
        marked = bool(ans and ans.marked_for_review)
        item = {"position": aq.position, "type": aq.type, "marks": str(aq.marks), "question": dict(aq.snapshot), "answer": ans.answer if ans else None,
                "marked_for_review": marked}
        if viewer is not None and aq.question_id:
            snap = item["question"]
            if snap.get("image"):
                snap["image_url"] = signed_media_url("question_image", aq.question_id, viewer.pk)
            if snap.get("audio"):
                snap["audio_url"] = signed_media_url("question_audio", aq.question_id, viewer.pk)
        if reveal and a.status != "in_progress":
            item.update({"marks_awarded": str(ans.marks_awarded) if ans and ans.marks_awarded is not None else None, "feedback": ans.feedback if ans else "",
                         "is_correct": ans.is_correct if ans else False, "correct_answer": aq.answer_key, "explanation": aq.explanation})
        elif a.status == "graded" and ans and ans.feedback:
            item["feedback"] = ans.feedback
        qs.append(item)
        palette.append({"position": aq.position, "answered": has, "marked_for_review": marked})
    now = timezone.now()
    out = {"id": a.pk, "quiz": a.quiz_id, "number": a.number, "status": a.status, "started_at": a.started_at, "deadline_at": a.deadline_at,
           "submitted_at": a.submitted_at, "max_score": str(a.max_score), "questions": qs, "palette": palette, "answers_visible": reveal, "server_time": now}
    if a.status == "in_progress":
        out["remaining_seconds"] = max(0, int((a.deadline_at - now).total_seconds())) if a.deadline_at else None
    if a.status == "graded":
        out.update({"score": str(a.score), "percent": str(a.percent), "passed": a.passed})
    elif a.status == "submitted":
        out["pending_manual_grading"] = True
    if staff:
        out["suspicious_flags"] = a.suspicious_flags
    return out


def palette(a: Attempt) -> list[dict]:
    out = []
    for aq in a.questions.select_related("answer"):
        ans = getattr(aq, "answer", None)
        out.append({"position": aq.position, "answered": bool(ans and ans.answer not in (None, "", [], {})), "marked_for_review": bool(ans and ans.marked_for_review)})
    return out


def attempt_summary(a: Attempt) -> dict:
    out = {"id": a.pk, "number": a.number, "status": a.status, "started_at": a.started_at, "submitted_at": a.submitted_at, "max_score": str(a.max_score)}
    if a.status == "graded":
        out.update({"score": str(a.score), "percent": str(a.percent), "passed": a.passed})
    return out
