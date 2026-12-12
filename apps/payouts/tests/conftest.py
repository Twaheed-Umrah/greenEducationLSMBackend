import itertools
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.accounts.models import TeacherProfile
from apps.commerce.models import Order, OrderItem
from apps.payouts.models import TeacherEarning
from conftest import auth_client, make_user

_n = itertools.count(1)


@pytest.fixture
def teacher():
    t = make_user("teacher")
    tp = t.teacher_profile
    tp.bank_account_name, tp.bank_account_number, tp.bank_ifsc, tp.pan = "T Teacher", "123456789012", "HDFC0001234", "ABCDE1234F"
    tp.save()
    return t


@pytest.fixture
def course(teacher, make_course):
    return make_course(teacher, lessons=1)


@pytest.fixture
def sale(course, teacher):
    """sale(amount, status=..., days_ago_available=...) -> TeacherEarning (30% platform fee)."""

    def _sale(amount="1000.00", status="available", available_in_days=-1, teacher_=None):
        buyer = make_user("student")
        n = next(_n)
        o = Order.objects.create(user=buyer, number=f"ORD-T{n}", status="paid", subtotal=amount, total=amount)
        it = OrderItem.objects.create(order=o, course=course, title=course.title, teacher=teacher_ or teacher, list_price=amount, unit_price=amount, total=amount)
        a = Decimal(amount)
        fee = (a * Decimal("0.30")).quantize(Decimal("0.01"))
        return TeacherEarning.objects.create(teacher=teacher_ or teacher, order_item=it, course=course, sale_amount=a, platform_percent=30, platform_fee=fee, teacher_amount=a - fee,
                                             status=status, available_at=timezone.now() + timedelta(days=available_in_days))

    return _sale


@pytest.fixture
def tc(teacher):
    return auth_client(teacher)


@pytest.fixture
def admin_c():
    return auth_client(make_user("admin"))
