from decimal import Decimal

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.common.models import SoftDeleteModel, TimeStampedModel
from apps.common.uploads import private_storage

User = settings.AUTH_USER_MODEL


class Category(TimeStampedModel):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=120, unique=True)
    icon = models.CharField(max_length=60, blank=True)
    description = models.CharField(max_length=300, blank=True)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("position", "name")
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name


class Tag(models.Model):
    name = models.CharField(max_length=50, unique=True)
    slug = models.SlugField(max_length=60, unique=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class Course(TimeStampedModel, SoftDeleteModel):
    class Level(models.TextChoices):
        BEGINNER = "beginner"
        INTERMEDIATE = "intermediate"
        ADVANCED = "advanced"
        ALL = "all_levels"

    class Status(models.TextChoices):
        DRAFT = "draft"
        PENDING = "pending"
        CHANGES_REQUESTED = "changes_requested"
        REJECTED = "rejected"
        PUBLISHED = "published"
        UNPUBLISHED = "unpublished"
        ARCHIVED = "archived"

    teacher = models.ForeignKey(User, on_delete=models.PROTECT, related_name="courses")
    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    subtitle = models.CharField(max_length=250, blank=True)
    description = models.TextField(blank=True)
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL, related_name="courses")
    tags = models.ManyToManyField(Tag, blank=True, related_name="courses")
    level = models.CharField(max_length=14, choices=Level.choices, default=Level.ALL)
    language = models.CharField(max_length=30, default="English")
    price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    discount_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    sale_starts_at = models.DateTimeField(null=True, blank=True)
    sale_ends_at = models.DateTimeField(null=True, blank=True)
    validity_days = models.PositiveIntegerField(null=True, blank=True)  # null = lifetime access
    requirements = models.JSONField(default=list, blank=True)
    outcomes = models.JSONField(default=list, blank=True)
    target_audience = models.JSONField(default=list, blank=True)
    thumbnail = models.ImageField(upload_to="courses/thumbnails/", blank=True)
    promo_video = models.FileField(upload_to="courses/promo/", blank=True)
    status = models.CharField(max_length=18, choices=Status.choices, default=Status.DRAFT, db_index=True)
    review_comments = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True, db_index=True)
    version = models.PositiveIntegerField(default=1)
    is_featured = models.BooleanField(default=False, db_index=True)
    is_trending = models.BooleanField(default=False, db_index=True)
    certificate_enabled = models.BooleanField(default=True)
    allow_messages = models.BooleanField(default=True)
    # completion rules (copied into each enrollment's frozen snapshot)
    completion_min_progress = models.PositiveSmallIntegerField(default=100)
    completion_min_quiz_percent = models.PositiveSmallIntegerField(default=0)
    completion_require_assignments = models.BooleanField(default=False)
    completion_require_final_exam = models.BooleanField(default=False)
    # denormalised counters, maintained by services only
    rating_avg = models.DecimalField(max_digits=3, decimal_places=2, default=Decimal("0"))
    rating_count = models.PositiveIntegerField(default=0)
    enrolled_count = models.PositiveIntegerField(default=0, db_index=True)
    duration_minutes = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(price__gte=0), name="course_price_gte_0"),
            models.CheckConstraint(condition=Q(discount_price__isnull=True) | (Q(discount_price__gte=0) & Q(discount_price__lte=models.F("price"))), name="course_discount_valid"),
            models.CheckConstraint(condition=Q(completion_min_progress__lte=100) & Q(completion_min_quiz_percent__lte=100), name="course_completion_rules_0_100"),
        ]
        indexes = [GinIndex(OpClass("title", name="gin_trgm_ops"), name="course_title_trgm"), models.Index(fields=["status", "published_at"])]

    def __str__(self):
        return self.title

    @property
    def sale_active(self) -> bool:
        if self.discount_price is None:
            return False
        now = timezone.now()
        return (not self.sale_starts_at or self.sale_starts_at <= now) and (not self.sale_ends_at or self.sale_ends_at >= now)

    @property
    def current_price(self) -> Decimal:
        return self.discount_price if self.sale_active else self.price


class CourseVersion(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    snapshot = models.JSONField(default=dict)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-number",)
        constraints = [models.UniqueConstraint(fields=["course", "number"], name="uniq_course_version")]


class CourseFAQ(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="faqs")
    question = models.CharField(max_length=300)
    answer = models.TextField()
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("position", "id")


class CourseStaff(TimeStampedModel):
    class Role(models.TextChoices):
        CO_INSTRUCTOR = "co_instructor"
        ASSISTANT = "assistant"

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="staff")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staffed_courses")
    role = models.CharField(max_length=14, choices=Role.choices, default=Role.ASSISTANT)
    can_edit_content = models.BooleanField(default=False)
    can_grade = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["course", "user"], name="uniq_course_staff")]


