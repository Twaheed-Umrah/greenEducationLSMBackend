import csv
import io
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.assessments.models import Assignment, Attempt, Quiz, Submission
from apps.catalog.models import CourseStaff
from apps.common.models import AuditLog
from apps.engagement.models import Notification
from apps.enrollments import services
from apps.enrollments.models import Enrollment, LessonProgress
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1/teacher/courses"


@pytest.fixture
def roster(course, enr):
    """Four extra learners with distinct progress / activity / quiz scores."""
    now = timezone.now()
    quiz = Quiz.objects.create(course=course, title="Q1", is_published=True)
    out = {}
    for name, prog, days, score in [("Ann", 90, 1, 95), ("Bob", 50, 10, 40), ("Cy", 0, None, None), ("Di", 20, 30, 70)]:
        u = make_user("student", name=name, email=f"{name.lower()}@example.com")
        e, _ = services.enroll(u, course, "free")
        Enrollment.objects.filter(pk=e.pk).update(progress_percent=prog, last_accessed_at=None if days is None else now - timedelta(days=days))
        if score is not None:
            Attempt.objects.create(quiz=quiz, user=u, number=1, status="graded", percent=Decimal(score))
        out[name] = e
    Enrollment.objects.filter(pk=enr.pk).update(created_at=now - timedelta(days=100))   # the default fixture learner joined long ago
    return out


def url(course, tail=""):
    return f"{API}/{course.pk}/students/{tail}"


def names(resp):
    return [r["user"]["name"] for r in resp.json()["results"]]


# ------------------------------------------------------------------ access matrix
def test_list_access_matrix(client, course, enr, tc, sc, other_teacher, staff):
    assert client.get(url(course)).status_code == 401
    assert tc.get(url(course)).status_code == 200
    assert sc.get(url(course)).status_code == 403
    assert auth_client(other_teacher).get(url(course)).status_code == 404      # someone else's course: no existence leak
    assert all(c.get(url(course)).status_code == 403 for c in staff.values())    # staff use the admin API


def test_unapproved_teacher_rejected(course, other_teacher):
    other_teacher.teacher_profile.approval_status = "pending"
    other_teacher.teacher_profile.save()
    CourseStaff.objects.create(course=course, user=other_teacher, role="co_instructor")
    assert auth_client(other_teacher).get(url(course)).status_code == 403


def test_course_staff_rules(course, enr, other_teacher):
    c = auth_client(other_teacher)
    CourseStaff.objects.create(course=course, user=other_teacher, role="assistant")
    assert c.get(url(course)).status_code == 200                                  # assistants may view
    student = make_user("student")
    assert c.post(url(course), {"email": student.email, "reason": "scholar"}, format="json").status_code == 403
    assert c.post(url(course, f"{enr.pk}/remove/"), {"reason": "x"}, format="json").status_code == 403
    CourseStaff.objects.filter(course=course, user=other_teacher).update(role="co_instructor", can_edit_content=True)
    assert c.post(url(course), {"email": student.email, "reason": "scholar"}, format="json").status_code == 201


# ------------------------------------------------------------------ list / filters
def test_list_row_content(tc, course, roster):
    q2 = Quiz.objects.create(course=course, title="Q2", is_published=True)
    asg = Assignment.objects.create(course=course, title="A", is_published=True)
    Assignment.objects.create(course=course, title="Draft", is_published=False)
    Submission.objects.create(assignment=asg, user=roster["Ann"].user, text="x", marks=Decimal("8"), status="graded")
    r = tc.get(url(course, "?q=ann")).json()
    row = r["results"][0]
    assert r["count"] == 1 and row["user"]["email"] == "ann@example.com" and row["progress_percent"] == "90.00" and row["quiz_score"] == "95.00"
    assert row["quizzes"] == {"attempted": 1, "total": 2} and row["assignments"] == {"submitted": 1, "graded": 1, "total": 1}
    assert row["last_active"] is not None and q2.pk


def test_list_filters(tc, course, roster, enr):
    base = tc.get(url(course)).json()["count"]
    assert base == 5
    assert names(tc.get(url(course, "?progress_min=50"))) == ["Ann", "Bob"]
    assert names(tc.get(url(course, "?progress_max=20"))) == ["Cy", "Di", enr.user.name] or set(names(tc.get(url(course, "?progress_max=20")))) == {"Cy", "Di", enr.user.name}
    assert set(names(tc.get(url(course, "?inactive_days=7")))) == {"Bob", "Di", enr.user.name}      # never-active learners count only once they were enrolled N+ days ago (Cy joined just now)
    assert set(names(tc.get(url(course, "?inactive_days=20")))) == {"Di", enr.user.name}
    assert names(tc.get(url(course, "?score_min=60"))) == ["Ann", "Di"]
    assert names(tc.get(url(course, "?score_max=50"))) == ["Bob"]
    assert names(tc.get(url(course, "?q=bob@example"))) == ["Bob"]
    assert tc.get(url(course, "?progress_min=abc")).status_code == 400
    assert names(tc.get(url(course, "?ordering=-progress")))[:2] == ["Ann", "Bob"]
    assert names(tc.get(url(course, "?ordering=score")))[:3] == ["Bob", "Di", "Ann"]
    assert tc.get(url(course, "?page_size=2")).json()["next"]


