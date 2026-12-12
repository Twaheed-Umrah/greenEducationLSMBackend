import django_filters as df
from django.contrib.postgres.search import TrigramSimilarity
from django.db.models import Q

from .models import Category, Course


class CourseFilter(df.FilterSet):
    category = df.CharFilter(method="f_category", help_text="Category slug (includes its subcategories)")
    is_free = df.BooleanFilter(method="f_free")
    price_min = df.NumberFilter(field_name="price", lookup_expr="gte")
    price_max = df.NumberFilter(field_name="price", lookup_expr="lte")
    min_rating = df.NumberFilter(field_name="rating_avg", lookup_expr="gte")
    level = df.ChoiceFilter(choices=Course.Level.choices)
    language = df.CharFilter(field_name="language", lookup_expr="iexact")
    min_duration = df.NumberFilter(field_name="duration_minutes", lookup_expr="gte", help_text="minutes")
    max_duration = df.NumberFilter(field_name="duration_minutes", lookup_expr="lte", help_text="minutes")
    instructor = df.CharFilter(field_name="teacher__teacher_profile__slug")
    has_certificate = df.BooleanFilter(field_name="certificate_enabled")
    tag = df.CharFilter(field_name="tags__slug")
    q = df.CharFilter(method="f_search", help_text="Search title/subtitle/description; tolerant of typos")
    sort = df.CharFilter(method="f_sort", help_text="popular | rating | newest | price_asc | price_desc")

    class Meta:
        model = Course
        fields = []

    def f_category(self, qs, name, value):
        cat = Category.objects.filter(slug=value).first()
        if not cat:
            return qs.none()
        ids = [cat.pk, *Category.objects.filter(parent=cat).values_list("pk", flat=True)]
        return qs.filter(category_id__in=ids)

    def f_free(self, qs, name, value):
        # "free" means the CURRENT effective price is zero (a sale can make a course free)
        from django.utils import timezone

        now = timezone.now()
        free = Q(price=0) | (Q(discount_price=0) & (Q(sale_starts_at__isnull=True) | Q(sale_starts_at__lte=now)) & (Q(sale_ends_at__isnull=True) | Q(sale_ends_at__gte=now)))
        return qs.filter(free) if value else qs.exclude(free)

    def f_search(self, qs, name, value):
        value = value.strip()
        if not value:
            return qs
        direct = Q(title__icontains=value) | Q(subtitle__icontains=value) | Q(description__icontains=value) | Q(tags__name__icontains=value)
        fuzzy = qs.annotate(sim=TrigramSimilarity("title", value)).filter(sim__gt=0.25)  # typo tolerance
        return (qs.filter(direct) | fuzzy).distinct()

    def f_sort(self, qs, name, value):
        order = {"popular": "-enrolled_count", "rating": "-rating_avg", "newest": "-published_at", "price_asc": "price", "price_desc": "-price"}.get(value)
        return qs.order_by(order, "-id") if order else qs
