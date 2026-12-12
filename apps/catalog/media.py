"""Signed-URL media resolver. The token only proves a URL was issued; access is RE-VALIDATED on every request
(enrollment / ownership / staff permission), so a leaked or stale link cannot outlive the user's entitlement."""
import mimetypes
import os
import re

from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from apps.accounts.authentication import OptionalJWTAuthentication
from apps.common.models import FileAccessLog
from apps.common.uploads import read_media_token
from apps.common.exceptions import Forbidden, NotFound

_REGISTRY = {}


def media_kind(name):
    def deco(fn):
        _REGISTRY[name] = fn
        return fn
    return deco


def _lesson_entitled(user, lesson) -> bool:
    from apps.enrollments import services as enr
    from apps.rbac.services import user_has_perm
    from .services import can_manage_course

    course = lesson.section.course
    if lesson.is_preview and lesson.is_active and course.status == "published":
        return True
    if user is None:
        return False
    if can_manage_course(user, course, content=False) or user_has_perm(user, "course.view"):
        return True
    return enr.has_access(user, course)


def _lesson_field(field):
    def resolve(user, oid):
        from .models import Lesson

        l = Lesson.objects.filter(pk=oid, is_active=True).select_related("section__course").first()
        f = getattr(l, field, None) if l else None
        if not l or not f or not _lesson_entitled(user, l):
            return None
        return f
    return resolve


media_kind("lesson_video")(_lesson_field("video_file"))
media_kind("lesson_doc")(_lesson_field("document_file"))
media_kind("lesson_audio")(_lesson_field("audio_file"))


@media_kind("resource")
def _resource(user, oid):
    from .models import LessonResource

    r = LessonResource.objects.filter(pk=oid).select_related("lesson__section__course").first()
    return r.file if r and _lesson_entitled(user, r.lesson) else None


@media_kind("subtitle")
def _subtitle(user, oid):
    from .models import Subtitle

    s = Subtitle.objects.filter(pk=oid).select_related("lesson__section__course").first()
    return s.file if s and _lesson_entitled(user, s.lesson) else None


def register_resolver(name, fn):
    """Other apps (assessments submissions, certificates, invoices, teacher documents) register their own resolvers."""
    _REGISTRY[name] = fn


def _chunks(fh, start, length, size=1024 * 256):
    try:
        fh.seek(start)
        while length > 0:
            b = fh.read(min(size, length))
            if not b:
                break
            length -= len(b)
            yield b
    finally:
        fh.close()


def _range_response(request, fh, total, ctype):
    """Single-range HTTP Range support so video/audio players can seek."""
    rng = request.META.get("HTTP_RANGE", "")
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip()) if rng else None
    if not m or (not m.group(1) and not m.group(2)):
        r = FileResponse(fh, content_type=ctype)
        r["Accept-Ranges"] = "bytes"
        return r
    if m.group(1):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else total - 1
    else:  # suffix range: last N bytes
        start, end = max(total - int(m.group(2)), 0), total - 1
    end = min(end, total - 1)
    if start > end or start >= total:
        fh.close()
        r = HttpResponse(status=416)
        r["Content-Range"] = f"bytes */{total}"
        return r
    r = StreamingHttpResponse(_chunks(fh, start, end - start + 1), status=206, content_type=ctype)
    r["Content-Range"] = f"bytes {start}-{end}/{total}"
    r["Content-Length"] = str(end - start + 1)
    r["Accept-Ranges"] = "bytes"
    return r


def _client_ip(request):
    return request.META.get("REMOTE_ADDR")


class SecureMediaView(APIView):
    authentication_classes = [OptionalJWTAuthentication]
    permission_classes = [AllowAny]
    schema = None

    def get(self, request, token):
        data = read_media_token(token)
        if not data:
            raise Http404()
        user = request.user if request.user.is_authenticated else None
        # a token minted for a specific user must be presented by that same authenticated user
        if data["u"] and (not user or user.pk != data["u"]):
            raise NotFound()
        resolver = _REGISTRY.get(data["k"])
        f = resolver(user, data["o"]) if resolver else None
        if not f:
            raise NotFound()
        try:
            fh = f.open("rb")
        except (FileNotFoundError, ValueError):
            raise NotFound()
        FileAccessLog.objects.create(user=user, kind=data["k"], object_id=data["o"], path=os.path.basename(f.name)[:200], ip_address=_client_ip(request))
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        resp = _range_response(request, fh, f.size, ctype)
        resp["Cache-Control"] = "private, no-store"
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Content-Disposition"] = f'inline; filename="{os.path.basename(f.name)[:100]}"'
        return resp
