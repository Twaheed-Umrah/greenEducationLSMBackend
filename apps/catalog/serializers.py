import re
from decimal import Decimal

from django.db.models import Max
from rest_framework import serializers

from apps.common.sanitize import clean_html, clean_text

from . import services
from .models import (Bundle, BundleCourse, Category, Course, CourseFAQ, CourseStaff, CourseVersion, Lesson, RegionalPrice, Review, Section, Tag)

MAX_LIST_ITEMS, MAX_ITEM_LEN = 20, 300


def _url(f):
    try:
        return f.url if f else None
    except ValueError:
        return None


def _teacher_block(t, full=False):
    p = getattr(t, "teacher_profile", None)
    out = {"id": t.pk, "name": t.name, "slug": getattr(p, "slug", None)}
    if full:
        out.update({"headline": getattr(p, "headline", ""), "bio": getattr(p, "bio", ""), "experience_years": getattr(p, "experience_years", 0)})
    return out


# ------------------------------------------------------------------ public
class TagSerializer(serializers.ModelSerializer):
    slug = serializers.SlugField(required=False, max_length=60)

    class Meta:
        model = Tag
        fields = ("id", "name", "slug")

    def validate_name(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Name is required.")
        return v


class CategorySerializer(serializers.ModelSerializer):
    children = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ("id", "name", "slug", "icon", "description", "children")

    def get_children(self, obj):
        kids = (self.context.get("children_map") or {}).get(obj.pk, [])
        return CategorySerializer(kids, many=True, context=self.context).data


class CategoryWriteSerializer(serializers.ModelSerializer):
    slug = serializers.SlugField(required=False, max_length=120)

    class Meta:
        model = Category
        fields = ("id", "name", "slug", "icon", "description", "parent", "position", "is_active")

    def validate_name(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Name is required.")
        return v

    def validate_parent(self, parent):
        inst = self.instance
        if parent and inst:
            node = parent
            while node:  # walk up: refuse self-parenting and cycles
                if node.pk == inst.pk:
                    raise serializers.ValidationError("A category cannot be placed under itself or its own descendants.")
                node = node.parent
        if parent and parent.parent_id:
            raise serializers.ValidationError("Categories support two levels only.")
        return parent


class CourseCardSerializer(serializers.ModelSerializer):
    teacher = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()
    display_price = serializers.SerializerMethodField()
    current_price = serializers.SerializerMethodField()
    is_free = serializers.SerializerMethodField()
    sale_active = serializers.BooleanField(read_only=True)
    access = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = ("id", "slug", "title", "subtitle", "thumbnail", "teacher", "category", "level", "language", "price", "discount_price", "sale_active",
                  "current_price", "display_price", "is_free", "rating_avg", "rating_count", "enrolled_count", "duration_minutes", "access",
                  "certificate_enabled", "is_featured", "is_trending", "published_at")

    def get_teacher(self, o):
        return _teacher_block(o.teacher)

    def get_category(self, o):
        return {"id": o.category_id, "name": o.category.name, "slug": o.category.slug} if o.category_id else None

    def get_thumbnail(self, o):
        return _url(o.thumbnail)

    def _unit(self, o):
        return services.unit_price(o, self.context.get("country"))

    def get_current_price(self, o):
        return str(o.current_price)

    def get_display_price(self, o):
        """The price this visitor would pay before tax/coupons (regional override applies when a country was given)."""
        return str(self._unit(o))

    def get_is_free(self, o):
        return self._unit(o) == Decimal("0")

    def get_access(self, o):
        return "lifetime" if o.validity_days is None else f"{o.validity_days} days"


class LessonOutlineSerializer(serializers.ModelSerializer):
    """Curriculum outline: titles and metadata only - never content or media."""

    class Meta:
        model = Lesson
        fields = ("id", "title", "type", "duration_seconds", "is_preview", "position")


class _OutlineSection(serializers.ModelSerializer):
    lessons = serializers.SerializerMethodField()

    class Meta:
        model = Section
        fields = ("id", "title", "description", "position", "lessons")

    def get_lessons(self, s):
        return LessonOutlineSerializer([l for l in s.lessons.all() if l.is_active], many=True).data


class FAQReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = CourseFAQ
        fields = ("id", "question", "answer")


class CourseDetailSerializer(CourseCardSerializer):
    teacher = serializers.SerializerMethodField()
    tags = TagSerializer(many=True, read_only=True)
    faqs = FAQReadSerializer(many=True, read_only=True)
    curriculum = serializers.SerializerMethodField()
    lesson_count = serializers.SerializerMethodField()
    promo_video = serializers.SerializerMethodField()

    class Meta(CourseCardSerializer.Meta):
        fields = CourseCardSerializer.Meta.fields + ("description", "requirements", "outcomes", "target_audience", "tags", "faqs", "curriculum",
                                                     "lesson_count", "promo_video", "updated_at", "version")

    def get_teacher(self, o):
        return _teacher_block(o.teacher, full=True)

    def get_promo_video(self, o):
        return _url(o.promo_video)

    def _sections(self, o):
        return [s for s in o.sections.all() if s.is_active]

    def get_curriculum(self, o):
        return _OutlineSection(self._sections(o), many=True).data

    def get_lesson_count(self, o):
        return sum(1 for s in self._sections(o) for l in s.lessons.all() if l.is_active)


class BundleSerializer(serializers.ModelSerializer):
    courses = serializers.SerializerMethodField()
    original_price = serializers.SerializerMethodField()
    savings = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()

    class Meta:
        model = Bundle
        fields = ("id", "slug", "title", "kind", "description", "thumbnail", "price", "original_price", "savings", "courses")

    def _courses(self, b):
        rows = BundleCourse.objects.filter(bundle=b, course__status="published", course__deleted_at__isnull=True).select_related(
            "course__teacher__teacher_profile", "course__category").order_by("position", "id")
        return [r.course for r in rows]

    def get_courses(self, b):
        return CourseCardSerializer(self._courses(b), many=True, context=self.context).data

    def get_original_price(self, b):
        return str(sum((c.current_price for c in self._courses(b)), Decimal("0")))

    def get_savings(self, b):
        return str(max(Decimal("0"), sum((c.current_price for c in self._courses(b)), Decimal("0")) - b.price))

    def get_thumbnail(self, b):
        return _url(b.thumbnail)


class BundleWriteSerializer(serializers.ModelSerializer):
    slug = serializers.SlugField(required=False, max_length=220)
    course_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), write_only=True, required=False, allow_empty=False, max_length=50)
    courses = serializers.SerializerMethodField()
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))

    class Meta:
        model = Bundle
        fields = ("id", "title", "slug", "kind", "description", "price", "is_active", "course_ids", "courses")

    def get_courses(self, b):
        return list(b.bundlecourse_set.values_list("course_id", flat=True))

    def validate_course_ids(self, ids):
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError("Duplicate courses.")
        found = set(Course.objects.filter(pk__in=ids, status="published", deleted_at__isnull=True).values_list("pk", flat=True))
        missing = [i for i in ids if i not in found]
        if missing:
            raise serializers.ValidationError(f"Only published courses can be bundled (invalid: {missing}).")
        return ids

    def validate(self, attrs):
        if self.instance is None and not attrs.get("course_ids"):
            raise serializers.ValidationError({"course_ids": "Select at least one course."})
        if "title" in attrs:
            attrs["title"] = clean_text(attrs["title"])
        if "description" in attrs:
            attrs["description"] = clean_html(attrs["description"])
        return attrs


class ReviewSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField()
    course = serializers.SerializerMethodField()

    class Meta:
        model = Review
        fields = ("id", "course", "user", "rating", "comment", "reply", "replied_at", "status", "created_at", "updated_at")

    def get_user(self, r):
        return {"id": r.user_id, "name": r.user.name}  # never the email in a response that may be public

    def get_course(self, r):
        return {"id": r.course_id, "slug": r.course.slug, "title": r.course.title}


class ReviewWriteSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(required=False, allow_blank=True, max_length=2000)

    def validate_comment(self, v):
        return clean_text(v)


class ReviewDecisionSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["approve", "reject", "request_changes"])
    comments = serializers.CharField(required=False, allow_blank=True, max_length=2000)

    def validate_comments(self, v):
        return clean_text(v)


# ------------------------------------------------------------------ teacher / admin writes
def _clean_str_list(value, field):
    if not isinstance(value, list) or len(value) > MAX_LIST_ITEMS:
        raise serializers.ValidationError(f"Provide a list of at most {MAX_LIST_ITEMS} items.")
    out = []
    for item in value:
        if not isinstance(item, str):
            raise serializers.ValidationError("Items must be text.")
        item = clean_text(item)
        if len(item) > MAX_ITEM_LEN:
            raise serializers.ValidationError(f"Items may be at most {MAX_ITEM_LEN} characters.")
        if item:
            out.append(item)
    return out


