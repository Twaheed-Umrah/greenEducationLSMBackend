from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import TimeStampedModel
from apps.common.uploads import private_storage


class Question(TimeStampedModel):
    class Type(models.TextChoices):
        SINGLE = "single"
        MULTIPLE = "multiple"
        TRUE_FALSE = "true_false"
        FILL_BLANK = "fill_blank"
        SHORT = "short"
        LONG = "long"
        MATCHING = "matching"
        ORDERING = "ordering"
        CODING = "coding"          # manual grading in this release (no code execution sandbox)

    class Difficulty(models.TextChoices):
        EASY = "easy"
        MEDIUM = "medium"
        HARD = "hard"

    class Moderation(models.TextChoices):
        APPROVED = "approved"
        FLAGGED = "flagged"
        REMOVED = "removed"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="questions")
    course = models.ForeignKey("catalog.Course", null=True, blank=True, on_delete=models.SET_NULL, related_name="questions")
    topic = models.CharField(max_length=120, blank=True, db_index=True)
    difficulty = models.CharField(max_length=8, choices=Difficulty.choices, default=Difficulty.MEDIUM, db_index=True)
    type = models.CharField(max_length=12, choices=Type.choices)
    text = models.TextField()
    image = models.ImageField(upload_to="questions/img/", blank=True, storage=private_storage)
    audio = models.FileField(upload_to="questions/audio/", blank=True, storage=private_storage)
    marks = models.DecimalField(max_digits=6, decimal_places=2, default=1)
    negative_marks = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    explanation = models.TextField(blank=True)
    hint = models.CharField(max_length=500, blank=True)
    tags = models.JSONField(default=list, blank=True)
    config = models.JSONField(default=dict, blank=True)  # fill_blank answers, short accepted answers, coding spec
    is_active = models.BooleanField(default=True)
    moderation = models.CharField(max_length=10, choices=Moderation.choices, default=Moderation.APPROVED)

    class Meta:
        indexes = [models.Index(fields=["course", "topic", "difficulty"])]
        constraints = [models.CheckConstraint(condition=Q(marks__gt=0) & Q(negative_marks__gte=0), name="question_marks_valid")]


class QuestionOption(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="options")
    text = models.CharField(max_length=500)
    is_correct = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)   # also the correct order for ordering questions
    match_text = models.CharField(max_length=500, blank=True)  # right-hand side for matching questions

    class Meta:
        ordering = ("position", "id")


class Quiz(TimeStampedModel):
    class Kind(models.TextChoices):
        QUIZ = "quiz"
        FINAL_EXAM = "final_exam"
        CERTIFICATION = "certification"

    class Visibility(models.TextChoices):
        IMMEDIATE = "immediate"      # per-question feedback after submitting the attempt
        AFTER_SUBMIT = "after_submit"
        AFTER_END = "after_end"      # once the quiz window closes
        SCHEDULED = "scheduled"      # at results_release_at
        NEVER = "never"

    course = models.ForeignKey("catalog.Course", on_delete=models.CASCADE, related_name="quizzes")
    title = models.CharField(max_length=200)
    instructions = models.TextField(blank=True)
    kind = models.CharField(max_length=14, choices=Kind.choices, default=Kind.QUIZ, db_index=True)
    duration_minutes = models.PositiveIntegerField(null=True, blank=True)
    pass_percent = models.PositiveSmallIntegerField(default=50)
    max_attempts = models.PositiveSmallIntegerField(null=True, blank=True)
    shuffle_questions = models.BooleanField(default=False)
    shuffle_options = models.BooleanField(default=False)
    answer_visibility = models.CharField(max_length=14, choices=Visibility.choices, default=Visibility.AFTER_SUBMIT)
    results_release_at = models.DateTimeField(null=True, blank=True)
    retake_cooldown_minutes = models.PositiveIntegerField(default=0)   # wait between a submitted attempt and the next one
    retake_only_if_failed = models.BooleanField(default=False)         # once passed, no further attempts
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_published = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    questions = models.ManyToManyField(Question, through="QuizQuestion", related_name="quizzes")

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pass_percent__lte=100), name="quiz_pass_percent_0_100")]


