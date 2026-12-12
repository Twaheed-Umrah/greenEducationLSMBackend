"""Builds the content payload of a lesson. Private media is returned only as short-lived signed URLs, and only
when the caller is entitled (enrolled + unlocked, or the lesson is a free preview, or staff of the course)."""
from django.conf import settings

from apps.common.uploads import signed_media_url

from .models import Lesson


def _playback(lesson, user):
    base = {"speeds": [0.5, 0.75, 1, 1.25, 1.5, 2], "pip_supported": True, "shortcuts": {"play": "space", "seek_back": "ArrowLeft", "seek_forward": "ArrowRight", "fullscreen": "f", "mute": "m"}}
    meta = {**base, **(lesson.playback_meta or {})}
    if user is not None:  # per-viewer dynamic watermark text (the frontend overlays it)
        meta["watermark"] = {"enabled": True, "text": f"{user.email} #{user.pk}"}
    return meta


def lesson_payload(lesson: Lesson, user, *, preview=False, enrollment=None) -> dict:
    uid = user.pk if user else 0
    out = {"id": lesson.pk, "title": lesson.title, "type": lesson.type, "duration_seconds": lesson.duration_seconds, "completion_mode": lesson.completion_mode,
           "min_watch_percent": lesson.min_watch_percent or settings.VIDEO_COMPLETION_THRESHOLD_PERCENT, "is_preview": lesson.is_preview}
    if lesson.type == "text":
        out["text_content"] = lesson.text_content
    if lesson.type == "link":
        out["external_url"] = lesson.external_url
    if lesson.type == "code":
        out["embed_code"] = lesson.embed_code
        out["external_url"] = lesson.external_url
    if lesson.video_file:
        out["video_url"] = signed_media_url("lesson_video", lesson.pk, uid)
        out["playback"] = _playback(lesson, user)
        out["subtitles"] = [{"language": s.language, "label": s.label or s.language, "url": signed_media_url("subtitle", s.pk, uid)} for s in lesson.subtitles.all()]
    if lesson.video_provider_ref:
        out["video_provider_ref"] = lesson.video_provider_ref
        out.setdefault("playback", _playback(lesson, user))
    if lesson.document_file:
        out["document_url"] = signed_media_url("lesson_doc", lesson.pk, uid)
    if lesson.audio_file:
        out["audio_url"] = signed_media_url("lesson_audio", lesson.pk, uid)
    if lesson.thumbnail:
        out["thumbnail"] = lesson.thumbnail.url
    # downloadable resources: never for anonymous free-preview viewers unless the teacher explicitly allowed downloads
    out["resources"] = ([{"id": r.pk, "title": r.title, "size_bytes": r.size_bytes, "name": r.original_name, "url": signed_media_url("resource", r.pk, uid)}
                       for r in lesson.resources.all()] if (not preview or lesson.allow_download) else [])
    if lesson.type == "live" and lesson.live_class_id and not preview:
        lc = lesson.live_class
        out["live_class"] = {"id": lc.pk, "title": lc.title, "start_at": lc.start_at, "duration_minutes": lc.duration_minutes, "provider": lc.provider}
    if lesson.type == "quiz" and lesson.quiz_id:
        out["quiz_id"] = lesson.quiz_id
    if lesson.type == "assignment" and lesson.assignment_id:
        out["assignment_id"] = lesson.assignment_id
    return out
