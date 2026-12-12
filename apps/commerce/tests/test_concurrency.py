"""Real commits and real parallel DB connections (transaction=True): proves the locking/idempotency design, not just sequential behaviour."""
import threading

import pytest
from django.db import connection

from apps.commerce import services
from apps.commerce.models import LedgerEntry, Order, Payment
from apps.commerce.testing import FakeGateway
from apps.enrollments.models import Enrollment
from apps.payouts.models import TeacherEarning
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db(transaction=True)


def test_parallel_confirmations_enrol_and_pay_teacher_once(make_course):
    t, s = make_user("teacher"), make_user("student")
    course = make_course(t, price="1000.00")
    r = auth_client(s).post("/api/v1/checkout/orders/", {"items": [{"course_id": course.pk}]}, format="json")
    rz = r.json()["razorpay_order_id"]
    pid = FakeGateway.pay(rz)
    gp = FakeGateway().fetch_payment(pid)
    pay = Payment.objects.get(razorpay_order_id=rz)
    errors, barrier = [], threading.Barrier(6)

    def worker():
        try:
            barrier.wait()
            services.mark_captured(pay.pk, gp, source="race")
        except Exception as e:  # noqa
            errors.append(repr(e))
        finally:
            connection.close()

    ts = [threading.Thread(target=worker) for _ in range(6)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert not errors, errors
    assert Order.objects.get().status == "paid" and Order.objects.get().fulfilled_at
    assert Enrollment.objects.count() == 1
    assert TeacherEarning.objects.count() == 1
    assert LedgerEntry.objects.filter(entry_type="payment").count() == 1
    from apps.commerce.models import Invoice

    assert Invoice.objects.count() == 1


def test_parallel_identical_checkouts_create_one_order(make_course):
    t, s = make_user("teacher"), make_user("student")
    course = make_course(t, price="500.00")
    barrier, results, errors = threading.Barrier(5), [], []

    def worker():
        try:
            barrier.wait()
            r = auth_client(s).post("/api/v1/checkout/orders/", {"items": [{"course_id": course.pk}]}, format="json")
            results.append((r.status_code, r.json().get("order_id")))
        except Exception as e:  # noqa
            errors.append(repr(e))
        finally:
            connection.close()

    ts = [threading.Thread(target=worker) for _ in range(5)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert not errors, errors
    assert all(code == 201 for code, _ in results), results
    assert Order.objects.count() == 1 and len({oid for _, oid in results}) == 1
