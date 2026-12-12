from django.contrib.postgres.search import TrigramSimilarity
from django.db.models import Prefetch
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authentication import OptionalJWTAuthentication
from apps.common.exceptions import Forbidden, NotFound, ServiceError
from apps.common.throttling import throttled

from . import services
from .filters import CourseFilter
from .models import Bundle, Category, Course, Lesson, Review, Section, Wishlist
from .serializers import (BundleSerializer, CategorySerializer, CourseCardSerializer, CourseDetailSerializer, LessonOutlineSerializer, ReviewSerializer,
                          ReviewWriteSerializer)

PUBLIC = dict(authentication_classes=[OptionalJWTAuthentication], permission_classes=[AllowAny])


def published_courses():
    return (Course.objects.filter(status="published", deleted_at__isnull=True).select_related("teacher__teacher_profile", "category"))


def _country(request):
    return (request.query_params.get("country") or "").upper()[:2]


@extend_schema(tags=["catalog"], parameters=[OpenApiParameter("country", str, description="ISO country for regional pricing")])
@throttled("browse")
class CourseListView(generics.ListAPIView):
    """Course catalogue: filters (category, free/paid, rating, level, language, duration, instructor, certificate), search, sorting, pagination."""

    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]
    serializer_class = CourseCardSerializer
    filterset_class = CourseFilter
    ordering_fields = ["published_at", "price", "rating_avg", "enrolled_count"]
    ordering = ["-published_at", "-id"]

    def get_queryset(self):
        return published_courses()

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "country": _country(self.request)}


@extend_schema(tags=["catalog"], parameters=[OpenApiParameter("limit", int)])
@throttled("browse")
class CourseCollectionView(generics.ListAPIView):
    """Home-page collections: featured | trending | new | top-rated | popular."""

    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]
    serializer_class = CourseCardSerializer
    pagination_class = None

    def get_queryset(self):
        name = self.kwargs["name"]
        qs = published_courses()
        qs = {"featured": qs.filter(is_featured=True).order_by("-published_at"), "trending": qs.filter(is_trending=True).order_by("-enrolled_count"),
              "new": qs.order_by("-published_at"), "top-rated": qs.filter(rating_count__gt=0).order_by("-rating_avg", "-rating_count"),
              "popular": qs.order_by("-enrolled_count")}.get(name)
        if qs is None:
            raise NotFound("Unknown collection.")
        try:
            limit = min(int(self.request.query_params.get("limit", 12)), 50)
        except ValueError:
            limit = 12
        return qs[:limit]


@extend_schema(tags=["catalog"], parameters=[OpenApiParameter("q", str, required=True)], responses=OpenApiTypes.OBJECT)
@throttled("search")
class CourseSuggestView(APIView):
    """Autocomplete with typo tolerance (trigram similarity)."""

    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()
        if len(q) < 2:
            return Response([])
        qs = (published_courses().annotate(sim=TrigramSimilarity("title", q)).filter(sim__gt=0.2) | published_courses().filter(title__icontains=q)).distinct()
        rows = qs.order_by("-enrolled_count")[:8]
        return Response([{"title": c.title, "slug": c.slug} for c in rows])


@extend_schema(tags=["catalog"], responses=CourseDetailSerializer)
@throttled("browse")
class CourseDetailView(generics.RetrieveAPIView):
    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]
    serializer_class = CourseDetailSerializer
    lookup_field = "slug"

    def get_queryset(self):
        return published_courses().prefetch_related(Prefetch("sections", queryset=Section.objects.filter(is_active=True).prefetch_related("lessons")), "faqs", "tags")

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "country": _country(self.request)}


@extend_schema(tags=["catalog"], responses={200: LessonOutlineSerializer})
@throttled("browse")
class FreePreviewLessonView(APIView):
    """Free-preview lessons: content readable without enrollment. Everything else is 404 here."""

    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]

    def get(self, request, slug, lesson_id):
        from .lesson_access import lesson_payload

        lesson = (Lesson.objects.filter(pk=lesson_id, is_preview=True, is_active=True, section__is_active=True, section__course__slug=slug,
                                        section__course__status="published").select_related("section__course").first())
        if not lesson:
            raise NotFound()
        return Response(lesson_payload(lesson, request.user if request.user.is_authenticated else None, preview=True))


