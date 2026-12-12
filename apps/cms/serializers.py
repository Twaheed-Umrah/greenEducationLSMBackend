import re

from rest_framework import serializers

from apps.common.sanitize import clean_html, clean_text
from apps.common.uploads import validate_upload

from .models import Banner, BlogCategory, BlogPost, ContactSubmission, FeaturedSection, Menu, NewsletterSubscriber, Partner, StaticPage, SiteFAQ, Testimonial

SAFE_LINK = re.compile(r"^(/[^\s]*|https://[^\s]+|mailto:[^\s]+|tel:[\d+\-() ]+)$", re.I)


def safe_link(v):
    if v and not SAFE_LINK.match(v):
        raise serializers.ValidationError("Links must be site-relative (/path), https://, mailto: or tel:.")
    return v


class Text(serializers.CharField):
    def to_internal_value(self, data):
        return clean_text(super().to_internal_value(data))


class Html(serializers.CharField):
    def to_internal_value(self, data):
        return clean_html(super().to_internal_value(data))


class ImageField(serializers.ImageField):
    def to_internal_value(self, data):
        validate_upload(data, "image", max_mb=5)
        return super().to_internal_value(data)


def _seo_checks(a):
    sd = a.get("structured_data")
    if sd is not None:
        import json

        if not isinstance(sd, dict) or len(json.dumps(sd)) > 20000:
            raise serializers.ValidationError({"structured_data": "Must be a JSON object under 20 KB."})
    return a


SEO = ("seo_title", "seo_description", "seo_keywords", "og_image", "canonical_url", "noindex", "structured_data")


# ------------------------------------------------------------------ simple content blocks
class BannerSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(default=True)   # multipart forms omit unchecked booleans: keep the model default
    title = Text(max_length=150)
    subtitle = Text(max_length=250, required=False, allow_blank=True)
    cta_label = Text(max_length=40, required=False, allow_blank=True)
    image = ImageField()
    mobile_image = ImageField(required=False)

    class Meta:
        model = Banner
        fields = ("id", "title", "subtitle", "image", "mobile_image", "link_url", "cta_label", "placement", "position", "starts_at", "ends_at", "is_active")

    def validate_link_url(self, v):
        return safe_link(v)

    def validate(self, a):
        s, e = a.get("starts_at", getattr(self.instance, "starts_at", None)), a.get("ends_at", getattr(self.instance, "ends_at", None))
        if s and e and e <= s:
            raise serializers.ValidationError({"ends_at": "Must be after the start."})
        return a


class PublicBannerSerializer(BannerSerializer):
    class Meta(BannerSerializer.Meta):
        fields = ("id", "title", "subtitle", "image", "mobile_image", "link_url", "cta_label", "placement")


class TestimonialSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(default=True)   # multipart forms omit unchecked booleans: keep the model default
    name = Text(max_length=100)
    designation = Text(max_length=100, required=False, allow_blank=True)
    quote = Text(max_length=600)
    avatar = ImageField(required=False)

    class Meta:
        model = Testimonial
        fields = ("id", "name", "designation", "quote", "avatar", "rating", "position", "is_active")

    def validate_rating(self, v):
        if v is not None and not 1 <= v <= 5:
            raise serializers.ValidationError("Rating must be 1-5.")
        return v


class PartnerSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(default=True)   # multipart forms omit unchecked booleans: keep the model default
    name = Text(max_length=100)
    logo = ImageField()

    class Meta:
        model = Partner
        fields = ("id", "name", "logo", "website", "position", "is_active")

    def validate_website(self, v):
        return safe_link(v)


class FAQSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(default=True)   # multipart forms omit unchecked booleans: keep the model default
    category = Text(max_length=60, required=False, allow_blank=True)
    question = Text(max_length=300)
    answer = Html()

    class Meta:
        model = SiteFAQ
        fields = ("id", "category", "question", "answer", "position", "is_active")


class FeaturedSectionSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(default=True)   # multipart forms omit unchecked booleans: keep the model default
    title = Text(max_length=120)

    class Meta:
        model = FeaturedSection
        fields = ("id", "title", "kind", "collection", "courses", "categories", "position", "is_active")

    def validate(self, a):
        kind = a.get("kind", getattr(self.instance, "kind", "courses"))
        if kind == "collection" and not (a.get("collection") or getattr(self.instance, "collection", "")):
            raise serializers.ValidationError({"collection": "Choose a collection."})
        if "courses" in a:
            bad = [c.pk for c in a["courses"] if c.status != "published" or c.deleted_at]
            if bad:
                raise serializers.ValidationError({"courses": f"Only published courses can be featured (not: {bad})."})
        return a