class CourseWriteSerializer(serializers.ModelSerializer):
    slug = serializers.CharField(read_only=True)
    teacher_id = serializers.IntegerField(read_only=True)
    thumbnail = serializers.SerializerMethodField()
    promo_video = serializers.SerializerMethodField()
    tags = serializers.PrimaryKeyRelatedField(many=True, queryset=Tag.objects.all(), required=False)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), required=False)
    discount_price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), required=False, allow_null=True)
    validity_days = serializers.IntegerField(min_value=1, max_value=36500, required=False, allow_null=True)

    class Meta:
        model = Course
        fields = ("id", "slug", "teacher_id", "title", "subtitle", "description", "category", "tags", "level", "language", "price", "discount_price",
                  "sale_starts_at", "sale_ends_at", "validity_days", "requirements", "outcomes", "target_audience", "thumbnail", "promo_video",
                  "status", "review_comments", "submitted_at", "published_at", "version", "is_featured", "is_trending", "certificate_enabled",
                  "allow_messages", "completion_min_progress", "completion_min_quiz_percent", "completion_require_assignments",
                  "completion_require_final_exam", "rating_avg", "rating_count", "enrolled_count", "duration_minutes", "created_at", "updated_at")
        read_only_fields = ("status", "review_comments", "submitted_at", "published_at", "version", "is_featured", "is_trending", "rating_avg",
                            "rating_count", "enrolled_count", "duration_minutes", "created_at", "updated_at")
        extra_kwargs = {"completion_min_progress": {"min_value": 1, "max_value": 100}, "completion_min_quiz_percent": {"min_value": 0, "max_value": 100},
                        "title": {"min_length": 3}}

    def get_thumbnail(self, o):
        return _url(o.thumbnail)

    def get_promo_video(self, o):
        return _url(o.promo_video)

    def validate_title(self, v):
        v = clean_text(v)
        if len(v) < 3:
            raise serializers.ValidationError("Title must be at least 3 characters.")
        return v

    def validate_subtitle(self, v):
        return clean_text(v)

    def validate_description(self, v):
        return clean_html(v)

    def validate_category(self, c):
        if c and not c.is_active:
            raise serializers.ValidationError("This category is not active.")
        return c

    def validate_tags(self, tags):
        if len(tags) > 10:
            raise serializers.ValidationError("At most 10 tags.")
        return tags

    def validate_requirements(self, v):
        return _clean_str_list(v, "requirements")

    def validate_outcomes(self, v):
        return _clean_str_list(v, "outcomes")

    def validate_target_audience(self, v):
        return _clean_str_list(v, "target_audience")

    def validate(self, attrs):
        inst = self.instance
        price = attrs.get("price", inst.price if inst else Decimal("0"))
        discount = attrs["discount_price"] if "discount_price" in attrs else (inst.discount_price if inst else None)
        if discount is not None and discount > price:
            raise serializers.ValidationError({"discount_price": "Discount price cannot exceed the regular price."})
        starts = attrs.get("sale_starts_at", inst.sale_starts_at if inst else None)
        ends = attrs.get("sale_ends_at", inst.sale_ends_at if inst else None)
        if starts and ends and ends <= starts:
            raise serializers.ValidationError({"sale_ends_at": "The sale must end after it starts."})
        return attrs

    def create(self, validated):
        tags = validated.pop("tags", [])
        validated["slug"] = services.unique_slug(Course, validated["title"], max_len=200)
        course = Course.objects.create(**validated)
        course.tags.set(tags)
        return course

    def update(self, instance, validated):
        tags = validated.pop("tags", None)
        course = super().update(instance, validated)
        if tags is not None:
            course.tags.set(tags)
        return course


class CourseMediaUploadSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["thumbnail", "promo_video"])
    file = serializers.FileField()


class VersionSerializer(serializers.ModelSerializer):
    created_by = serializers.IntegerField(source="created_by_id", read_only=True)

    class Meta:
        model = CourseVersion
        fields = ("id", "number", "note", "created_by", "created_at", "snapshot")


class SectionWriteSerializer(serializers.ModelSerializer):
    lessons_count = serializers.SerializerMethodField()

    class Meta:
        model = Section
        fields = ("id", "title", "description", "position", "is_active", "lessons_count")
        read_only_fields = ("position", "is_active")

    def get_lessons_count(self, s):
        return s.lessons.filter(is_active=True).count()

    def validate_title(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Title is required.")
        return v

    def validate_description(self, v):
        return clean_text(v)


class ReorderSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=500)


class MoveLessonSerializer(serializers.Serializer):
    section = serializers.IntegerField(min_value=1)
    position = serializers.IntegerField(min_value=0, max_value=10000)


_REF = re.compile(r"^[\w\-./:]+$")


class LessonTeacherSerializer(serializers.ModelSerializer):
    section = serializers.PrimaryKeyRelatedField(queryset=Section.objects.filter(is_active=True))
    min_watch_percent = serializers.IntegerField(min_value=1, max_value=100, required=False, allow_null=True)
    drip_days = serializers.IntegerField(min_value=0, max_value=3650, required=False, allow_null=True)
    duration_seconds = serializers.IntegerField(min_value=0, max_value=86400 * 2, required=False)
    video_provider_ref = serializers.CharField(max_length=200, required=False, allow_blank=True)
    resources = serializers.SerializerMethodField()
    subtitles = serializers.SerializerMethodField()
    has_video = serializers.SerializerMethodField()
    has_document = serializers.SerializerMethodField()
    has_audio = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()

    class Meta:
        model = Lesson
        fields = ("id", "section", "title", "description", "type", "position", "is_active", "is_preview", "is_mandatory", "allow_download",
                  "completion_mode", "min_watch_percent", "duration_seconds", "drip_days", "prerequisite", "text_content", "external_url", "embed_code",
                  "video_provider_ref", "quiz", "assignment", "live_class", "playback_meta", "resources", "subtitles", "has_video", "has_document",
                  "has_audio", "thumbnail", "created_at")
        read_only_fields = ("position", "is_active", "playback_meta", "created_at")

    def get_resources(self, l):
        return [{"id": r.pk, "title": r.title, "size_bytes": r.size_bytes, "name": r.original_name} for r in l.resources.all()]

    def get_subtitles(self, l):
        return [{"id": s.pk, "language": s.language, "label": s.label} for s in l.subtitles.all()]

    def get_has_video(self, l):
        return bool(l.video_file)

    def get_has_document(self, l):
        return bool(l.document_file)

    def get_has_audio(self, l):
        return bool(l.audio_file)

    def get_thumbnail(self, l):
        return _url(l.thumbnail)

    def validate_title(self, v):
        v = clean_text(v)
        if not v:
            raise serializers.ValidationError("Title is required.")
        return v

    def validate_description(self, v):
        return clean_text(v)

    def validate_text_content(self, v):
        return clean_html(v)

    def validate_embed_code(self, v):
        return clean_text(v)  # code lessons store text only; no raw markup is ever stored for rendering

    def validate_external_url(self, v):
        if v and not v.lower().startswith(("http://", "https://")):
            raise serializers.ValidationError("Only http(s) links are allowed.")
        return v

    def validate_video_provider_ref(self, v):
        if v and not _REF.match(v):
            raise serializers.ValidationError("Contains invalid characters.")
        return v

    def validate(self, attrs):
        inst = self.instance
        get = lambda k, d=None: attrs[k] if k in attrs else (getattr(inst, k, d) if inst else d)
        section = attrs.get("section") or (inst.section if inst else None)
        if inst and "section" in attrs and attrs["section"].pk != inst.section_id:
            raise serializers.ValidationError({"section": "Use the move endpoint to change a lesson's section."})
        ltype = get("type", "text")
        if ltype == "link" and not get("external_url"):
            raise serializers.ValidationError({"external_url": "A link lesson needs a URL."})
        if ltype == "quiz":
            if not get("quiz"):
                raise serializers.ValidationError({"quiz": "A quiz lesson needs a quiz."})
            attrs["completion_mode"] = "assessment"
        if ltype == "assignment":
            if not get("assignment"):
                raise serializers.ValidationError({"assignment": "An assignment lesson needs an assignment."})
            attrs["completion_mode"] = "assessment"
        if get("completion_mode") == "assessment" and ltype not in ("quiz", "assignment"):
            raise serializers.ValidationError({"completion_mode": "Assessment completion is only for quiz and assignment lessons."})
        course_id = section.course_id
        for field in ("quiz", "assignment", "live_class"):
            obj = attrs.get(field)
            if obj is not None and getattr(obj, "course_id", None) != course_id:
                raise serializers.ValidationError({field: "This item belongs to a different course."})
        pre = attrs.get("prerequisite")
        if pre is not None:
            if inst and pre.pk == inst.pk:
                raise serializers.ValidationError({"prerequisite": "A lesson cannot require itself."})
            if pre.section.course_id != course_id or not pre.is_active:
                raise serializers.ValidationError({"prerequisite": "The prerequisite must be an active lesson of the same course."})
            node, seen = pre, set()
            while node is not None and node.pk not in seen:  # no prerequisite cycles
                if inst and node.pk == inst.pk:
                    raise serializers.ValidationError({"prerequisite": "This would create a circular prerequisite chain."})
                seen.add(node.pk)
                node = node.prerequisite
        return attrs

    def create(self, validated):
        section = validated["section"]
        validated["position"] = (section.lessons.aggregate(m=Max("position"))["m"] or -1) + 1
        validated.setdefault("completion_mode", "manual" if validated.get("type") in ("text", "document", "audio", "link", "code") else "auto")
        return super().create(validated)


class LessonUploadSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["video", "document", "audio", "thumbnail", "resource", "subtitle"])
    file = serializers.FileField()
    title = serializers.CharField(required=False, allow_blank=True, max_length=200)
    language = serializers.RegexField(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$", required=False, allow_blank=True, max_length=10)
    label = serializers.CharField(required=False, allow_blank=True, max_length=50)

    def validate_title(self, v):
        return clean_text(v)

    def validate_label(self, v):
        return clean_text(v)


class FAQWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = CourseFAQ
        fields = ("id", "question", "answer", "position")

    def validate_question(self, v):
        return clean_text(v)

    def validate_answer(self, v):
        return clean_html(v)


class RegionalPriceSerializer(serializers.ModelSerializer):
    country = serializers.RegexField(r"^[A-Za-z]{2}$", max_length=2, help_text="ISO 3166-1 alpha-2")
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))

    class Meta:
        model = RegionalPrice
        fields = ("id", "country", "price")
        validators = []

    def validate_country(self, v):
        return v.upper()


class CourseStaffSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(write_only=True)
    user_email = serializers.EmailField(source="user.email", read_only=True)
    user_name = serializers.CharField(source="user.name", read_only=True)

    class Meta:
        model = CourseStaff
        fields = ("id", "email", "user_email", "user_name", "role", "can_edit_content", "can_grade")
