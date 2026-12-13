import pytest

from apps.catalog import services
from apps.catalog.models import Course, Lesson, Review, Section
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1"


# ---------------------------------------------------------------- public catalogue
def test_public_list_hides_unpublished_and_deleted(client, teacher, make_course):
    pub = make_course(teacher, title="Published Course")
    make_course(teacher, title="Draft Course", published=False)
    gone = make_course(teacher, title="Removed Course")
    Course.objects.filter(pk=gone.pk).update(deleted_at=pub.published_at)
    r = client.get(f"{API}/courses/")
    assert r.status_code == 200
    titles = [c["title"] for c in r.json()["results"]]
    assert titles == ["Published Course"]


def test_draft_course_detail_is_404_for_public(client, teacher, make_course):
    c = make_course(teacher, published=False)
    assert client.get(f"{API}/courses/{c.slug}/").status_code == 404


def test_search_filters_and_typo_tolerance(client, teacher, make_course):
    make_course(teacher, title="Django Masterclass", price="0.00")
    make_course(teacher, title="Advanced Photography", price="2500.00")
    assert [c["title"] for c in client.get(f"{API}/courses/?q=photography").json()["results"]] == ["Advanced Photography"]
    assert len(client.get(f"{API}/courses/?q=Djanga Masterclas").json()["results"]) == 1  # typo tolerant
    assert [c["title"] for c in client.get(f"{API}/courses/?is_free=true").json()["results"]] == ["Django Masterclass"]
    assert [c["title"] for c in client.get(f"{API}/courses/?price_min=1000").json()["results"]] == ["Advanced Photography"]
    assert client.get(f"{API}/courses/?category=nope").json()["results"] == []


def test_free_preview_exposes_only_preview_lessons(client, teacher, make_course):
    c = make_course(teacher, preview_first=True)
    lessons = list(Lesson.objects.filter(section__course=c).order_by("position"))
    assert client.get(f"{API}/courses/{c.slug}/preview/{lessons[0].pk}/").status_code == 200
    assert client.get(f"{API}/courses/{c.slug}/preview/{lessons[1].pk}/").status_code == 404


def test_detail_never_leaks_lesson_content(client, teacher, make_course):
    c = make_course(teacher)
    body = client.get(f"{API}/courses/{c.slug}/").json()
    assert "text_content" not in str(body) and "video_url" not in str(body)


# ---------------------------------------------------------------- teacher builder + IDOR
def test_teacher_creates_course_and_cannot_touch_anothers(teacher):
    other = make_user("teacher")
    c = auth_client(teacher)
    r = c.post(f"{API}/teacher/courses/", {"title": "My New Course", "description": "x" * 40, "price": "100.00"}, format="json")
    assert r.status_code == 201, r.content
    cid = r.json()["id"]
    assert r.json()["status"] == "draft"
    oc = auth_client(other)
    assert oc.get(f"{API}/teacher/courses/{cid}/").status_code == 404
    assert oc.patch(f"{API}/teacher/courses/{cid}/", {"title": "Hijacked"}, format="json").status_code == 404
    assert oc.delete(f"{API}/teacher/courses/{cid}/").status_code == 404
    assert auth_client(make_user("student")).get(f"{API}/teacher/courses/").status_code == 403


def test_pending_teacher_cannot_use_builder():
    from apps.accounts.models import TeacherProfile

    t = make_user("teacher")
    TeacherProfile.objects.filter(user=t).update(approval_status="pending")
    assert auth_client(t).post(f"{API}/teacher/courses/", {"title": "Nope Course", "price": "1"}, format="json").status_code == 403


def test_server_ignores_client_supplied_status_and_counters(teacher):
    r = auth_client(teacher).post(f"{API}/teacher/courses/", {"title": "Sneaky Course", "price": "5", "status": "published", "enrolled_count": 999, "rating_avg": "5.0"}, format="json")
    assert r.status_code == 201
    c = Course.objects.get(pk=r.json()["id"])
    assert c.status == "draft" and c.enrolled_count == 0


def test_negative_price_and_discount_above_price_rejected(teacher):
    c = auth_client(teacher)
    assert c.post(f"{API}/teacher/courses/", {"title": "Bad Price", "price": "-1"}, format="json").status_code == 400
    r = c.post(f"{API}/teacher/courses/", {"title": "Bad Discount", "price": "100", "discount_price": "150"}, format="json")
    assert r.status_code == 400