class QuizQuestion(models.Model):
    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="quiz_questions")
    question = models.ForeignKey(Question, on_delete=models.PROTECT, related_name="+")
    position = models.PositiveIntegerField(default=0)
    marks_override = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ("position", "id")
        constraints = [models.UniqueConstraint(fields=["quiz", "question"], name="uniq_quiz_question")]


class QuizRule(models.Model):
    """Random selection rule: pick `count` questions matching the filters on every attempt."""

    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="rules")
    difficulty = models.CharField(max_length=8, blank=True)
    topic = models.CharField(max_length=120, blank=True)
    tag = models.CharField(max_length=50, blank=True)
    count = models.PositiveSmallIntegerField()
    marks_override = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)


class Attempt(TimeStampedModel):
    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress"
        SUBMITTED = "submitted"           # awaiting manual grading when needed
        AUTO_SUBMITTED = "auto_submitted"
        GRADED = "graded"
        RESET = "reset"

    quiz = models.ForeignKey(Quiz, on_delete=models.PROTECT, related_name="attempts")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="attempts")
    enrollment = models.ForeignKey("enrollments.Enrollment", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    number = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=14, choices=Status.choices, default=Status.IN_PROGRESS, db_index=True)
    started_at = models.DateTimeField(auto_now_add=True)
    deadline_at = models.DateTimeField(null=True, blank=True, db_index=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    score = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    max_score = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    passed = models.BooleanField(null=True)
    needs_manual_grading = models.BooleanField(default=False)
    suspicious_flags = models.JSONField(default=list, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    reset_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reset_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["quiz", "user", "number"], name="uniq_attempt_number"),
            models.UniqueConstraint(fields=["quiz", "user"], condition=Q(status="in_progress"), name="one_open_attempt_per_user_quiz"),
        ]
        indexes = [models.Index(fields=["quiz", "user"]), models.Index(fields=["status", "deadline_at"])]


class AttemptQuestion(models.Model):
    """Frozen copy of each question as served: later edits/removals never alter an in-flight or past attempt."""

    attempt = models.ForeignKey(Attempt, on_delete=models.CASCADE, related_name="questions")
    question = models.ForeignKey(Question, null=True, on_delete=models.SET_NULL, related_name="+")
    position = models.PositiveIntegerField()
    type = models.CharField(max_length=12)
    marks = models.DecimalField(max_digits=6, decimal_places=2)
    negative_marks = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    snapshot = models.JSONField()                 # student-visible: text, options (shuffled), media refs, hint
    answer_key = models.JSONField(default=dict)   # PRIVATE: never serialised before release
    explanation = models.TextField(blank=True)    # PRIVATE until release

    class Meta:
        ordering = ("position",)
        constraints = [models.UniqueConstraint(fields=["attempt", "position"], name="uniq_attempt_question_pos")]


class AttemptAnswer(TimeStampedModel):
    attempt_question = models.OneToOneField(AttemptQuestion, on_delete=models.CASCADE, related_name="answer")
    answer = models.JSONField(null=True, blank=True)
    marked_for_review = models.BooleanField(default=False)
    is_correct = models.BooleanField(null=True)
    marks_awarded = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    graded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    graded_at = models.DateTimeField(null=True, blank=True)
    feedback = models.TextField(blank=True)


