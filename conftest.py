import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from apps.accounts import services as acc_services
from apps.accounts.models import User

PASSWORD = "S3cure-Pass!word9"


@pytest.fixture(autouse=True)
def _env(settings, db, tmp_path):
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "lms-tests",
        }
    }
    cache.clear()
    settings.TESTING = True
    settings.THROTTLE_ENABLED = False          # throttle tests turn it on explicitly
    settings.CELERY_TASK_ALWAYS_EAGER = True
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    settings.RAZORPAY_GATEWAY_CLASS = "apps.commerce.testing.FakeGateway"
    settings.RAZORPAY_KEY_ID = "rzp_test_dummy"
    settings.RAZORPAY_KEY_SECRET = "test_secret"
    settings.RAZORPAY_WEBHOOK_SECRET = "whsec_test"
    from apps.commerce.testing import FakeGateway

    FakeGateway.reset()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _immediate_on_commit(request, monkeypatch):
    """pytest wraps tests in a transaction that never commits, so on_commit callbacks would never run. Run them immediately,
    except for tests marked `real_on_commit` (which capture callbacks explicitly)."""
    if request.node.get_closest_marker("real_on_commit"):
        return
    from django.db import transaction

    monkeypatch.setattr(transaction, "on_commit", lambda func, using=None, robust=False: func())


@pytest.fixture
def otp_box(monkeypatch):
    """Capture OTP codes instead of delivering them: otp_box[(target, purpose)] -> code."""
    box = {}
    real_issue = acc_services.deliver_otp

    def fake(otp, code):
        box[(otp.target, otp.purpose)] = code

    monkeypatch.setattr(acc_services, "deliver_otp", fake)
    return box


@pytest.fixture
def client():
    return APIClient()


def make_user(role="student", email=None, password=PASSWORD, verified=True, **kw):
    n = User.objects.count() + 1
    email = email or f"{role}{n}@example.com"
    u = User.objects.create(email=email, name=kw.pop("name", f"{role.title()} {n}"), role=role,
                            email_verified_at=None, **kw)
    u.set_password(password)
    if verified:
        from django.utils import timezone

        u.email_verified_at = timezone.now()
    u.save()
    if role == "teacher":
        from apps.accounts.models import TeacherProfile

        TeacherProfile.objects.get_or_create(user=u, defaults={"slug": f"teacher-{u.pk}", "approval_status": "approved"})
    return u


@pytest.fixture
def user_factory():
    return make_user


def auth_client(user, mfa=False, remember=False):
    c = APIClient()
    tokens = acc_services.issue_tokens(user, None, remember_me=remember, mfa=mfa)
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
    c.tokens = tokens
    return c


@pytest.fixture
def login_client():
    return auth_client


@pytest.fixture
def student():
    return make_user("student")


@pytest.fixture
def teacher():
    return make_user("teacher")


@pytest.fixture
def admin_user():
    return make_user("admin")


@pytest.fixture
def super_admin():
    return make_user("super_admin")

@pytest.fixture
def make_course(db):
    """Factory: a course with one section and lessons. published=True bypasses the workflow only to set up test state."""
    from decimal import Decimal

    from apps.catalog import services as cat
    from apps.catalog.models import Category, Course, Lesson, Section

    def _make(teacher, *, title="Python for Beginners", price="999.00", published=True, lessons=2, preview_first=False, **kw):
        cat_obj, _ = Category.objects.get_or_create(slug="programming", defaults={"name": "Programming"})
        c = Course.objects.create(teacher=teacher, title=title, slug=cat.unique_slug(Course, title), category=cat_obj, price=Decimal(price),
                                  description="A complete hands-on introduction to programming with Python.", outcomes=["Write Python programs"],
                                  status="published" if published else "draft", **kw)
        if published:
            from django.utils import timezone

            c.published_at = timezone.now()
            c.save(update_fields=["published_at"])
        s = Section.objects.create(course=c, title="Basics", position=0)
        for i in range(lessons):
            Lesson.objects.create(section=s, title=f"Lesson {i + 1}", type="text", text_content="hello", position=i, duration_seconds=300,
                                  is_preview=preview_first and i == 0)
        return c

    return _make
