"""Runtime platform settings (admin-editable) layered over environment defaults. Reads are cached briefly and fail open to defaults."""
import logging
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

DEFAULTS = {
    "gst_rate_percent": lambda: settings.GST_RATE_PERCENT, "default_commission_percent": lambda: settings.DEFAULT_COMMISSION_PERCENT, "tds_percent": lambda: settings.TDS_PERCENT,
    "refund_window_days": lambda: settings.REFUND_WINDOW_DAYS, "refund_max_progress_percent": lambda: settings.REFUND_MAX_PROGRESS_PERCENT,
    "review_min_progress_percent": lambda: settings.REVIEW_MIN_PROGRESS_PERCENT, "min_payout_amount": lambda: settings.MIN_PAYOUT_AMOUNT,
    "site_name": lambda: settings.SITE_NAME, "support_email": lambda: "", "maintenance_message": lambda: "We are performing maintenance and will be back shortly.",
}
_CACHE_PREFIX = "ps:"


def get_setting(key: str, default=None):
    from .models import PlatformSetting

    try:
        hit = cache.get(_CACHE_PREFIX + key)
        if hit is not None:
            return hit["v"]
    except Exception:
        pass
    try:
        row = PlatformSetting.objects.filter(key=key, is_secret=False).first()
    except Exception:
        row = None
    if row is not None:
        val = (row.value or {}).get("v")
    else:
        val = DEFAULTS[key]() if key in DEFAULTS else default
    try:
        cache.set(_CACHE_PREFIX + key, {"v": val}, 60)
    except Exception:
        pass
    return val


def set_setting(key: str, value, user=None, description=""):
    from .models import PlatformSetting

    PlatformSetting.objects.update_or_create(key=key, defaults={"value": {"v": value}, "updated_by": user, "is_secret": False, **({"description": description} if description else {})})
    try:
        cache.delete(_CACHE_PREFIX + key)
    except Exception:
        pass


def feature_enabled(key: str) -> bool:
    from .models import FeatureToggle

    ck = f"ft:{key}"
    try:
        hit = cache.get(ck)
        if hit is not None:
            return bool(hit["v"])
    except Exception:
        pass
    try:
        row = FeatureToggle.objects.filter(key=key).first()
    except Exception:
        row = None
    val = row.enabled if row else bool(settings.FEATURE_DEFAULTS.get(key, False))
    try:
        cache.set(ck, {"v": val}, 30)
    except Exception:
        pass
    return val


def set_feature(key: str, enabled: bool, user=None):
    from .models import FeatureToggle

    FeatureToggle.objects.update_or_create(key=key, defaults={"enabled": enabled, "updated_by": user})
    try:
        cache.delete(f"ft:{key}")
    except Exception:
        pass


def _dec(key) -> Decimal:
    return Decimal(str(get_setting(key)))


def gst_rate() -> Decimal:
    return _dec("gst_rate_percent")


def default_commission() -> Decimal:
    return _dec("default_commission_percent")


def tds_rate() -> Decimal:
    return _dec("tds_percent")


def refund_window_days() -> int:
    return int(get_setting("refund_window_days"))


def refund_max_progress() -> int:
    return int(get_setting("refund_max_progress_percent"))


def review_min_progress() -> int:
    return int(get_setting("review_min_progress_percent"))


def min_payout_amount() -> Decimal:
    return _dec("min_payout_amount")


# ------------------------------------------------------------------ editable settings registry (non-secret; secrets stay in environment variables)
from decimal import InvalidOperation  # noqa: E402


def _dec_range(lo, hi):
    def v(x):
        try:
            d = Decimal(str(x))
        except (InvalidOperation, ValueError):
            raise ValueError("must be a number")
        if not Decimal(lo) <= d <= Decimal(hi):
            raise ValueError(f"must be between {lo} and {hi}")
        return str(d.quantize(Decimal("0.01")))
    return v


def _int_range(lo, hi):
    def v(x):
        if isinstance(x, bool) or not str(x).lstrip("-").isdigit():
            raise ValueError("must be a whole number")
        if not lo <= int(x) <= hi:
            raise ValueError(f"must be between {lo} and {hi}")
        return int(x)
    return v