def test_list_status_filter_and_revoked_hidden(tc, course, roster):
    services.revoke(None, roster["Bob"])
    assert "Bob" not in names(tc.get(url(course)))
    Enrollment.objects.filter(pk=roster["Ann"].pk).update(status="completed")
    assert names(tc.get(url(course, "?status=completed"))) == ["Ann"]


def test_list_does_not_mix_courses(tc, teacher, make_course, course, roster):
    other = make_course(teacher, title="Second")
    services.enroll(make_user("student", name="Zed"), other, "free")
    assert "Zed" not in names(tc.get(url(course))) and names(tc.get(url(other))) == ["Zed"]


def test_list_query_count_constant(tc, course, roster):
    def count():
        with CaptureQueriesContext(connection) as q:
            assert tc.get(url(course)).status_code == 200
        return len(q)

    count()
    base = count()
    for i in range(8):
        services.enroll(make_user("student"), course, "free")
    assert count() == base


# ------------------------------------------------------------------ detail
def test_detail_timeline(tc, course, roster, lessons):
    e = roster["Ann"]
    LessonProgress.objects.create(enrollment=e, lesson=lessons[0], completed=True, completed_at=timezone.now())
    asg = Assignment.objects.create(course=course, title="Essay", is_published=True)
    Submission.objects.create(assignment=asg, user=e.user, text="x")
    r = tc.get(url(course, f"{e.pk}/"))
    j = r.json()
    assert r.status_code == 200 and j["user"]["name"] == "Ann" and len(j["lessons"]) == 3 and j["lessons"][0]["completed"] is True
    kinds = {t["type"] for t in j["timeline"]}
    assert {"enrollment.enrolled", "lesson.completed", "quiz.attempt", "assignment.submission"} <= kinds
    assert [t["at"] for t in j["timeline"]] == sorted((t["at"] for t in j["timeline"]), reverse=True)
    assert j["quiz_score"] == "95.00" and j["history"][0]["action"] == "enrolled"


def test_detail_idor(tc, sc, client, course, roster, teacher, make_course, other_teacher):
    e = roster["Ann"]
    assert client.get(url(course, f"{e.pk}/")).status_code == 401
    assert sc.get(url(course, f"{e.pk}/")).status_code == 403
    assert auth_client(other_teacher).get(url(course, f"{e.pk}/")).status_code == 404
    other = make_course(teacher, title="Second")
    assert tc.get(url(other, f"{e.pk}/")).status_code == 404               # enrollment belongs to a different course
    assert tc.get(url(course, "999999/")).status_code == 404


# ------------------------------------------------------------------ nudge / remind
def test_nudge_once_per_day(tc, sc, course, roster, other_teacher):
    e = roster["Bob"]
    assert sc.post(url(course, f"{e.pk}/nudge/")).status_code == 403
    assert auth_client(other_teacher).post(url(course, f"{e.pk}/nudge/")).status_code == 404
    r = tc.post(url(course, f"{e.pk}/nudge/"), {}, format="json")
    assert r.status_code == 200 and Notification.objects.filter(user=e.user, key="inactivity").count() == 1
    assert tc.post(url(course, f"{e.pk}/nudge/"), {}, format="json").json()["error"]["code"] == "already_reminded"
    assert Notification.objects.filter(user=e.user).count() == 1


def test_nudge_custom_message_is_plain_text(tc, course, roster):
    e = roster["Di"]
    assert tc.post(url(course, f"{e.pk}/nudge/"), {"message": "Keep going <script>alert(1)</script>!"}, format="json").status_code == 200
    n = Notification.objects.get(user=e.user, key="announcement")
    assert "<script>" not in n.body and "Keep going" in n.body


def test_nudge_rejects_inactive_enrollment(tc, course, roster):
    Enrollment.objects.filter(pk=roster["Bob"].pk).update(status="expired")
    assert tc.post(url(course, f"{roster['Bob'].pk}/nudge/"), {}, format="json").status_code == 409


def test_group_and_course_wide_reminders(tc, course, roster, enr):
    r = tc.post(url(course, "remind/"), {"message": "Deadline soon", "enrollment_ids": [roster["Ann"].pk, roster["Bob"].pk]}, format="json").json()
    assert r["recipients"] == 2 and r["sent"] == 2
    again = tc.post(url(course, "remind/"), {"message": "Deadline soon", "enrollment_ids": [roster["Ann"].pk]}, format="json").json()
    assert again["sent"] == 0 and again["skipped_duplicates"] == 1                      # same message, same day: no spam
    inactive = tc.post(url(course, "remind/"), {"message": "Come back", "inactive_days": 20}, format="json").json()
    assert inactive["recipients"] == 2 and inactive["sent"] == 2                         # Di + default fixture learner
    everyone = tc.post(url(course, "remind/"), {"message": "Hello all", "all": True}, format="json").json()
    assert everyone["recipients"] == 5
    assert AuditLog.objects.filter(action="enrollment.group_reminder").count() == 4


