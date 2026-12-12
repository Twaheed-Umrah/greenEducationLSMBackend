import json
import logging
import shutil
import subprocess

from celery import shared_task
from django.core.files.base import ContentFile

logger = logging.getLogger(__name__)


@shared_task(name="apps.catalog.tasks.process_lesson_media", bind=True, max_retries=2, soft_time_limit=240)
def process_lesson_media(self, lesson_id):
    """Post-upload processing. With ffprobe/ffmpeg installed: read the real duration and generate a thumbnail.
    When VIDEO_TRANSCODER_URL is configured the file would be handed to that provider (not bundled).
    Without the tools, the upload is simply marked ready - nothing is faked."""
    from .models import Lesson
    from .services import refresh_duration

    lesson = Lesson.objects.select_related("section__course").filter(pk=lesson_id).first()
    if not lesson or not lesson.video_file:
        return "skipped"
    meta = dict(lesson.playback_meta or {})
    path = lesson.video_file.path
    result = "ready"
    if shutil.which("ffprobe"):
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path], capture_output=True, text=True, timeout=60, check=True)
            dur = int(float(json.loads(out.stdout)["format"]["duration"]))
            lesson.duration_seconds = dur
            if shutil.which("ffmpeg") and not lesson.thumbnail:
                th = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(min(5, max(dur // 2, 0))), "-i", path, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                                    capture_output=True, timeout=120, check=True).stdout
                if th:
                    lesson.thumbnail.save(f"lesson-{lesson.pk}.jpg", ContentFile(th), save=False)
        except Exception:
            logger.exception("ffprobe/ffmpeg processing failed for lesson %s", lesson_id)
            result = "probe_failed"
    else:
        result = "ready_no_ffmpeg"
    meta["processing"] = False
    meta["process_result"] = result
    lesson.playback_meta = meta
    lesson.save()
    refresh_duration(lesson.section.course)
    return result


@shared_task(name="apps.catalog.tasks.recalc_course_progress")
def recalc_course_progress(course_id):
    """After the visible curriculum changes, recompute every live enrollment (hidden lessons never reduce progress; shrinking the course
    may complete learners, which triggers certificates through the normal path)."""
    from apps.enrollments.models import Enrollment
    from apps.enrollments.progress import evaluate_completion, recalc

    n = 0
    for enr in Enrollment.objects.filter(course_id=course_id, status="active").iterator(chunk_size=200):
        recalc(enr)
        evaluate_completion(enr)
        n += 1
    return n