class RegionalPrice(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="regional_prices")
    country = models.CharField(max_length=2)
    price = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["course", "country"], name="uniq_regional_price"), models.CheckConstraint(condition=Q(price__gte=0), name="regional_price_gte_0")]


class Section(TimeStampedModel):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="sections")
    title = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)  # soft-hide: sections with learner progress are hidden, not deleted

    class Meta:
        ordering = ("position", "id")


class Lesson(TimeStampedModel):
    class Type(models.TextChoices):
        VIDEO = "video"
        TEXT = "text"
        DOCUMENT = "document"
        AUDIO = "audio"
        LINK = "link"
        CODE = "code"
        QUIZ = "quiz"
        ASSIGNMENT = "assignment"
        LIVE = "live"

    class Completion(models.TextChoices):
        AUTO = "auto"            # video: watch-time threshold; others: opened
        MANUAL = "manual"        # learner marks complete
        ASSESSMENT = "assessment"  # completed by passing the linked quiz / having a graded assignment

    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="lessons")
    title = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    type = models.CharField(max_length=12, choices=Type.choices, default=Type.TEXT)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    is_preview = models.BooleanField(default=False)
    is_mandatory = models.BooleanField(default=True)
    allow_download = models.BooleanField(default=False)
    completion_mode = models.CharField(max_length=10, choices=Completion.choices, default=Completion.AUTO)
    min_watch_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    duration_seconds = models.PositiveIntegerField(default=0)
    drip_days = models.PositiveIntegerField(null=True, blank=True)  # unlock N days after enrollment
    prerequisite = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    text_content = models.TextField(blank=True)
    external_url = models.URLField(max_length=500, blank=True)
    embed_code = models.TextField(blank=True)
    video_file = models.FileField(upload_to="lessons/video/", storage=private_storage, blank=True)
    video_provider_ref = models.CharField(max_length=200, blank=True)
    playback_meta = models.JSONField(default=dict, blank=True)
    document_file = models.FileField(upload_to="lessons/docs/", storage=private_storage, blank=True)
    audio_file = models.FileField(upload_to="lessons/audio/", storage=private_storage, blank=True)
    thumbnail = models.ImageField(upload_to="lessons/thumbs/", blank=True)
    live_class = models.ForeignKey("engagement.LiveClass", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    quiz = models.ForeignKey("assessments.Quiz", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    assignment = models.ForeignKey("assessments.Assignment", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ("position", "id")
        indexes = [models.Index(fields=["section", "position"])]


class LessonResource(TimeStampedModel):
    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="resources")
    title = models.CharField(max_length=200)
    file = models.FileField(upload_to="lessons/resources/", storage=private_storage)
    size_bytes = models.PositiveBigIntegerField(default=0)
    original_name = models.CharField(max_length=200, blank=True)


class Subtitle(TimeStampedModel):
    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="subtitles")
    language = models.CharField(max_length=10)
    label = models.CharField(max_length=50, blank=True)
    file = models.FileField(upload_to="lessons/subtitles/", storage=private_storage)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["lesson", "language"], name="uniq_lesson_subtitle")]


class Review(TimeStampedModel):
    class Status(models.TextChoices):
        PUBLISHED = "published"
        HIDDEN = "hidden"

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField()
    comment = models.TextField(blank=True, max_length=2000)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PUBLISHED, db_index=True)
    reply = models.TextField(blank=True, max_length=2000)
    replied_at = models.DateTimeField(null=True, blank=True)
    replied_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["course", "user"], name="uniq_review_per_user"), models.CheckConstraint(condition=Q(rating__gte=1) & Q(rating__lte=5), name="review_rating_1_5")]
        ordering = ("-created_at",)


class CompletionSurvey(TimeStampedModel):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="surveys")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    answers = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["course", "user"], name="uniq_survey_per_user")]


class Wishlist(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="wishlist")
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="wishlisted_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "course"], name="uniq_wishlist")]


class Bundle(TimeStampedModel):
    class Kind(models.TextChoices):
        BUNDLE = "bundle"
        PATH = "path"        # learning path: ordered, recommended sequence

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.BUNDLE)
    description = models.TextField(blank=True)
    thumbnail = models.ImageField(upload_to="bundles/", blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    courses = models.ManyToManyField(Course, through="BundleCourse", related_name="bundles")
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(price__gte=0), name="bundle_price_gte_0")]


class BundleCourse(models.Model):
    bundle = models.ForeignKey(Bundle, on_delete=models.CASCADE)
    course = models.ForeignKey(Course, on_delete=models.PROTECT)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("position", "id")
        constraints = [models.UniqueConstraint(fields=["bundle", "course"], name="uniq_bundle_course")]
