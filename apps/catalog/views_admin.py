"""Admin-side catalogue management. Every endpoint is gated by granular RBAC permission codes."""
from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError
from apps.common.permissions import require

from . import services
from .models import Bundle, BundleCourse, Category, Course, Review, Tag
from .serializers import (BundleWriteSerializer, CategoryWriteSerializer, CourseWriteSerializer, ReviewDecisionSerializer, ReviewSerializer, TagSerializer)
from .views_teacher import own_course_or_404


def _course(pk):
    c = Course.objects.filter(pk=pk, deleted_at__isnull=True).select_related("teacher").first()
    if not c:
        raise NotFound("Course not found.")
    return c


@extend_schema(tags=["admin-courses"])
class AdminCourseListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("course.view")]
    serializer_class = CourseWriteSerializer
    search_fields = ["title", "teacher__email", "teacher__first_name"]
    filterset_fields = ["status", "category", "teacher", "is_featured", "is_trending", "level"]
    ordering_fields = ["created_at", "updated_at", "enrolled_count", "price"]
    ordering = ["-updated_at"]

    def get_queryset(self):
        return Course.objects.filter(deleted_at__isnull=True).select_related("teacher", "category")


class AdminCourseCreateSerializer(CourseWriteSerializer):
    teacher = serializers.IntegerField(write_only=True)

    class Meta(CourseWriteSerializer.Meta):
        fields = CourseWriteSerializer.Meta.fields + ("teacher",)


@extend_schema(tags=["admin-courses"], request=AdminCourseCreateSerializer, responses={201: CourseWriteSerializer})
class AdminCourseCreateView(APIView):
    """Create a course on behalf of an approved teacher."""

    permission_classes = [IsAuthenticated, require("course.create")]

    def post(self, request):
        from apps.accounts.models import User

        ser = AdminCourseCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        t = User.objects.filter(pk=ser.validated_data.pop("teacher"), role="teacher", status="active", teacher_profile__approval_status="approved").first()
        if not t:
            raise ServiceError("Teacher not found or not approved.", "invalid_teacher")
        c = ser.save(teacher=t)
        log_action(request.user, "course.create_on_behalf", c, teacher=t.pk)
        return Response(CourseWriteSerializer(c).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["admin-courses"])
class AdminCourseDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = CourseWriteSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_permissions(self):
        code = {"GET": "course.view", "PATCH": "course.update", "DELETE": "course.delete"}.get(self.request.method, "course.view")
        return [IsAuthenticated(), require(code)()]

    def get_object(self):
        return _course(self.kwargs["pk"])

    def perform_update(self, ser):
        updated = ser.save()
        if updated.status == "published":
            services.touch_structure(updated, self.request.user, "edited by admin")
        log_action(self.request.user, "course.update", updated, fields=sorted(ser.validated_data.keys()))

    def retrieve(self, request, *a, **kw):
        data = CourseWriteSerializer(self.get_object()).data
        data["enrollment_impact"] = services.enrollment_impact(self.get_object())
        return Response(data)

    def destroy(self, request, *a, **kw):
        services.delete_course(request.user, self.get_object())
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["admin-courses"], request=ReviewDecisionSerializer, responses={200: CourseWriteSerializer})
class AdminCourseReviewView(APIView):
    permission_classes = [IsAuthenticated, require("course.approve", "course.reject", any_of=True)]

    def post(self, request, pk):
        ser = ReviewDecisionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        with transaction.atomic():
            c = services.review_course(request.user, _course(pk), ser.validated_data["decision"], ser.validated_data.get("comments", ""))
        return Response(CourseWriteSerializer(c).data)


class FlagsSerializer(serializers.Serializer):
    is_featured = serializers.BooleanField(required=False)
    is_trending = serializers.BooleanField(required=False)


@extend_schema(tags=["admin-courses"], request=FlagsSerializer, responses={200: CourseWriteSerializer})
class AdminCourseFlagsView(APIView):
    permission_classes = [IsAuthenticated, require("course.feature")]

    def post(self, request, pk):
        c = _course(pk)
        ser = FlagsSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        for k, v in ser.validated_data.items():
            if hasattr(c, k):
                setattr(c, k, v)
        c.save()
        log_action(request.user, "course.flags", c, **ser.validated_data)
        return Response(CourseWriteSerializer(c).data)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=1000)


@extend_schema(tags=["admin-courses"], request=ReasonSerializer, responses={200: CourseWriteSerializer})
class AdminCourseActionView(APIView):
    """unpublish | archive | restore | duplicate"""

    def get_permissions(self):
        code = {"unpublish": "course.publish", "archive": "course.archive", "restore": "course.update", "duplicate": "course.create"}.get(getattr(self, "kwargs", {}).get("action"), "course.update")
        return [IsAuthenticated(), require(code)()]

    def post(self, request, pk, action):
        c, reason = _course(pk), (request.data.get("reason") or "")
        if action == "unpublish":
            c = services.unpublish(request.user, c, reason)
        elif action == "archive":
            c = services.archive(request.user, c, reason)
        elif action == "restore":
            c = services.restore_to_draft(request.user, c)
        elif action == "duplicate":
            return Response(CourseWriteSerializer(services.duplicate_course(request.user, c)).data, status=status.HTTP_201_CREATED)
        else:
            raise NotFound()
        return Response(CourseWriteSerializer(c).data)