def _text(max_len, allow_blank=True):
    def v(x):
        from apps.common.sanitize import clean_text

        if not isinstance(x, str):
            raise ValueError("must be text")
        x = clean_text(x).strip()
        if not x and not allow_blank:
            raise ValueError("cannot be empty")
        if len(x) > max_len:
            raise ValueError(f"at most {max_len} characters")
        return x
    return v


def _email(x):
    from django.core.validators import validate_email

    if x == "":
        return x
    try:
        validate_email(x)
    except Exception:
        raise ValueError("must be a valid email")
    return x.lower()


def _https_url(x):
    if x == "":
        return x
    if not isinstance(x, str) or not x.lower().startswith("https://") or len(x) > 500 or " " in x:
        raise ValueError("must be an https:// URL")
    return x


def _choice(*opts):
    def v(x):
        if x not in opts:
            raise ValueError(f"must be one of {list(opts)}")
        return x
    return v


def _tracking_id(x):
    import re

    if x == "":
        return x
    if not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9_\-]{3,40}", x):
        raise ValueError("must be 3-40 letters, digits, - or _")
    return x


EDITABLE = {
    "site_name": ("Site name", _text(60, False)), "support_email": ("Support email", _email), "logo_url": ("Logo URL", _https_url), "favicon_url": ("Favicon URL", _https_url),
    "default_language": ("Default language", _choice("en", "hi", "ta", "te", "bn", "mr", "gu", "kn", "ml", "pa")), "display_timezone": ("Display timezone", _text(40, False)),
    "gst_rate_percent": ("GST %", _dec_range(0, 40)), "default_commission_percent": ("Default platform commission %", _dec_range(0, 100)), "tds_percent": ("TDS %", _dec_range(0, 40)),
    "refund_window_days": ("Refund window (days)", _int_range(0, 365)), "refund_max_progress_percent": ("Refund allowed up to progress %", _int_range(0, 100)),
    "review_min_progress_percent": ("Progress needed to review %", _int_range(0, 100)), "min_payout_amount": ("Minimum payout", _dec_range(0, 1000000)),
    "maintenance_message": ("Maintenance message", _text(300, False)), "password_min_length": ("Minimum password length", _int_range(8, 64)),
    "certificate_default_min_score": ("Default certificate min. quiz score %", _int_range(0, 100)),
    "seo_default_title": ("Default SEO title", _text(70)), "seo_default_description": ("Default SEO description", _text(170)),
    "google_analytics_id": ("Google Analytics ID", _tracking_id), "meta_pixel_id": ("Meta Pixel ID", _tracking_id), "google_site_verification": ("Search console verification", _tracking_id),
}
DEFAULTS.setdefault("logo_url", lambda: "")
DEFAULTS.setdefault("favicon_url", lambda: "")
DEFAULTS.setdefault("default_language", lambda: "en")
DEFAULTS.setdefault("display_timezone", lambda: settings.TIME_ZONE)
DEFAULTS.setdefault("password_min_length", lambda: 10)
DEFAULTS.setdefault("certificate_default_min_score", lambda: 0)
for _k in ("seo_default_title", "seo_default_description", "google_analytics_id", "meta_pixel_id", "google_site_verification"):
    DEFAULTS.setdefault(_k, lambda: "")


def validate_setting(key, value):
    if key not in EDITABLE:
        raise KeyError(key)
    return EDITABLE[key][1](value)


def all_settings() -> list[dict]:
    from .models import PlatformSetting

    rows = {r.key: r for r in PlatformSetting.objects.filter(is_secret=False)}
    out = []
    for k, (label, _) in EDITABLE.items():
        r = rows.get(k)
        out.append({"key": k, "label": label, "value": (r.value or {}).get("v") if r else DEFAULTS[k](), "source": "admin" if r else "default", "updated_at": r.updated_at if r else None})
    return out


def clear_caches(scope: str) -> list[str]:
    """Targeted invalidation only: throttling counters and login lockouts also live in the cache and must survive."""
    from .models import FeatureToggle

    keys = []
    if scope in ("settings", "all"):
        keys += [_CACHE_PREFIX + k for k in list(DEFAULTS) + list(EDITABLE)] + [f"ft:{k}" for k in list(settings.FEATURE_DEFAULTS) + list(FeatureToggle.objects.values_list("key", flat=True))]
    if scope in ("content", "all"):
        keys += ["cms:home:v1", "dash:admin:0", "dash:admin:1"]
    cache.delete_many(keys)
    return keys
