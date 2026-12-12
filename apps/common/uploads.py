"""Upload validation (extension + declared MIME + magic bytes + size), private storage and signed expiring media URLs."""
import os
import re

from django.conf import settings
from django.core import signing
from django.core.files.storage import FileSystemStorage

from .exceptions import ServiceError


class PrivateStorage(FileSystemStorage):
    """Files that must never be served directly: access goes through the signed, re-authorised media endpoint."""

    @property
    def base_location(self):
        return str(settings.PRIVATE_MEDIA_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    @property
    def base_url(self):
        return None


def private_storage():
    return PrivateStorage()


_MAGIC = {
    ".jpg": [b"\xff\xd8\xff"], ".jpeg": [b"\xff\xd8\xff"], ".png": [b"\x89PNG\r\n\x1a\n"], ".gif": [b"GIF87a", b"GIF89a"], ".webp": [b"RIFF"],
    ".pdf": [b"%PDF"], ".zip": [b"PK\x03\x04"], ".docx": [b"PK\x03\x04"], ".pptx": [b"PK\x03\x04"], ".xlsx": [b"PK\x03\x04"],
    ".doc": [b"\xd0\xcf\x11\xe0"], ".ppt": [b"\xd0\xcf\x11\xe0"], ".xls": [b"\xd0\xcf\x11\xe0"],
    ".webm": [b"\x1a\x45\xdf\xa3"], ".mkv": [b"\x1a\x45\xdf\xa3"], ".ogg": [b"OggS"], ".wav": [b"RIFF"], ".mp3": [b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"],
    ".vtt": [b"WEBVTT", b"\xef\xbb\xbfWEBVTT"],
}
_FTYP = {".mp4", ".mov", ".m4a"}
_TEXT = {".txt", ".csv", ".srt"}


def _magic_ok(ext: str, head: bytes) -> bool:
    if ext in _FTYP:
        return head[4:8] == b"ftyp"
    if ext in _TEXT:
        return b"\x00" not in head
    sigs = _MAGIC.get(ext)
    return any(head.startswith(s) for s in sigs) if sigs else False


def safe_name(name: str) -> str:
    base = os.path.basename(name or "file").replace("\x00", "")
    base = re.sub(r"[^\w.\- ()]", "_", base).strip(". ") or "file"
    return base[-150:]


def validate_upload(f, category: str, *, max_mb: int | None = None) -> str:
    """Validates an uploaded file and returns its sanitised original name. Raises ServiceError(400) when unacceptable."""
    rules = settings.UPLOAD_ALLOWED.get(category)
    if not rules:
        raise ServiceError("Unsupported upload category.", "invalid_file")
    name = safe_name(getattr(f, "name", ""))
    ext = os.path.splitext(name)[1].lower()
    if ext not in rules["ext"]:
        raise ServiceError(f"File type {ext or '(none)'} is not allowed.", "invalid_file_type")
    limit = (max_mb or settings.UPLOAD_MAX_MB.get(category, 25)) * 1024 * 1024
    if f.size is None or f.size <= 0:
        raise ServiceError("The file is empty.", "invalid_file")
    if f.size > limit:
        raise ServiceError(f"File is too large (limit {limit // (1024 * 1024)} MB).", "file_too_large")
    ctype = (getattr(f, "content_type", "") or "").split(";")[0].strip().lower()
    if ctype and ctype not in rules["mime"]:
        raise ServiceError("The file's declared type is not allowed.", "invalid_file_type")
    pos = f.tell() if hasattr(f, "tell") else 0
    head = f.read(16)
    f.seek(pos)
    if not _magic_ok(ext, head):
        raise ServiceError("The file content does not match its extension.", "invalid_file_content")
    return name


# ---- signed, expiring media links
def signed_media_url(kind: str, object_id: int, user_id: int = 0) -> str:
    token = signing.dumps({"k": kind, "o": int(object_id), "u": int(user_id)}, salt=settings.MEDIA_SIGNING_SALT, compress=True)
    return f"{settings.BACKEND_URL.rstrip('/')}/api/v1/media/secure/{token}/"


def read_media_token(token: str) -> dict | None:
    try:
        d = signing.loads(token, salt=settings.MEDIA_SIGNING_SALT, max_age=settings.SIGNED_URL_TTL_SECONDS)
        return d if isinstance(d, dict) and {"k", "o", "u"} <= d.keys() else None
    except signing.BadSignature:
        return None