class Assignment(TimeStampedModel):
    class LatePolicy(models.TextChoices):
        ALLOW = "allow"          # accepted, flagged late
        PENALTY = "penalty"      # accepted with % deduction
        DENY = "deny"            # closed at the deadline

    course = models.ForeignKey("catalog.Course", on_delete=models.CASCADE, related_name="assignments")
    title = models.CharField(max_length=200)
    instructions = models.TextField(blank=True)
    due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    total_marks = models.DecimalField(max_digits=7, decimal_places=2, default=100)
    pass_marks = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    late_policy = models.CharField(max_length=8, choices=LatePolicy.choices, default=LatePolicy.PENALTY)
    late_penalty_percent = models.PositiveSmallIntegerField(default=10)
    allowed_extensions = models.JSONField(default=list, blank=True)   # [] = pdf/doc/zip/image/video defaults
    max_file_mb = models.PositiveSmallIntegerField(default=25)
    allow_text = models.BooleanField(default=True)
    allow_link = models.BooleanField(default=True)
    allow_files = models.BooleanField(default=True)
    allow_resubmission = models.BooleanField(default=False)
    max_resubmissions = models.PositiveSmallIntegerField(default=1)
    plagiarism_enabled = models.BooleanField(default=False)
    show_plagiarism_to_student = models.BooleanField(default=False)
    is_published = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(total_marks__gt=0) & Q(late_penalty_percent__lte=100), name="assignment_marks_valid")]


class AssignmentAttachment(models.Model):
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="assignments/attachments/", storage=private_storage)
    original_name = models.CharField(max_length=200, blank=True)


class RubricCriterion(models.Model):
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="rubric")
    title = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    max_points = models.DecimalField(max_digits=6, decimal_places=2)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("position", "id")
        constraints = [models.CheckConstraint(condition=Q(max_points__gt=0), name="rubric_points_gt_0")]


class AssignmentExtension(models.Model):
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="extensions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    new_due_at = models.DateTimeField()
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    reason = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["assignment", "user"], name="uniq_assignment_extension")]


class Submission(TimeStampedModel):
    class Status(models.TextChoices):
        SUBMITTED = "submitted"
        LATE = "late"
        GRADED = "graded"
        RESUBMIT_REQUESTED = "resubmit_requested"

    assignment = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name="submissions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="submissions")
    attempt_no = models.PositiveSmallIntegerField(default=1)
    text = models.TextField(blank=True)
    link_url = models.URLField(blank=True, max_length=500)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED, db_index=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    is_late = models.BooleanField(default=False)
    raw_marks = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    marks = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)  # after late penalty
    feedback = models.TextField(blank=True)
    graded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    graded_at = models.DateTimeField(null=True, blank=True)
    plagiarism_score = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    plagiarism_status = models.CharField(max_length=20, blank=True)  # "" | not_configured | pending | checked | unsupported_provider | failed
    edited_at = models.DateTimeField(null=True, blank=True)
    link_provider = models.CharField(max_length=12, blank=True)      # github | drive | other
    version = models.PositiveIntegerField(default=1)  # optimistic lock for concurrent grading

    class Meta:
        constraints = [models.UniqueConstraint(fields=["assignment", "user", "attempt_no"], name="uniq_submission_attempt")]
        indexes = [models.Index(fields=["assignment", "status"])]


class SubmissionFile(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="files")
    file = models.FileField(upload_to="submissions/", storage=private_storage)
    original_name = models.CharField(max_length=200)
    size_bytes = models.PositiveBigIntegerField(default=0)


class RubricScore(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="rubric_scores")
    criterion = models.ForeignKey(RubricCriterion, on_delete=models.CASCADE, related_name="+")
    points = models.DecimalField(max_digits=6, decimal_places=2)
    comment = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["submission", "criterion"], name="uniq_rubric_score")]


class SubmissionComment(TimeStampedModel):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    text = models.TextField(max_length=3000)
    anchor = models.CharField(max_length=200, blank=True)  # e.g. "line:12" / "page:3" for inline comments


class GradeHistory(models.Model):
    """Append-only: every mark change on a submission or quiz answer, with who and why."""

    submission = models.ForeignKey(Submission, null=True, blank=True, on_delete=models.CASCADE, related_name="grade_history")
    attempt = models.ForeignKey(Attempt, null=True, blank=True, on_delete=models.CASCADE, related_name="grade_history")
    old_marks = models.DecimalField(max_digits=8, decimal_places=2, null=True)
    new_marks = models.DecimalField(max_digits=8, decimal_places=2, null=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    reason = models.CharField(max_length=300, blank=True)
    is_override = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")