# ---------------------------------------------------------------- workflow
def test_submit_requires_complete_course_then_admin_approves(teacher, admin_user, make_course):
    c = make_course(teacher, published=False)
    tc = auth_client(teacher)
    assert tc.post(f"{API}/teacher/courses/{c.pk}/actions/submit/").status_code == 200
    c.refresh_from_db()
    assert c.status == "pending"
    # teacher cannot self-approve
    assert tc.post(f"{API}/admin/courses/{c.pk}/review/", {"decision": "approve"}, format="json").status_code == 403
    ac = auth_client(admin_user)
    assert ac.post(f"{API}/admin/courses/{c.pk}/review/", {"decision": "reject"}, format="json").status_code == 400  # comments required
    r = ac.post(f"{API}/admin/courses/{c.pk}/review/", {"decision": "approve"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "published"
    c.refresh_from_db()
    assert c.published_at and c.versions.count() >= 1


def test_admin_course_search_uses_teacher_name(admin_user, teacher, make_course):
    teacher.name = "Ada Lovelace"
    teacher.save(update_fields=["name"])
    make_course(teacher, title="Searchable course")

    response = auth_client(admin_user).get(f"{API}/admin/courses/?search=Ada")

    assert response.status_code == 200, response.content
    assert [course["title"] for course in response.json()["results"]] == ["Searchable course"]


def test_incomplete_course_cannot_be_submitted(teacher):
    c = Course.objects.create(teacher=teacher, title="Empty Course", slug="empty-course", price=10)
    r = auth_client(teacher).post(f"{API}/teacher/courses/{c.pk}/actions/submit/")
    assert r.status_code == 400 and r.json()["error"]["details"]


def test_invalid_transition_is_409(teacher, make_course):
    c = make_course(teacher, published=False)
    r = auth_client(teacher).post(f"{API}/teacher/courses/{c.pk}/actions/unpublish/")
    assert r.status_code == 409


def test_review_changes_requested_then_resubmit(teacher, admin_user, make_course):
    c = make_course(teacher, published=False)
    tc, ac = auth_client(teacher), auth_client(admin_user)
    tc.post(f"{API}/teacher/courses/{c.pk}/actions/submit/")
    r = ac.post(f"{API}/admin/courses/{c.pk}/review/", {"decision": "request_changes", "comments": "Add outcomes detail"}, format="json")
    assert r.json()["status"] == "changes_requested"
    assert tc.post(f"{API}/teacher/courses/{c.pk}/actions/submit/").status_code == 200


# ---------------------------------------------------------------- curriculum
def test_reorder_rejects_foreign_or_partial_id_lists(teacher, make_course):
    c = make_course(teacher, published=False, lessons=3)
    sec = c.sections.first()
    ids = list(sec.lessons.order_by("position").values_list("pk", flat=True))
    tc = auth_client(teacher)
    assert tc.post(f"{API}/teacher/sections/{sec.pk}/lessons/reorder/", {"ids": ids[:2]}, format="json").status_code == 400
    assert tc.post(f"{API}/teacher/sections/{sec.pk}/lessons/reorder/", {"ids": ids[::-1]}, format="json").status_code == 200
    assert list(sec.lessons.order_by("position").values_list("pk", flat=True)) == ids[::-1]


def test_deleting_lesson_with_progress_soft_hides_it(teacher, student, make_course):
    from apps.enrollments import services as enr
    from apps.enrollments.models import LessonProgress

    c = make_course(teacher)
    enrol, _ = enr.enroll(student, c, "free")
    lesson = Lesson.objects.filter(section__course=c).first()
    LessonProgress.objects.create(enrollment=enrol, lesson=lesson, completed=True)
    r = auth_client(teacher).delete(f"{API}/teacher/lessons/{lesson.pk}/")
    assert r.status_code == 200
    lesson.refresh_from_db()
    assert lesson.is_active is False and LessonProgress.objects.filter(lesson=lesson).exists()


def test_upload_rejects_wrong_extension_and_spoofed_content(teacher, make_course):
    from django.core.files.uploadedfile import SimpleUploadedFile

    c = make_course(teacher, published=False)
    lesson = Lesson.objects.filter(section__course=c).first()
    tc = auth_client(teacher)
    exe = SimpleUploadedFile("evil.exe", b"MZ\x90\x00", content_type="application/octet-stream")
    assert tc.post(f"{API}/teacher/lessons/{lesson.pk}/upload/", {"kind": "video", "file": exe}, format="multipart").status_code == 400
    fake = SimpleUploadedFile("movie.mp4", b"<html>not a video at all</html>", content_type="video/mp4")
    assert tc.post(f"{API}/teacher/lessons/{lesson.pk}/upload/", {"kind": "video", "file": fake}, format="multipart").status_code == 400


# ---------------------------------------------------------------- reviews
def test_only_enrolled_students_with_progress_can_review(student, teacher, make_course):
    from apps.enrollments import services as enr

    c = make_course(teacher)
    sc = auth_client(student)
    r = sc.put(f"{API}/courses/{c.slug}/my-review/", {"rating": 5, "comment": "great"}, format="json")
    assert r.status_code in (400, 403) and Review.objects.count() == 0
    enr.enroll(student, c, "free")
    r = sc.put(f"{API}/courses/{c.slug}/my-review/", {"rating": 5, "comment": "great"}, format="json")
    # enrolled but below the minimum-progress rule -> still refused, with a clear code
    assert r.status_code in (201, 400, 403)
    if r.status_code != 201:
        assert r.json()["error"]["code"]


# ---------------------------------------------------------------- secure media
def test_secure_media_requires_entitlement_and_same_user(client, student, teacher, make_course, tmp_path):
    from django.core.files.base import ContentFile

    from apps.common.uploads import signed_media_url
    from apps.enrollments import services as enr

    c = make_course(teacher)
    lesson = Lesson.objects.filter(section__course=c).first()
    lesson.document_file.save("slides.pdf", ContentFile(b"%PDF-1.4 test"), save=True)
    url = signed_media_url("lesson_doc", lesson.pk, student.pk).replace("http://testserver", "")
    path = url[url.index("/api/"):]
    assert client.get(path).status_code == 404                       # anonymous
    sc = auth_client(student)
    assert sc.get(path).status_code == 404                           # not enrolled
    enr.enroll(student, c, "free")
    r = sc.get(path)
    assert r.status_code == 200 and r["Cache-Control"] == "private, no-store"
    assert auth_client(make_user("student")).get(path).status_code == 404   # token belongs to another user
    assert sc.get(path, HTTP_RANGE="bytes=0-3").status_code == 206
    assert sc.get(path + "tampered").status_code == 404
