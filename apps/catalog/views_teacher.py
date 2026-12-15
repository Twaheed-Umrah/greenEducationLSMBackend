"""Teacher course builder. Every object is authorised against the course (owner / delegated staff / permission)."""
import logging
import shutil
import subprocess

from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.common.audit import log_action
from apps.common.exceptions import Forbidden, NotFound, ServiceError
from apps.common.permissions import IsApprovedTeacher, has_role, require
from apps.common.throttling import throttled
from apps.common.uploads import validate_upload

from . import services
from .models import Course, CourseFAQ, CourseStaff, Lesson, LessonResource, RegionalPrice, Review, Section, Subtitle
from .serializers import (CourseMediaUploadSerializer, CourseStaffSerializer, CourseWriteSerializer, FAQWriteSerializer, LessonTeacherSerializer,
                          LessonUploadSerializer, MoveLessonSerializer, RegionalPriceSerializer, ReorderSerializer, ReviewSerializer, SectionWriteSerializer,
                          VersionSerializer)

logger = logging.getLogger(__name__)
TEACHER_OR_STAFF = [IsAuthenticated]


def own_course_or_404(user, pk, *, content=True, owner_only=False) -> Course:
    c = Course.objects.filter(pk=pk, deleted_at__isnull=True).select_related("teacher").first()
    if not c:
        raise NotFound("Course not found.")
    if owner_only:
        if c.teacher_id != user.pk and not services.user_has_perm(user, "course.update"):
            raise NotFound("Course not found.")
    elif not services.can_manage_course(user, c, content=content):
        raise NotFound("Course not found.")  # do not reveal other teachers' courses (IDOR-safe)
    return c


class TeacherOnly(IsApprovedTeacher):
    pass


class CurriculumPermission(BasePermission):
    """Allow admins with course.update permission (and approved teachers)."""

    def has_permission(self, request, view):
        return bool(require("course.update")().has_permission(request, view) or IsApprovedTeacher().has_permission(request, view))


# ---------------------------------------------------------------- courses
@extend_schema(tags=["teacher-courses"])
class TeacherCourseListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, TeacherOnly]
    serializer_class = CourseWriteSerializer
    http_method_names = ["get", "head", "options"]
    search_fields = ["title"]
    filterset_fields = ["status", "category"]
    ordering = ["-updated_at"]

    def get_queryset(self):
        u = self.request.user
        return Course.objects.filter(deleted_at__isnull=True).filter(teacher=u) | Course.objects.filter(deleted_at__isnull=True, staff__user=u)

    def perform_create(self, ser):
        c = ser.save(teacher=self.request.user)
        log_action(self.request.user, "course.create", c)


@extend_schema(tags=["teacher-courses"])
class TeacherCourseDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated, TeacherOnly]
    serializer_class = CourseWriteSerializer
    http_method_names = ["get", "head", "options"]

    def get_object(self):
        return own_course_or_404(self.request.user, self.kwargs["pk"], content=self.request.method == "GET" or True)

    def perform_update(self, ser):
        course = ser.instance
        before = {"price": str(course.price), "status": course.status}
        updated = ser.save()
        if course.status == "published":  # metadata/pricing edits to a live course are versioned
            services.touch_structure(updated, self.request.user, "details updated")
        log_action(self.request.user, "course.update", updated, before=before, fields=sorted(ser.validated_data.keys()))

    def destroy(self, request, *args, **kwargs):
        services.delete_course(request.user, self.get_object())
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-courses"], request=None, responses={200: CourseWriteSerializer})
class TeacherCourseActionView(APIView):
    """submit | withdraw | unpublish | archive | restore | duplicate"""

    permission_classes = [IsAuthenticated, TeacherOnly]

    def post(self, request, pk, action):
        course = own_course_or_404(request.user, pk, owner_only=action in ("unpublish", "archive", "restore"))
        if action == "submit":
            c = services.submit_for_approval(request.user, course)
        elif action == "withdraw":
            c = services.withdraw_submission(request.user, course)
        elif action == "unpublish":
            c = services.unpublish(request.user, course, request.data.get("reason", ""))
        elif action == "archive":
            c = services.archive(request.user, course, request.data.get("reason", ""))
        elif action == "restore":
            c = services.restore_to_draft(request.user, course)
        elif action == "duplicate":
            c = services.duplicate_course(request.user, course, new_teacher=request.user)
            return Response(CourseWriteSerializer(c).data, status=status.HTTP_201_CREATED)
        else:
            raise NotFound()
        return Response(CourseWriteSerializer(c).data)