def test_remind_validation_and_access(tc, sc, course, roster, other_teacher):
    assert tc.post(url(course, "remind/"), {"message": "x"}, format="json").status_code == 400          # no recipients chosen
    assert tc.post(url(course, "remind/"), {"all": True}, format="json").status_code == 400
    assert tc.post(url(course, "remind/"), {"message": "<b></b>", "all": True}, format="json").status_code == 400
    assert sc.post(url(course, "remind/"), {"message": "x", "all": True}, format="json").status_code == 403
    assert auth_client(other_teacher).post(url(course, "remind/"), {"message": "x", "all": True}, format="json").status_code == 404
    # another course's enrollment ids are silently out of scope
    foreign = Enrollment.objects.exclude(course=course).first()
    assert foreign is None


def test_remind_ids_from_other_course_are_ignored(tc, teacher, make_course, course, roster):
    other = make_course(teacher, title="Second")
    e2, _ = services.enroll(make_user("student"), other, "free")
    r = tc.post(url(course, "remind/"), {"message": "hi", "enrollment_ids": [e2.pk]}, format="json").json()
    assert r["recipients"] == 0 and not Notification.objects.filter(user=e2.user).exists()


# ------------------------------------------------------------------ export
def test_export_csv_xlsx_and_injection_safe(tc, sc, course, roster, other_teacher):
    services.enroll(make_user("student", name="=cmd|' /C calc'!A0", email="evil@example.com"), course, "free")
    r = tc.get(url(course, "export/?fmt=csv"))
    assert r.status_code == 200 and r["Content-Type"].startswith("text/csv") and "attachment" in r["Content-Disposition"] and "no-store" in r["Cache-Control"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:3] == ["Name", "Email", "Status"] and len(rows) == 7
    assert any(row[0].startswith("'=cmd") for row in rows)                    # formula neutralised
    x = tc.get(url(course, "export/?fmt=xlsx"))
    assert x.status_code == 200 and x["Content-Type"].endswith("spreadsheetml.sheet") and x.content[:2] == b"PK"
    assert tc.get(url(course, "export/?fmt=pdf")).status_code == 400
    assert sc.get(url(course, "export/")).status_code == 403 and auth_client(other_teacher).get(url(course, "export/")).status_code == 404
    filtered = list(csv.reader(io.StringIO(tc.get(url(course, "export/?progress_min=80")).content.decode("utf-8-sig"))))
    assert len(filtered) == 2 and filtered[1][0] == "Ann"
    assert AuditLog.objects.filter(action="students.export").count() >= 3


# ------------------------------------------------------------------ enrol / remove
def test_teacher_manual_enroll_and_remove(tc, course, enr):
    s = make_user("student")
    r = tc.post(url(course), {"email": s.email.upper(), "reason": "Scholarship <b>x</b>"}, format="json")
    assert r.status_code == 201
    e = Enrollment.objects.get(user=s, course=course)
    assert e.source == "gift" and e.granted_by_id == course.teacher_id and "<b>" not in e.reason
    assert AuditLog.objects.filter(action="enrollment.teacher_enroll").exists() and Notification.objects.filter(user=s, key="enrollment_confirmed").exists()
    assert tc.post(url(course), {"email": s.email, "reason": "again"}, format="json").json()["error"]["code"] == "already_enrolled"
    assert tc.post(url(course), {"email": "nobody@example.com", "reason": "x"}, format="json").status_code == 404
    other_teacher_user = make_user("teacher")
    assert tc.post(url(course), {"email": other_teacher_user.email, "reason": "x"}, format="json").status_code == 404       # students only
    assert tc.post(url(course), {"email": s.email}, format="json").status_code == 400                                       # reason required
    r = tc.post(url(course, f"{e.pk}/remove/"), {"reason": "Requested"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    assert AuditLog.objects.filter(action="enrollment.revoked").exists()
    assert tc.post(url(course, f"{e.pk}/remove/"), {"reason": "again"}, format="json").status_code == 404        # already gone
    assert tc.post(url(course, f"{enr.pk}/remove/"), {}, format="json").status_code == 400


def test_enroll_remove_denied_to_students_and_strangers(sc, course, enr, other_teacher, client):
    s = make_user("student")
    assert client.post(url(course), {"email": s.email, "reason": "x"}, format="json").status_code == 401
    assert sc.post(url(course), {"email": s.email, "reason": "x"}, format="json").status_code == 403
    assert auth_client(other_teacher).post(url(course), {"email": s.email, "reason": "x"}, format="json").status_code == 404
    assert sc.post(url(course, f"{enr.pk}/remove/"), {"reason": "x"}, format="json").status_code == 403
    assert auth_client(other_teacher).post(url(course, f"{enr.pk}/remove/"), {"reason": "x"}, format="json").status_code == 404