# ---- categories / tags / bundles
@extend_schema(tags=["admin-catalog"])
class AdminCategoryListCreateView(generics.ListCreateAPIView):
    serializer_class = CategoryWriteSerializer
    queryset = Category.objects.all().order_by("position", "name")
    pagination_class = None

    def perform_create(self, ser):
        c = ser.save(slug=ser.validated_data.get("slug") or services.unique_slug(Category, ser.validated_data["name"]))
        log_action(self.request.user, "category.create", c)

    def get_permissions(self):
        return [IsAuthenticated(), require("category.create" if self.request.method == "POST" else "category.view")()]


@extend_schema(tags=["admin-catalog"])
class AdminCategoryDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = CategoryWriteSerializer
    queryset = Category.objects.all()
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_permissions(self):
        code = {"GET": "category.view", "PATCH": "category.update", "DELETE": "category.delete"}.get(self.request.method, "category.view")
        return [IsAuthenticated(), require(code)()]

    def perform_destroy(self, inst):
        if inst.courses.filter(deleted_at__isnull=True).exists() or inst.children.exists():
            raise Conflict("Category has courses or subcategories; move them first.", "category_in_use")
        log_action(self.request.user, "category.delete", inst)
        inst.delete()


@extend_schema(tags=["admin-catalog"])
class AdminTagListCreateView(generics.ListCreateAPIView):
    serializer_class = TagSerializer
    queryset = Tag.objects.order_by("name")
    search_fields = ["name"]

    def perform_create(self, ser):
        ser.save(slug=ser.validated_data.get("slug") or services.unique_slug(Tag, ser.validated_data["name"]))

    def get_permissions(self):
        return [IsAuthenticated(), require("tag.create" if self.request.method == "POST" else "tag.view")()]


@extend_schema(tags=["admin-catalog"], request=None, responses={204: None})
class AdminTagDeleteView(APIView):
    permission_classes = [IsAuthenticated, require("tag.delete")]

    def delete(self, request, pk):
        t = Tag.objects.filter(pk=pk).first()
        if not t:
            raise NotFound()
        log_action(request.user, "tag.delete", t)
        t.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["admin-catalog"])
class AdminBundleListCreateView(generics.ListCreateAPIView):
    serializer_class = BundleWriteSerializer
    queryset = Bundle.objects.all().order_by("-created_at")

    def get_permissions(self):
        return [IsAuthenticated(), require("bundle.create" if self.request.method == "POST" else "bundle.view")()]

    @transaction.atomic
    def perform_create(self, ser):
        ids = ser.validated_data.pop("course_ids")
        slug = ser.validated_data.get("slug") or services.unique_slug(Bundle, ser.validated_data["title"])
        b = ser.save(slug=slug)
        BundleCourse.objects.bulk_create([BundleCourse(bundle=b, course_id=cid, position=i) for i, cid in enumerate(ids)])
        log_action(self.request.user, "bundle.create", b)


@extend_schema(tags=["admin-catalog"])
class AdminBundleDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = BundleWriteSerializer
    queryset = Bundle.objects.all()
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_permissions(self):
        code = {"GET": "bundle.view", "PATCH": "bundle.update", "DELETE": "bundle.delete"}.get(self.request.method, "bundle.view")
        return [IsAuthenticated(), require(code)()]

    @transaction.atomic
    def perform_update(self, ser):
        ids = ser.validated_data.pop("course_ids", None)
        b = ser.save()
        if ids is not None:
            b.bundlecourse_set.all().delete()
            BundleCourse.objects.bulk_create([BundleCourse(bundle=b, course_id=cid, position=i) for i, cid in enumerate(ids)])
        log_action(self.request.user, "bundle.update", b)

    def perform_destroy(self, inst):
        # past orders keep their own item snapshots, so deleting the bundle never alters history
        log_action(self.request.user, "bundle.delete", inst)
        inst.delete()


# ---- review moderation
class ReviewModerationSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["published", "hidden"])


@extend_schema(tags=["admin-reviews"], responses=ReviewSerializer(many=True))
class AdminReviewListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, require("review.view")]
    serializer_class = ReviewSerializer
    filterset_fields = ["course", "rating", "status"]
    search_fields = ["comment", "user__email"]

    def get_queryset(self):
        return Review.objects.select_related("user", "course").order_by("-created_at")


@extend_schema(tags=["admin-reviews"], request=ReviewModerationSerializer, responses={200: ReviewSerializer})
class AdminReviewModerateView(APIView):
    permission_classes = [IsAuthenticated, require("review.update")]

    def post(self, request, pk):
        r = Review.objects.filter(pk=pk).first()
        if not r:
            raise NotFound()
        ser = ReviewModerationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(ReviewSerializer(services.moderate_review(request.user, r, ser.validated_data["status"])).data)
