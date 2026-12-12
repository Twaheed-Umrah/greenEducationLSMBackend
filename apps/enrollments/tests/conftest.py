from datetime import timedelta

import pytest
from django.utils import timezone

from apps.catalog.models import Lesson, Section
from apps.enrollments import services
from conftest import auth_client, make_user


@pytest.fixture
def course(teacher, make_course):
    """Published course, 2 text lessons in section 'Basics' plus a second section with one text lesson."""
    c = make_course(teacher, lessons=2)
    s2 = Section.objects.create(course=c, title="Advanced", position=1)
    Lesson.objects.create(section=s2, title="Lesson 3", type="text", text_content="more", position=0, duration_seconds=100)
    return c


@pytest.fixture
def lessons(course):
    return list(Lesson.objects.filter(section__course=course).order_by("section__position", "position"))


@pytest.fixture
def other_teacher():
    return make_user("teacher")


@pytest.fixture
def enrolled(course):
    u = make_user("student")
    services.enroll(u, course, "free")
    return u


@pytest.fixture
def enr(enrolled, course):
    from apps.enrollments.models import Enrollment

    return Enrollment.objects.get(user=enrolled, course=course)


@pytest.fixture
def sc(enrolled):
    return auth_client(enrolled)


@pytest.fixture
def tc(teacher):
    return auth_client(teacher)


@pytest.fixture
def other_student():
    return make_user("student")


def backdate_heartbeat(enrollment, lesson, seconds):
    from apps.enrollments.models import LessonProgress

    LessonProgress.objects.filter(enrollment=enrollment, lesson=lesson).update(last_heartbeat_at=timezone.now() - timedelta(seconds=seconds))


@pytest.fixture
def staff():
    """Staff clients keyed by role. MFA is required for super_admin only."""
    return {"admin": auth_client(make_user("admin")), "super": auth_client(make_user("super_admin"), mfa=True), "sub": auth_client(make_user("sub_admin")),
            "support": auth_client(make_user("support"))}
