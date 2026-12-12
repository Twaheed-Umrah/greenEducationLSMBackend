from datetime import timedelta

import pytest
from django.utils import timezone

from apps.enrollments import services as enr_services
from conftest import auth_client, make_user


@pytest.fixture
def course(teacher, make_course):
    return make_course(teacher, lessons=2)


@pytest.fixture
def learner(course):
    u = make_user("student")
    enr_services.enroll(u, course, "free")
    return u


@pytest.fixture
def lc(learner):
    return auth_client(learner)


@pytest.fixture
def tc(teacher):
    return auth_client(teacher)


@pytest.fixture
def outsider():
    return make_user("student")


@pytest.fixture
def oc(outsider):
    return auth_client(outsider)


@pytest.fixture
def other_teacher():
    return make_user("teacher")


@pytest.fixture
def staff_client():
    return auth_client(make_user("admin"))


@pytest.fixture
def support_client():
    return auth_client(make_user("support"))


@pytest.fixture
def future():
    return (timezone.now() + timedelta(days=1)).isoformat()