# ------------------------------------------------------------------ pages & blog
class StaticPageSerializer(serializers.ModelSerializer):
    title = Text(max_length=200)
    body = Html()
    slug = serializers.SlugField(max_length=100, required=False)

    class Meta:
        model = StaticPage
        fields = ("id", "slug", "kind", "title", "body", "version", "is_published", "updated_at") + SEO
        read_only_fields = ("version", "updated_at")

    def validate(self, a):
        return _seo_checks(a)


class PublicPageSerializer(StaticPageSerializer):
    class Meta(StaticPageSerializer.Meta):
        fields = ("slug", "kind", "title", "body", "version", "updated_at") + SEO


class BlogCategorySerializer(serializers.ModelSerializer):
    name = Text(max_length=80)
    slug = serializers.SlugField(max_length=100, required=False)
    post_count = serializers.IntegerField(read_only=True, required=False)

    class Meta:
        model = BlogCategory
        fields = ("id", "name", "slug", "post_count")


class BlogPostSerializer(serializers.ModelSerializer):
    title = Text(max_length=200)
    excerpt = Text(max_length=300, required=False, allow_blank=True)
    body = Html()
    slug = serializers.SlugField(max_length=220, required=False)
    author_name = serializers.CharField(source="author.name", read_only=True, default="")
    category_name = serializers.CharField(source="category.name", read_only=True, default="")

    class Meta:
        model = BlogPost
        fields = ("id", "title", "slug", "excerpt", "body", "cover", "category", "category_name", "author_name", "status", "published_at", "updated_at") + SEO
        read_only_fields = ("updated_at",)

    def validate_cover(self, v):
        if v:
            validate_upload(v, "image", max_mb=5)
        return v

    def validate(self, a):
        return _seo_checks(a)


class BlogCardSerializer(BlogPostSerializer):
    class Meta(BlogPostSerializer.Meta):
        fields = ("id", "title", "slug", "excerpt", "cover", "category", "category_name", "author_name", "published_at")


class BlogDetailSerializer(BlogPostSerializer):
    class Meta(BlogPostSerializer.Meta):
        fields = ("id", "title", "slug", "excerpt", "body", "cover", "category", "category_name", "author_name", "published_at") + SEO


# ------------------------------------------------------------------ menus
def _items(items, depth=0):
    if not isinstance(items, list) or len(items) > 30:
        raise serializers.ValidationError("items must be a list of at most 30 entries.")
    out = []
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("label"), str) or not it["label"].strip() or not isinstance(it.get("url", ""), str):
            raise serializers.ValidationError("Each item needs a label and a url.")
        row = {"label": clean_text(it["label"])[:60], "url": safe_link(it.get("url", ""))}
        if it.get("children"):
            if depth >= 1:
                raise serializers.ValidationError("Menus support two levels.")
            row["children"] = _items(it["children"], depth + 1)
        out.append(row)
    return out


class MenuSerializer(serializers.ModelSerializer):
    footer_text = Text(max_length=300, required=False, allow_blank=True)

    class Meta:
        model = Menu
        fields = ("location", "items", "footer_text", "social_links")

    def validate_items(self, v):
        return _items(v)

    def validate_social_links(self, v):
        if not isinstance(v, dict) or len(v) > 12:
            raise serializers.ValidationError("social_links must be an object with at most 12 entries.")
        return {clean_text(str(k))[:30]: safe_link(str(u)) for k, u in v.items()}


# ------------------------------------------------------------------ visitors' forms / inbox
class ContactCreateSerializer(serializers.Serializer):
    name = Text(max_length=100)
    email = serializers.EmailField(max_length=254)
    subject = Text(max_length=200, required=False, allow_blank=True, default="")
    message = Text(max_length=3000, min_length=10)
    website = serializers.CharField(required=False, allow_blank=True, write_only=True)   # honeypot: real users never fill this


class ContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactSubmission
        fields = ("id", "name", "email", "subject", "message", "status", "handled_by", "created_at")
        read_only_fields = ("id", "name", "email", "subject", "message", "handled_by", "created_at")


class SubscriberSerializer(serializers.ModelSerializer):
    status = serializers.SerializerMethodField()

    class Meta:
        model = NewsletterSubscriber
        fields = ("id", "email", "status", "confirmed_at", "unsubscribed_at", "created_at")

    def get_status(self, s):
        return "unsubscribed" if s.unsubscribed_at else ("confirmed" if s.confirmed_at else "pending")