@extend_schema(tags=["catalog"], responses=CategorySerializer(many=True))
class CategoryTreeView(APIView):
    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]

    def get(self, request):
        cats = list(Category.objects.filter(is_active=True))
        cmap = {}
        for c in cats:
            if c.parent_id:
                cmap.setdefault(c.parent_id, []).append(c)
        roots = [c for c in cats if not c.parent_id]
        return Response(CategorySerializer(roots, many=True, context={"children_map": cmap}).data)


@extend_schema(tags=["catalog"], parameters=[OpenApiParameter("ids", str, description="comma separated course ids (max 4)")], responses=OpenApiTypes.OBJECT)
class CourseCompareView(APIView):
    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]

    def get(self, request):
        try:
            ids = [int(x) for x in (request.query_params.get("ids") or "").split(",") if x][:4]
        except ValueError:
            raise ServiceError("ids must be integers.", "invalid_ids")
        if len(ids) < 2:
            raise ServiceError("Provide 2 to 4 course ids.", "invalid_ids")
        cs = published_courses().filter(pk__in=ids)
        rows = []
        for c in cs:
            rows.append({**CourseCardSerializer(c, context={"request": request}).data, "requirements": c.requirements, "outcomes": c.outcomes,
                         "lessons": Lesson.objects.filter(section__course=c, is_active=True, section__is_active=True).count(),
                         "access": "lifetime" if c.validity_days is None else f"{c.validity_days} days"})
        return Response(rows)


@extend_schema(tags=["catalog"], responses=BundleSerializer(many=True))
class BundleListView(generics.ListAPIView):
    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]
    serializer_class = BundleSerializer
    queryset = Bundle.objects.filter(is_active=True)


@extend_schema(tags=["catalog"], responses=BundleSerializer)
class BundleDetailView(generics.RetrieveAPIView):
    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]
    serializer_class = BundleSerializer
    queryset = Bundle.objects.filter(is_active=True)
    lookup_field = "slug"


# ------------------------------------------------------------------ reviews
@extend_schema(tags=["reviews"])
class CourseReviewsView(generics.ListAPIView):
    authentication_classes, permission_classes = PUBLIC["authentication_classes"], PUBLIC["permission_classes"]
    serializer_class = ReviewSerializer

    def get_queryset(self):
        return Review.objects.filter(course__slug=self.kwargs["slug"], course__status="published", status="published").select_related("user")


@extend_schema(tags=["reviews"], request=ReviewWriteSerializer, responses={200: ReviewSerializer})
@throttled("messaging")
class MyReviewView(APIView):
    """Create/update (PUT), read (GET) or delete (DELETE) the caller's own review of a course."""

    def _course(self, slug):
        c = published_courses().filter(slug=slug).first() or Course.objects.filter(slug=slug, deleted_at__isnull=True).first()
        if not c:
            raise NotFound()
        return c

    def get(self, request, slug):
        r = Review.objects.filter(course__slug=slug, user=request.user).first()
        if not r:
            raise NotFound()
        return Response(ReviewSerializer(r).data)

    def put(self, request, slug):
        ser = ReviewWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        review, created = services.upsert_review(request.user, self._course(slug), ser.validated_data["rating"], ser.validated_data.get("comment", ""))
        return Response(ReviewSerializer(review).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    def delete(self, request, slug):
        r = Review.objects.filter(course__slug=slug, user=request.user).first()
        if not r:
            raise NotFound()
        services.delete_review(request.user, r)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ wishlist
@extend_schema(tags=["student"], responses=CourseCardSerializer(many=True))
class WishlistView(generics.ListAPIView):
    serializer_class = CourseCardSerializer

    def get_queryset(self):
        return published_courses().filter(wishlisted_by__user=self.request.user).order_by("-wishlisted_by__created_at")


@extend_schema(tags=["student"], request=None, responses={200: None})
class WishlistToggleView(APIView):
    def post(self, request, course_id):
        c = published_courses().filter(pk=course_id).first()
        if not c:
            raise NotFound()
        services.toggle_wishlist(request.user, c, True)
        return Response({"wishlisted": True})

    def delete(self, request, course_id):
        Wishlist.objects.filter(user=request.user, course_id=course_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