@extend_schema(tags=["teacher-courses"], request={"multipart/form-data": CourseMediaUploadSerializer}, responses={200: CourseWriteSerializer})
@throttled("upload")
class TeacherCourseMediaView(APIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, pk):
        course = own_course_or_404(request.user, pk)
        ser = CourseMediaUploadSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        f, kind = ser.validated_data["file"], ser.validated_data["kind"]
        validate_upload(f, "image" if kind == "thumbnail" else "video")
        setattr(course, kind, f)
        course.save(update_fields=[kind, "updated_at"])
        return Response(CourseWriteSerializer(course).data)


@extend_schema(tags=["teacher-courses"], responses=VersionSerializer(many=True))
class TeacherCourseVersionsView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, TeacherOnly]
    serializer_class = VersionSerializer
    pagination_class = None

    def get_queryset(self):
        return own_course_or_404(self.request.user, self.kwargs["pk"]).versions.all()


# ---------------------------------------------------------------- curriculum
@extend_schema(tags=["teacher-curriculum"])
class TeacherSectionListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    serializer_class = SectionWriteSerializer
    pagination_class = None

    def get_queryset(self):
        return own_course_or_404(self.request.user, self.kwargs["course_id"]).sections.filter(is_active=True)

    def perform_create(self, ser):
        c = own_course_or_404(self.request.user, self.kwargs["course_id"])
        ser.save(course=c, position=c.sections.count())
        services.touch_structure(c, self.request.user, "section added")


def _section(user, pk) -> Section:
    s = Section.objects.filter(pk=pk).select_related("course").first()
    if not s:
        raise NotFound()
    own_course_or_404(user, s.course_id)
    return s


@extend_schema(tags=["teacher-curriculum"])
class TeacherSectionDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    serializer_class = SectionWriteSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_object(self):
        return _section(self.request.user, self.kwargs["pk"])

    def destroy(self, request, *args, **kwargs):
        services.delete_section(request.user, self.get_object())
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-curriculum"], request=ReorderSerializer, responses={200: None})
class TeacherSectionReorderView(APIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]

    def post(self, request, course_id):
        c = own_course_or_404(request.user, course_id)
        ser = ReorderSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.reorder_sections(request.user, c, ser.validated_data["ids"])
        return Response({"detail": "Sections reordered."})


@extend_schema(tags=["teacher-curriculum"], request=ReorderSerializer, responses={200: None})
class TeacherLessonReorderView(APIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]

    def post(self, request, section_id):
        s = _section(request.user, section_id)
        ser = ReorderSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.reorder_lessons(request.user, s, ser.validated_data["ids"])
        return Response({"detail": "Lessons reordered."})


@extend_schema(tags=["teacher-curriculum"], request=MoveLessonSerializer, responses={200: None})
class TeacherLessonMoveView(APIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]

    def post(self, request, pk):
        lesson = _lesson(request.user, pk)
        ser = MoveLessonSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.move_lesson(request.user, lesson, _section(request.user, ser.validated_data["section"]), ser.validated_data["position"])
        return Response({"detail": "Lesson moved."})


