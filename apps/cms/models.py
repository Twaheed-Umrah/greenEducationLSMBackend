from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import TimeStampedModel

User = settings.AUTH_USER_MODEL


class SEOFields(models.Model):
    seo_title = models.CharField(max_length=70, blank=True)
    seo_description = models.CharField(max_length=170, blank=True)
    seo_keywords = models.CharField(max_length=200, blank=True)
    og_image = models.ImageField(upload_to="cms/og/", blank=True)
    canonical_url = models.URLField(blank=True)
    noindex = models.BooleanField(default=False)
    structured_data = models.JSONField(default=dict, blank=True)  # JSON-LD, validated to be an object by the serializers

    class Meta:
        abstract = True


class Banner(TimeStampedModel):
    """Homepage banners and sliders (placement 'hero' with several active rows = slider)."""

    class Placement(models.TextChoices):
        HERO = "hero"
        STRIP = "strip"
        SIDEBAR = "sidebar"

    title = models.CharField(max_length=150)
    subtitle = models.CharField(max_length=250, blank=True)
    image = models.ImageField(upload_to="cms/banners/")
    mobile_image = models.ImageField(upload_to="cms/banners/", blank=True)
    link_url = models.CharField(max_length=300, blank=True)
    cta_label = models.CharField(max_length=40, blank=True)
    placement = models.CharField(max_length=8, choices=Placement.choices, default=Placement.HERO, db_index=True)
    position = models.PositiveIntegerField(default=0)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("placement", "position", "id")


class FeaturedSection(TimeStampedModel):
    """A curated homepage block: e.g. 'Top picks' listing hand-chosen courses, or a dynamic collection."""

    title = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=[("courses", "Hand-picked courses"), ("collection", "Dynamic collection"), ("categories", "Categories")], default="courses")
    collection = models.CharField(max_length=20, blank=True, choices=[("", ""), ("featured", "Featured"), ("trending", "Trending"), ("new", "New"), ("top-rated", "Top rated")])
    courses = models.ManyToManyField("catalog.Course", blank=True, related_name="+")
    categories = models.ManyToManyField("catalog.Category", blank=True, related_name="+")
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("position", "id")


class Testimonial(TimeStampedModel):
    """Entered and approved by staff; the API never fabricates or auto-generates testimonials."""

    name = models.CharField(max_length=100)
    designation = models.CharField(max_length=100, blank=True)
    quote = models.TextField(max_length=600)
    avatar = models.ImageField(upload_to="cms/testimonials/", blank=True)
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("position", "id")
        constraints = [models.CheckConstraint(condition=Q(rating__isnull=True) | (Q(rating__gte=1) & Q(rating__lte=5)), name="testimonial_rating_1_5")]


class Partner(TimeStampedModel):
    name = models.CharField(max_length=100)
    logo = models.ImageField(upload_to="cms/partners/")
    website = models.URLField(blank=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("position", "id")


class StaticPage(TimeStampedModel, SEOFields):
    class Kind(models.TextChoices):
        ABOUT = "about"
        CONTACT = "contact"
        TERMS = "terms"
        PRIVACY = "privacy"
        REFUND = "refund"
        OTHER = "other"

    slug = models.SlugField(max_length=100, unique=True)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.OTHER)
    title = models.CharField(max_length=200)
    body = models.TextField()   # sanitised HTML
    version = models.PositiveIntegerField(default=1)   # bumped on edit; consent records reference legal-page versions
    is_published = models.BooleanField(default=False, db_index=True)
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class SiteFAQ(TimeStampedModel):
    category = models.CharField(max_length=60, blank=True)
    question = models.CharField(max_length=300)
    answer = models.TextField()
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("category", "position", "id")


class BlogCategory(TimeStampedModel):
    name = models.CharField(max_length=80)
    slug = models.SlugField(max_length=100, unique=True)

    class Meta:
        ordering = ("name",)
        verbose_name_plural = "blog categories"


class BlogPost(TimeStampedModel, SEOFields):
    class Status(models.TextChoices):
        DRAFT = "draft"
        PUBLISHED = "published"

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    excerpt = models.CharField(max_length=300, blank=True)
    body = models.TextField()   # sanitised HTML
    cover = models.ImageField(upload_to="cms/blog/", blank=True)
    category = models.ForeignKey(BlogCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name="posts")
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)
    published_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ("-published_at", "-id")


class Menu(TimeStampedModel):
    """Navigation (header) or footer link groups. `items` = [{"label","url","children":[...]}], validated on write."""

    location = models.CharField(max_length=10, choices=[("header", "Header"), ("footer", "Footer")], unique=True)
    items = models.JSONField(default=list)
    footer_text = models.CharField(max_length=300, blank=True)
    social_links = models.JSONField(default=dict, blank=True)


class ContactSubmission(TimeStampedModel):
    class Status(models.TextChoices):
        NEW = "new"
        HANDLED = "handled"
        SPAM = "spam"

    name = models.CharField(max_length=100)
    email = models.EmailField()
    subject = models.CharField(max_length=200, blank=True)
    message = models.TextField(max_length=3000)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.NEW, db_index=True)
    handled_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class NewsletterSubscriber(TimeStampedModel):
    """Double opt-in: only confirmed rows receive mail; every message carries an unsubscribe token."""

    email = models.EmailField(unique=True)
    token_hash = models.CharField(max_length=64, db_index=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    unsubscribed_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
