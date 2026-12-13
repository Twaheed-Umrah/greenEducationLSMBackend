from django.core.cache import cache
from django.db.models import Count, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import Course
from apps.catalog.serializers import CourseCardSerializer
from apps.common.context import client_ip
from apps.common.exceptions import NotFound, ServiceError
from apps.common.throttling import throttled
from apps.engagement.serializers import passthrough

from . import services
from .models import Banner, BlogCategory, BlogPost, FeaturedSection, Menu, Partner, SiteFAQ, StaticPage, Testimonial
from .serializers import (BlogCardSerializer, BlogCategorySerializer, BlogDetailSerializer, ContactCreateSerializer, FAQSerializer, MenuSerializer, PartnerSerializer,
                          PublicBannerSerializer, PublicPageSerializer, TestimonialSerializer)

Obj = passthrough

def _courses():
    return Course.objects.filter(status="published", deleted_at__isnull=True).select_related("teacher__teacher_profile", "category")


def live_posts():
    return BlogPost.objects.filter(status="published", published_at__lte=timezone.now()).select_related("author", "category")


class HomeView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="Homepage content: banners (active window), featured sections, testimonials, partners", responses=Obj("Home"))
    def get(self, request, *a, **kw):
        data = cache.get(services.HOME_KEY)
        if data is None:
            now = timezone.now()
            ctx = {"request": request}
            banners = Banner.objects.filter(is_active=True).filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now), Q(ends_at__isnull=True) | Q(ends_at__gt=now))
            sections = []
            for s in FeaturedSection.objects.filter(is_active=True).prefetch_related("categories"):
                if s.kind == "courses":
                    cs = list(_courses().filter(pk__in=s.courses.values("pk"))[:12])
                elif s.kind == "collection":
                    f = {"featured": "is_featured", "trending": "is_trending"}.get(s.collection)
                    qs = _courses().filter(**{f: True}) if f else _courses().order_by({"new": "-published_at", "top-rated": "-rating_avg"}[s.collection])
                    cs = list(qs[:12])
                else:
                    cs = []
                sections.append({"id": s.pk, "title": s.title, "kind": s.kind, "courses": CourseCardSerializer(cs, many=True, context=ctx).data,
                                 "categories": [{"id": c.pk, "name": c.name, "slug": c.slug} for c in s.categories.all()] if s.kind == "categories" else []})
            data = {"banners": PublicBannerSerializer(banners, many=True, context=ctx).data, "sections": sections,
                    "testimonials": TestimonialSerializer(Testimonial.objects.filter(is_active=True), many=True, context=ctx).data,
                    "partners": PartnerSerializer(Partner.objects.filter(is_active=True), many=True, context=ctx).data}
            cache.set(services.HOME_KEY, data, services.HOME_TTL)
        resp = Response(data)
        resp["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
        return resp


class PageListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = PublicPageSerializer
    pagination_class = None

    def get_queryset(self):
        return StaticPage.objects.filter(is_published=True).order_by("title")

    @extend_schema(tags=["CMS"], summary="Published static pages")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)


class PageDetailView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="Static page by slug (about, terms, privacy, refund, ...)", responses=PublicPageSerializer)
    def get(self, request, slug):
        p = StaticPage.objects.filter(slug=slug, is_published=True).first()
        if not p:
            raise NotFound("Page not found.")
        return Response(PublicPageSerializer(p).data)


class FAQListView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="FAQs grouped by category", parameters=[OpenApiParameter("q", str)], responses=Obj("FAQGroups"))
    def get(self, request):
        qs = SiteFAQ.objects.filter(is_active=True)
        q = request.query_params.get("q", "").strip()
        if q:
            qs = qs.filter(Q(question__icontains=q) | Q(answer__icontains=q))
        groups = {}
        for f in qs:
            groups.setdefault(f.category or "General", []).append(FAQSerializer(f).data)
        return Response([{"category": k, "items": v} for k, v in groups.items()])


class MenuView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="Header and footer menus", responses=Obj("Menus"))
    def get(self, request):
        resp = Response({m.location: MenuSerializer(m).data for m in Menu.objects.all()})
        resp["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
        return resp


class BlogListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = BlogCardSerializer

    @extend_schema(tags=["Blog"], summary="Published posts (search q, category slug)", parameters=[OpenApiParameter("q", str), OpenApiParameter("category", str)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)

    def get_queryset(self):
        qs = live_posts()
        p = self.request.query_params
        if p.get("category"):
            qs = qs.filter(category__slug=p["category"])
        if p.get("q", "").strip():
            q = p["q"].strip()
            qs = qs.filter(Q(title__icontains=q) | Q(excerpt__icontains=q) | Q(body__icontains=q))
        return qs


class BlogCategoriesView(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = BlogCategorySerializer
    pagination_class = None

    def get_queryset(self):
        return BlogCategory.objects.annotate(post_count=Count("posts", filter=Q(posts__status="published", posts__published_at__lte=timezone.now()))).filter(post_count__gt=0)

    @extend_schema(tags=["Blog"], summary="Categories that have published posts")
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)


class BlogDetailView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["Blog"], summary="Post by slug", responses=BlogDetailSerializer)
    def get(self, request, slug):
        p = live_posts().filter(slug=slug).first()
        if not p:
            raise NotFound("Post not found.")
        return Response(BlogDetailSerializer(p, context={"request": request}).data)


class SitemapView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="URL data for sitemap generation (published content only)", responses=Obj("Sitemap"))
    def get(self, request):
        return Response({
            "pages": list(StaticPage.objects.filter(is_published=True, noindex=False).values("slug", "updated_at")),
            "posts": list(live_posts().filter(noindex=False).values("slug", "updated_at")),
            "courses": list(Course.objects.filter(status="published", deleted_at__isnull=True).values("slug", "updated_at")),
        })


@throttled("contact", methods=("POST",))
class ContactView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="Contact form (throttled; honeypot field `website` must stay empty)", request=ContactCreateSerializer, responses={201: Obj("Received")})
    def post(self, request):
        ser = ContactCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.submit_contact(ser.validated_data, client_ip(request))
        return Response({"detail": "Thanks, we received your message."}, status=status.HTTP_201_CREATED)


@throttled("contact", methods=("POST",))
class NewsletterSubscribeView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="Subscribe (double opt-in; the response never reveals whether the address was already subscribed)", request=Obj("EmailIn"), responses={202: Obj("Accepted")})
    def post(self, request):
        from rest_framework import serializers as s

        email = s.EmailField().run_validation(request.data.get("email", "")) if request.data.get("email") else None
        if not email:
            raise ServiceError("A valid email is required.", "validation_error", 400, {"email": ["This field is required."]})
        services.subscribe(email, client_ip(request))
        return Response({"detail": "If this address can be subscribed, a confirmation email is on its way."}, status=status.HTTP_202_ACCEPTED)


class NewsletterConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="Confirm a subscription with the emailed token (idempotent)", request=Obj("TokenIn"), responses=Obj("Confirmed"))
    def post(self, request):
        services.confirm(str(request.data.get("token", "")))
        return Response({"detail": "Subscription confirmed."})


class NewsletterUnsubscribeView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(tags=["CMS"], summary="Unsubscribe with the signed token that every newsletter carries (idempotent)", request=Obj("TokenIn"), responses=Obj("Unsubscribed"))
    def post(self, request):
        services.unsubscribe(str(request.data.get("token", "")))
        return Response({"detail": "You have been unsubscribed."})