@extend_schema(tags=["teacher-curriculum"])
class TeacherLessonCreateView(generics.CreateAPIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    serializer_class = LessonTeacherSerializer

    def perform_create(self, ser):
        sec = ser.validated_data["section"]
        own_course_or_404(self.request.user, sec.course_id)
        lesson = ser.save()
        services.touch_structure(sec.course, self.request.user, "lesson added")


@extend_schema(tags=["teacher-curriculum"], responses=LessonTeacherSerializer(many=True))
class TeacherSectionLessonsView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    serializer_class = LessonTeacherSerializer
    pagination_class = None

    def get_queryset(self):
        return _section(self.request.user, self.kwargs["section_id"]).lessons.filter(is_active=True).prefetch_related("resources", "subtitles")


def _lesson(user, pk) -> Lesson:
    l = Lesson.objects.filter(pk=pk).select_related("section__course").first()
    if not l:
        raise NotFound()
    own_course_or_404(user, l.section.course_id)
    return l


@extend_schema(tags=["teacher-curriculum"])
class TeacherLessonDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    serializer_class = LessonTeacherSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_object(self):
        return _lesson(self.request.user, self.kwargs["pk"])

    def perform_update(self, ser):
        ser.save()
        services.touch_structure(ser.instance.section.course, self.request.user, "lesson updated")

    def destroy(self, request, *args, **kwargs):
        result = services.delete_lesson(request.user, self.get_object())
        return Response({"result": result}, status=status.HTTP_200_OK)


def _process_media_async(lesson_id):
    try:
        from .tasks import process_lesson_media

        process_lesson_media.delay(lesson_id)
    except Exception:
        logger.exception("could not queue media processing")


@extend_schema(tags=["teacher-curriculum"], request={"multipart/form-data": LessonUploadSerializer}, responses={201: None})
@throttled("upload")
class TeacherLessonUploadView(APIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, pk):
        lesson = _lesson(request.user, pk)
        ser = LessonUploadSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        f, kind = d["file"], d["kind"]
        size = f.size
        cat = {"video": "video", "document": "document", "audio": "audio", "thumbnail": "image", "resource": "document", "subtitle": "subtitle"}[kind]
        original = validate_upload(f, cat)
        meta = {"kind": kind, "name": original, "size_bytes": size, "status": "ready"}
        if kind == "video":
            lesson.video_file = f
            lesson.save(update_fields=["video_file", "updated_at"])
            meta["status"] = "processing"
            _process_media_async(lesson.pk)
        elif kind == "document":
            lesson.document_file = f
            lesson.save(update_fields=["document_file", "updated_at"])
        elif kind == "audio":
            lesson.audio_file = f
            lesson.save(update_fields=["audio_file", "updated_at"])
        elif kind == "thumbnail":
            lesson.thumbnail = f
            lesson.save(update_fields=["thumbnail", "updated_at"])
        elif kind == "resource":
            r = LessonResource.objects.create(lesson=lesson, title=d.get("title") or original, file=f, size_bytes=size, original_name=original)
            meta["id"] = r.pk
        elif kind == "subtitle":
            if not d.get("language"):
                raise serializers.ValidationError({"language": "Required for subtitles."})
            s, _ = Subtitle.objects.update_or_create(lesson=lesson, language=d["language"].lower(), defaults={"label": d.get("label", ""), "file": f})
            meta["id"] = s.pk
        return Response(meta, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-curriculum"], request=None, responses={204: None})
class TeacherLessonResourceDeleteView(APIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]

    def delete(self, request, pk, resource_id):
        lesson = _lesson(request.user, pk)
        deleted, _ = LessonResource.objects.filter(pk=resource_id, lesson=lesson).delete()
        if not deleted:
            raise NotFound()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------- course extras
@extend_schema(tags=["teacher-courses"])
class TeacherFAQView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    serializer_class = FAQWriteSerializer
    pagination_class = None

    def get_queryset(self):
        return own_course_or_404(self.request.user, self.kwargs["course_id"]).faqs.all()

    def perform_create(self, ser):
        ser.save(course=own_course_or_404(self.request.user, self.kwargs["course_id"]))


@extend_schema(tags=["teacher-courses"])
class TeacherFAQDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated, CurriculumPermission]
    serializer_class = FAQWriteSerializer

    def get_object(self):
        f = CourseFAQ.objects.filter(pk=self.kwargs["pk"]).select_related("course").first()
        if not f:
            raise NotFound()
        own_course_or_404(self.request.user, f.course_id)
        return f


@extend_schema(tags=["teacher-courses"])
class TeacherRegionalPriceView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, require("course.update")]
    serializer_class = RegionalPriceSerializer
    pagination_class = None

    def get_queryset(self):
        return own_course_or_404(self.request.user, self.kwargs["course_id"]).regional_prices.all()

    def perform_create(self, ser):
        c = own_course_or_404(self.request.user, self.kwargs["course_id"])
        RegionalPrice.objects.update_or_create(course=c, country=ser.validated_data["country"], defaults={"price": ser.validated_data["price"]})

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        self.perform_create(ser)
        return Response(ser.data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-courses"], request=None, responses={204: None})
class TeacherRegionalPriceDeleteView(APIView):
    permission_classes = [IsAuthenticated, require("course.update")]

    def delete(self, request, course_id, country):
        c = own_course_or_404(request.user, course_id)
        RegionalPrice.objects.filter(course=c, country=country.upper()).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["teacher-courses"])
class TeacherCourseStaffView(generics.ListCreateAPIView):
    """Co-instructors and teaching assistants. Only the course owner may delegate."""

    permission_classes = [IsAuthenticated, require("course.update")]
    serializer_class = CourseStaffSerializer
    pagination_class = None

    def get_queryset(self):
        return own_course_or_404(self.request.user, self.kwargs["course_id"], owner_only=True).staff.select_related("user")

    def create(self, request, *args, **kwargs):
        c = own_course_or_404(request.user, self.kwargs["course_id"], owner_only=True)
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        u = User.objects.filter(email__iexact=ser.validated_data["email"], role="teacher", status="active").first()
        if not u or u.pk == c.teacher_id:
            raise ServiceError("No approved teacher account with that email.", "invalid_staff")
        obj, _ = CourseStaff.objects.update_or_create(course=c, user=u, defaults={"role": ser.validated_data["role"], "can_edit_content": ser.validated_data.get("can_edit_content", False),
                                                                                  "can_grade": ser.validated_data.get("can_grade", True)})
        log_action(request.user, "course.staff_add", c, user=u.pk, role=obj.role)
        return Response(CourseStaffSerializer(obj).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["teacher-courses"], request=None, responses={204: None})
class TeacherCourseStaffDeleteView(APIView):
    permission_classes = [IsAuthenticated, require("course.update")]

    def delete(self, request, course_id, pk):
        c = own_course_or_404(request.user, course_id, owner_only=True)
        CourseStaff.objects.filter(pk=pk, course=c).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------- reviews (teacher side)
class ReplySerializer(serializers.Serializer):
    reply = serializers.CharField(max_length=2000)


@extend_schema(tags=["teacher-reviews"], responses=ReviewSerializer(many=True))
class TeacherReviewListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, TeacherOnly]
    serializer_class = ReviewSerializer
    filterset_fields = ["course", "rating", "status"]

    def get_queryset(self):
        u = self.request.user
        return Review.objects.filter(course__teacher=u).select_related("user", "course")


@extend_schema(tags=["teacher-reviews"], request=ReplySerializer, responses={200: ReviewSerializer})
class TeacherReviewReplyView(APIView):
    permission_classes = [IsAuthenticated, TeacherOnly]

    def post(self, request, pk):
        r = Review.objects.filter(pk=pk).select_related("course").first()
        if not r or not services.can_manage_course(request.user, r.course, content=False):
            raise NotFound()
        ser = ReplySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(ReviewSerializer(services.reply_to_review(request.user, r, ser.validated_data["reply"])).data)
