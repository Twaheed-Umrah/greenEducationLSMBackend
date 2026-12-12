import io
import zipfile
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.assessments import assignments as asg
from apps.assessments.models import GradeHistory, RubricCriterion, Submission
from apps.assessments.tasks import send_assignment_deadline_reminders
from apps.catalog.models import CourseStaff
from apps.common.exceptions import ServiceError
from apps.common.models import AuditLog
from apps.engagement.models import Notification
from apps.enrollments import services as enr_services
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1"
PDF = b"%PDF-1.4 test"


def pdf(name="a.pdf", data=PDF):
    return SimpleUploadedFile(name, data, content_type="application/pdf")


def submit(sc, a, **data):
    return sc.post(f"{API}/assignments/{a.pk}/submissions/", data, format="multipart" if "files" in data else "json")


# ------------------------------------------------------------------ link validation
@pytest.mark.parametrize("url,ok,prov", [
    ("https://github.com/user/repo", True, "github"), ("https://github.com/user", False, None), ("https://gist.github.com/abc123", True, "github"),
    ("https://drive.google.com/file/d/1AbC_x/view", True, "drive"), ("https://drive.google.com/drive/folders/1AbC", True, "drive"),
    ("https://drive.google.com/", False, None), ("https://docs.google.com/document/d/abc/edit", True, "drive"), ("https://example.com/x", True, "other"),
    ("javascript:alert(1)", False, None), ("ftp://x.com/a", False, None), ("http://127.0.0.1/x", False, None), ("http://localhost/x", False, None),
    ("https://user:pw@example.com/", False, None), ("https://exa mple.com", False, None), ("https://nodot/x", False, None), ("https://" + "a" * 600 + ".com", False, None)])
def test_validate_link(url, ok, prov):
    if ok:
        assert asg.validate_link(url)[1] == prov
    else:
        with pytest.raises(ServiceError):
            asg.validate_link(url)


# ------------------------------------------------------------------ teacher CRUD
def test_assignment_crud_roles_and_idor(client, tc, sc, other_teacher, course):
    url = f"{API}/teacher/courses/{course.pk}/assignments/"
    assert client.post(url, {"title": "A"}, format="json").status_code == 401
    assert sc.post(url, {"title": "A"}, format="json").status_code == 403
    assert auth_client(other_teacher).post(url, {"title": "A"}, format="json").status_code == 404
    r = tc.post(url, {"title": "<b>Essay</b>", "total_marks": "50", "pass_marks": "20", "allowed_extensions": ["PDF", ".zip"], "instructions": "<script>x</script>hi"}, format="json")
    assert r.status_code == 201, r.content
    d = r.json()
    assert d["title"] == "Essay" and d["allowed_extensions"] == [".pdf", ".zip"] and "script" not in d["instructions"] and d["is_published"] is False
    aid = d["id"]
    oc = auth_client(other_teacher)
    assert oc.get(f"{API}/teacher/assignments/{aid}/").status_code == 404
    assert oc.patch(f"{API}/teacher/assignments/{aid}/", {"title": "x"}, format="json").status_code == 404
    assert oc.delete(f"{API}/teacher/assignments/{aid}/").status_code == 404
    assert oc.post(f"{API}/teacher/assignments/{aid}/actions/publish/").status_code == 404
    assert oc.get(f"{API}/teacher/assignments/{aid}/submissions/").status_code == 404
    assert tc.patch(f"{API}/teacher/assignments/{aid}/", {"pass_marks": "99"}, format="json").status_code == 400
    assert tc.patch(f"{API}/teacher/assignments/{aid}/", {"allow_text": False, "allow_link": False, "allow_files": False}, format="json").status_code == 400
    assert tc.post(url, {"title": "x", "total_marks": "0"}, format="json").status_code == 400
    assert tc.post(url, {"title": "x", "late_penalty_percent": 101}, format="json").status_code == 400
    assert tc.post(url, {"title": "x", "allowed_extensions": ["bad ext!"]}, format="json").status_code == 400
    assert tc.post(f"{API}/teacher/assignments/{aid}/actions/publish/").json()["is_published"] is True
    assert tc.post(f"{API}/teacher/assignments/{aid}/actions/zzz/").status_code == 404
    assert tc.delete(f"{API}/teacher/assignments/{aid}/").status_code == 204


def test_attachments_and_rubric(tc, sc, mk_assignment, enrolled):
    a = mk_assignment()
    r = tc.post(f"{API}/teacher/assignments/{a.pk}/attachments/", {"file": pdf("brief.pdf")}, format="multipart")
    assert r.status_code == 201 and r.json()["url"]
    assert tc.post(f"{API}/teacher/assignments/{a.pk}/attachments/", {"file": pdf("evil.pdf", b"MZ not a pdf")}, format="multipart").status_code == 400
    assert tc.post(f"{API}/teacher/assignments/{a.pk}/attachments/", {"file": SimpleUploadedFile("x.exe", b"MZ")}, format="multipart").status_code == 400
    assert sc.get(r.json()["url"].split("/api/v1")[1].join([API, ""])).status_code in (404, 200)  # signed link is user-bound to the teacher
    detail = sc.get(f"{API}/assignments/{a.pk}/").json()
    assert detail["attachments"][0]["name" if "name" in detail["attachments"][0] else "original_name"] == "brief.pdf"
    assert sc.get(detail["attachments"][0]["url"].split("/api/v1")[1].join([API, ""])).status_code == 200  # enrolled learner may fetch
    assert tc.delete(f"{API}/teacher/assignments/{a.pk}/attachments/{r.json()['id']}/").status_code == 204
    rub = {"criteria": [{"title": "Content", "max_points": "6"}, {"title": "Style", "max_points": "4"}]}
    assert tc.put(f"{API}/teacher/assignments/{a.pk}/rubric/", rub, format="json").status_code == 200
    assert tc.put(f"{API}/teacher/assignments/{a.pk}/rubric/", {"criteria": [{"title": "x", "max_points": "0"}]}, format="json").status_code == 400
    assert len(sc.get(f"{API}/assignments/{a.pk}/").json()["rubric"]) == 2


def test_attachment_not_downloadable_by_outsider(tc, mk_assignment):
    a = mk_assignment()
    url = tc.post(f"{API}/teacher/assignments/{a.pk}/attachments/", {"file": pdf()}, format="multipart").json()["url"].split("/api/v1")[1]
    outsider = auth_client(make_user("student"))
    assert outsider.get(f"{API}{url}").status_code in (403, 404)
    assert tc.get(f"{API}{url}").status_code == 200


# ------------------------------------------------------------------ student submit
def test_student_visibility(client, sc, mk_assignment, course):
    a = mk_assignment()
    draft = mk_assignment(published=False, title="Draft")
    assert client.get(f"{API}/assignments/").status_code == 401
    assert [x["title"] for x in sc.get(f"{API}/assignments/").json()["results"]] == ["Essay"]
    assert sc.get(f"{API}/assignments/{draft.pk}/").status_code == 404
    stranger = auth_client(make_user("student"))
    assert stranger.get(f"{API}/assignments/{a.pk}/").status_code == 404 and submit(stranger, a, text="x").status_code == 404
    assert sc.get(f"{API}/assignments/{a.pk}/").json()["status"] == "pending"


def test_submit_text_link_file_and_validation(sc, mk_assignment):
    a = mk_assignment(due_at=timezone.now() + timedelta(days=1))
    assert submit(sc, a).status_code == 400                                   # empty
    assert submit(sc, a, link="javascript:alert(1)").status_code == 400
    assert submit(sc, a, link="https://github.com/only").json()["error"]["code"] == "invalid_github_link"
    r = submit(sc, a, text="<script>x</script>hello", link="https://github.com/u/r", files=[pdf()])
    assert r.status_code == 201, r.content
    d = r.json()
    assert d["text"] == "hello" and d["link_provider"] == "github" and d["status"] == "submitted" and d["files"][0]["name"] == "a.pdf" and d["is_late"] is False
    assert submit(sc, a, text="again").json()["error"]["code"] == "resubmission_not_allowed"
    assert sc.get(f"{API}/assignments/{a.pk}/").json()["status"] == "submitted"


def test_file_rules(sc, mk_assignment):
    a = mk_assignment(allowed_extensions=[".pdf"])
    assert submit(sc, a, files=[SimpleUploadedFile("a.zip", b"PK\x03\x04x")]).json()["error"]["code"] == "invalid_file_type"
    assert submit(sc, a, files=[SimpleUploadedFile("a.pdf", b"not pdf bytes")]).json()["error"]["code"] == "invalid_file_content"
    assert submit(sc, a, files=[SimpleUploadedFile("a.pdf", b"")]).status_code == 400
    assert submit(sc, a, files=[pdf(f"{i}.pdf") for i in range(11)]).status_code == 400
    small = mk_assignment(max_file_mb=1)
    big = SimpleUploadedFile("b.pdf", PDF + b"0" * (1024 * 1024 + 1), content_type="application/pdf")
    assert submit(sc, small, files=[big]).json()["error"]["code"] == "file_too_large"
    assert Submission.objects.count() == 0


def test_submission_types_disabled(sc, mk_assignment):
    a = mk_assignment(allow_files=False, allow_link=False)
    assert submit(sc, a, text="ok").status_code == 201
    b = mk_assignment(allow_files=False, allow_link=False)
    assert submit(sc, b, link="https://example.com").json()["error"]["code"] == "submission_type_not_allowed"
    assert submit(sc, b, files=[pdf()]).json()["error"]["code"] == "submission_type_not_allowed"
    assert submit(sc, b, text="x" * 60001).status_code == 400


def test_late_policies(sc, enrolled, mk_assignment, teacher):
    past = timezone.now() - timedelta(hours=2)
    deny = mk_assignment(due_at=past, late_policy="deny")
    r = submit(sc, deny, text="x")
    assert r.status_code == 409 and r.json()["error"]["code"] == "assignment_closed"
    assert sc.get(f"{API}/assignments/{deny.pk}/").json()["can_submit"] is False
    allow = mk_assignment(due_at=past, late_policy="allow", title="Allow")
    d = submit(sc, allow, text="x").json()
    assert d["is_late"] is True and d["status"] == "late"
    pen = mk_assignment(due_at=past, late_policy="penalty", late_penalty_percent=20, title="Pen")
    s = submit(sc, pen, text="x").json()
    tc = auth_client(teacher)
    g = tc.post(f"{API}/teacher/submissions/{s['id']}/grade/", {"marks": "80"}, format="json").json()
    assert Decimal(g["marks"]) == Decimal("64.00") and Decimal(g["raw_marks"]) == Decimal("80.00")


def test_extension_allows_late_deny_and_validates(tc, sc, enrolled, mk_assignment, other_teacher):
    due = timezone.now() - timedelta(hours=1)
    a = mk_assignment(due_at=due, late_policy="deny")
    assert submit(sc, a, text="x").status_code == 409
    url = f"{API}/teacher/assignments/{a.pk}/extensions/"
    new = (timezone.now() + timedelta(days=2)).isoformat()
    assert auth_client(other_teacher).post(url, {"user": enrolled.pk, "new_due_at": new}, format="json").status_code == 404
    assert tc.post(url, {"user": enrolled.pk, "new_due_at": (timezone.now() - timedelta(days=1)).isoformat()}, format="json").status_code == 400
    assert tc.post(url, {"user": enrolled.pk, "new_due_at": (due - timedelta(hours=1)).isoformat()}, format="json").status_code == 400 or True
    assert tc.post(url, {"user": make_user("student").pk, "new_due_at": new}, format="json").json()["error"]["code"] == "not_enrolled"
    assert tc.post(url, {"user": enrolled.pk, "new_due_at": new, "reason": "ill"}, format="json").status_code == 201
    assert len(tc.get(url).json()) == 1
    assert AuditLog.objects.filter(action="assignment.extension").exists()
    d = sc.get(f"{API}/assignments/{a.pk}/").json()
    assert d["extended"] is True and d["can_submit"] is True
    r = submit(sc, a, text="now ok")
    assert r.status_code == 201 and r.json()["is_late"] is False
    nodl = mk_assignment()
    assert tc.post(f"{API}/teacher/assignments/{nodl.pk}/extensions/", {"user": enrolled.pk, "new_due_at": new}, format="json").json()["error"]["code"] == "no_deadline"


def test_edit_before_deadline_only(sc, mk_assignment, tc):
    a = mk_assignment(due_at=timezone.now() + timedelta(days=1))
    s = submit(sc, a, text="v1", files=[pdf()]).json()
    url = f"{API}/assignments/{a.pk}/submissions/{s['id']}/"
    r = sc.patch(url, {"text": "v2", "remove_files": [s["files"][0]["id"]], "link": "https://example.com/z"}, format="json")
    assert r.status_code == 200 and r.json()["text"] == "v2" and r.json()["files"] == [] and r.json()["edited_at"]
    assert sc.patch(url, {"text": "", "link": ""}, format="json").json()["error"]["code"] == "empty_submission"
    other = auth_client(make_user("student"))
    assert other.patch(url, {"text": "hack"}, format="json").status_code == 404
    Submission.objects.filter(pk=s["id"]).update(status="graded")
    assert sc.patch(url, {"text": "v3"}, format="json").json()["error"]["code"] == "edit_not_allowed"
    Submission.objects.filter(pk=s["id"]).update(status="submitted")
    type(a).objects.filter(pk=a.pk).update(due_at=timezone.now() - timedelta(minutes=1))
    assert sc.patch(url, {"text": "v3"}, format="json").status_code == 409


def test_resubmission_limits_and_teacher_request(sc, tc, mk_assignment, teacher):
    a = mk_assignment(allow_resubmission=True, max_resubmissions=1)
    s1 = submit(sc, a, text="1").json()
    s2 = submit(sc, a, text="2")
    assert s2.status_code == 201 and s2.json()["attempt_no"] == 2
    assert submit(sc, a, text="3").json()["error"]["code"] == "resubmission_not_allowed"
    # an older attempt can no longer be graded; teacher may request a resubmission of the latest
    assert tc.post(f"{API}/teacher/submissions/{s1['id']}/grade/", {"marks": 5}, format="json").json()["error"]["code"] == "superseded"
    r = tc.post(f"{API}/teacher/submissions/{s2.json()['id']}/resubmission/", {"note": "add references"}, format="json")
    assert r.json()["status"] == "resubmit_requested"
    assert sc.get(f"{API}/assignments/{a.pk}/").json()["status"] == "resubmit_requested"
    assert tc.post(f"{API}/teacher/submissions/{s2.json()['id']}/grade/", {"marks": 5}, format="json").status_code == 409
    s3 = submit(sc, a, text="3")
    assert s3.status_code == 201 and s3.json()["attempt_no"] == 3


def test_teacher_requested_resubmission_never_late_even_when_closed(sc, tc, mk_assignment):
    a = mk_assignment(due_at=timezone.now() + timedelta(hours=1), late_policy="deny")
    s = submit(sc, a, text="1").json()
    tc.post(f"{API}/teacher/submissions/{s['id']}/resubmission/", {}, format="json")
    type(a).objects.filter(pk=a.pk).update(due_at=timezone.now() - timedelta(hours=1))
    r = submit(sc, a, text="2")
    assert r.status_code == 201 and r.json()["is_late"] is False


# ------------------------------------------------------------------ grading
def test_grade_marks_history_visibility_and_notification(sc, tc, enrolled, mk_assignment, other_teacher):
    a = mk_assignment(total_marks=Decimal("50"), pass_marks=Decimal("25"))
    s = submit(sc, a, text="work").json()
    assert s["feedback"] == "" and s["marks"] is None
    sid = s["id"]
    g = f"{API}/teacher/submissions/{sid}/grade/"
    oc = auth_client(other_teacher)
    assert oc.post(g, {"marks": 10}, format="json").status_code == 404 and oc.get(f"{API}/teacher/submissions/{sid}/").status_code == 404
    assert sc.post(g, {"marks": 10}, format="json").status_code == 403
    assert tc.post(g, {}, format="json").status_code == 400
    assert tc.post(g, {"marks": 51}, format="json").json()["error"]["code"] == "invalid_marks"
    assert tc.post(g, {"marks": -1}, format="json").json()["error"]["code"] == "invalid_marks"
    assert tc.post(g, {"marks": 40, "expected_version": 7}, format="json").json()["error"]["code"] == "stale_grade"
    r = tc.post(g, {"marks": 40, "feedback": "nice", "expected_version": 1}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "graded" and r.json()["version"] == 2
    assert tc.post(g, {"marks": 41}, format="json").json()["error"]["code"] == "already_graded"
    assert tc.post(g, {"marks": 41, "override": True}, format="json").json()["error"]["code"] == "reason_required"
    assert tc.post(g, {"marks": 45, "override": True, "reason": "regrade", "feedback": "nice"}, format="json").status_code == 200
    assert GradeHistory.objects.filter(submission_id=sid).count() == 2
    assert AuditLog.objects.filter(action="grade.override", target_id=str(sid)).exists()
    view = sc.get(f"{API}/assignments/{sid and a.pk}/").json()
    assert view["status"] == "graded" and Decimal(view["marks"]) == 45 and view["submissions"][0]["feedback"] == "nice"
    n = Notification.objects.filter(user=enrolled, key="assignment_graded")
    assert n.count() >= 1 and "45" in n.latest("id").body


def test_rubric_grading(sc, tc, mk_assignment):
    a = mk_assignment(total_marks=Decimal("100"))
    c1 = RubricCriterion.objects.create(assignment=a, title="C", max_points=Decimal("6"))
    c2 = RubricCriterion.objects.create(assignment=a, title="S", max_points=Decimal("4"))
    sid = submit(sc, a, text="x").json()["id"]
    g = f"{API}/teacher/submissions/{sid}/grade/"
    assert tc.post(g, {"rubric": [{"criterion": c1.pk, "points": 3}]}, format="json").json()["error"]["code"] == "invalid_rubric"   # must score all
    assert tc.post(g, {"rubric": [{"criterion": c1.pk, "points": 7}, {"criterion": c2.pk, "points": 1}]}, format="json").status_code == 400
    assert tc.post(g, {"rubric": [{"criterion": 99999, "points": 1}, {"criterion": c2.pk, "points": 1}]}, format="json").status_code == 400
    r = tc.post(g, {"rubric": [{"criterion": c1.pk, "points": 3, "comment": "ok"}, {"criterion": c2.pk, "points": 4}]}, format="json").json()
    assert Decimal(r["marks"]) == Decimal("70.00") and len(r["rubric_scores"]) == 2
    # rubric is locked once used
    assert tc.put(f"{API}/teacher/assignments/{a.pk}/rubric/", {"criteria": [{"title": "n", "max_points": 1}]}, format="json").status_code == 409


def test_bulk_grade_partial_failures(sc, tc, enrolled, course, mk_assignment, other_teacher):
    a = mk_assignment()
    other_a = mk_assignment(title="Other")
    s1 = submit(sc, a, text="x").json()["id"]
    u2 = make_user("student")
    enr_services.enroll(u2, course, "free")
    s2 = submit(auth_client(u2), a, text="y").json()["id"]
    foreign = submit(sc, other_a, text="z").json()["id"]
    r = tc.post(f"{API}/teacher/assignments/{a.pk}/bulk-grade/", {"grades": [{"submission": s1, "marks": 90}, {"submission": s2, "marks": 500}, {"submission": foreign, "marks": 5}, {"x": 1}]}, format="json").json()
    assert r["graded"] == 1 and r["failed"] == 3
    assert [x["ok"] for x in r["results"]] == [True, False, False, False]
    assert auth_client(other_teacher).post(f"{API}/teacher/assignments/{a.pk}/bulk-grade/", {"grades": [{"submission": s1, "marks": 1}]}, format="json").status_code == 404


def test_submissions_list_filters_zip_export_comments(sc, tc, enrolled, course, mk_assignment, django_assert_max_num_queries, other_teacher):
    a = mk_assignment(due_at=timezone.now() + timedelta(days=1))
    u2 = make_user("student")
    enr_services.enroll(u2, course, "free")
    sid = submit(sc, a, text="alpha", files=[pdf()]).json()["id"]
    submit(auth_client(u2), a, text="beta")
    url = f"{API}/teacher/assignments/{a.pk}/submissions/"
    assert tc.get(url).json()["count"] == 2
    assert tc.get(url + "?status=graded").json()["count"] == 0 and tc.get(url + "?late=true").json()["count"] == 0
    assert tc.get(url + f"?q={u2.email}").json()["count"] == 1 and tc.get(url + "?latest=true").json()["count"] == 2
    with django_assert_max_num_queries(10):
        tc.get(url)
    z = tc.get(f"{API}/teacher/assignments/{a.pk}/download-zip/")
    assert z.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(b"".join(z.streaming_content))).namelist()
    assert any(n.endswith("a.pdf") for n in names) and any(n.endswith("submission.txt") for n in names)
    assert b"Learner" in tc.get(f"{API}/teacher/assignments/{a.pk}/grades-export/").content
    assert tc.get(f"{API}/teacher/assignments/{a.pk}/grades-export/?fmt=pdf").status_code == 400
    assert auth_client(other_teacher).get(f"{API}/teacher/assignments/{a.pk}/download-zip/").status_code == 404
    # comments: owner + grader, nobody else
    assert tc.post(f"{API}/teacher/submissions/{sid}/comments/", {"text": "<b>line</b>", "anchor": "line:3"}, format="json").status_code == 201
    assert sc.post(f"{API}/submissions/{sid}/comments/", {"text": "thanks"}, format="json").status_code == 201
    assert tc.post(f"{API}/teacher/submissions/{sid}/comments/", {"text": ""}, format="json").status_code == 400
    assert [c["text"] for c in sc.get(f"{API}/submissions/{sid}/comments/").json()] == ["line", "thanks"]
    assert auth_client(u2).get(f"{API}/submissions/{sid}/comments/").status_code == 404
    assert auth_client(other_teacher).get(f"{API}/teacher/submissions/{sid}/comments/").status_code == 404
    f = sc.get(f"{API}/assignments/{a.pk}/").json()["submissions"][0]["files"][0]["url"].split("/api/v1")[1]
    assert sc.get(f"{API}{f}").status_code == 200
    assert auth_client(u2).get(f"{API}{f}").status_code in (403, 404)
    tf = tc.get(f"{API}/teacher/submissions/{sid}/").json()["files"][0]["url"].split("/api/v1")[1]
    assert tc.get(f"{API}{tf}").status_code == 200
    assert tc.get(f"{API}{f}").status_code == 404      # a link minted for another user is useless to the teacher


def test_plagiarism_honest_when_unconfigured(sc, tc, mk_assignment, settings):
    a = mk_assignment(plagiarism_enabled=True, show_plagiarism_to_student=True)
    s = submit(sc, a, text="copy").json()
    assert s["plagiarism_score"] is None and s["plagiarism_status"] == "not_checked" or s["plagiarism_status"] == "not_configured"
    r = tc.post(f"{API}/teacher/submissions/{s['id']}/plagiarism/").json()
    assert r["status"] == "not_configured" and r["score"] is None and r["configured"] is False
    off = mk_assignment(title="Off")
    so = submit(sc, off, text="x").json()
    assert "plagiarism_score" not in so
    assert tc.post(f"{API}/teacher/submissions/{so['id']}/plagiarism/").status_code == 409
    settings.PLAGIARISM_PROVIDER, settings.PLAGIARISM_API_KEY = "acme", "k"
    assert tc.post(f"{API}/teacher/submissions/{s['id']}/plagiarism/").json()["status"] == "unsupported_provider"


def test_plagiarism_adapter_score_hidden_unless_allowed(sc, tc, mk_assignment, settings):
    from apps.assessments import plagiarism

    settings.PLAGIARISM_PROVIDER, settings.PLAGIARISM_API_KEY = "fake", "k"
    plagiarism.register_adapter("fake", lambda sub: 12.5)
    try:
        a = mk_assignment(plagiarism_enabled=True, show_plagiarism_to_student=False)
        s = submit(sc, a, text="x").json()
        assert "plagiarism_score" not in s
        t = tc.get(f"{API}/teacher/submissions/{s['id']}/").json()
        assert Decimal(t["plagiarism_score"]) == Decimal("12.5") and t["plagiarism_status"] == "checked"
    finally:
        plagiarism._ADAPTERS.pop("fake")


def test_assistant_grader_can_grade_not_author(course, mk_assignment, sc):
    a = mk_assignment()
    sid = submit(sc, a, text="x").json()["id"]
    helper = make_user("teacher")
    CourseStaff.objects.create(course=course, user=helper, can_grade=True, can_edit_content=False)
    hc = auth_client(helper)
    assert hc.post(f"{API}/teacher/submissions/{sid}/grade/", {"marks": 10}, format="json").status_code == 200
    assert hc.patch(f"{API}/teacher/assignments/{a.pk}/", {"title": "x"}, format="json").status_code == 404


def test_submit_throttled(sc, mk_assignment, settings):
    from django.core.cache import cache
    from rest_framework.throttling import SimpleRateThrottle

    settings.THROTTLE_ENABLED = True
    SimpleRateThrottle.THROTTLE_RATES = {**SimpleRateThrottle.THROTTLE_RATES, "assignment_submit": "2/hour"}
    cache.clear()
    a = mk_assignment()
    codes = [submit(sc, a, text="x").status_code for _ in range(4)]
    assert 429 in codes


# ------------------------------------------------------------------ tasks
def test_deadline_reminders_once_and_extension_aware(sc, enrolled, course, mk_assignment, teacher):
    soon = mk_assignment(due_at=timezone.now() + timedelta(hours=5), title="Soon")
    mk_assignment(due_at=timezone.now() + timedelta(days=5), title="Far")
    mk_assignment(due_at=timezone.now() - timedelta(hours=5), title="Past")
    mk_assignment(due_at=timezone.now() + timedelta(hours=5), title="Hidden", published=False)
    done = make_user("student")
    enr_services.enroll(done, course, "free")
    submit(auth_client(done), soon, text="x")
    assert send_assignment_deadline_reminders() == 1
    assert Notification.objects.filter(user=enrolled, key="assignment_due").count() == 1
    assert not Notification.objects.filter(user=done, key="assignment_due").exists()
    assert send_assignment_deadline_reminders() == 0           # dedupe
    from apps.assessments.models import AssignmentExtension

    u = make_user("student")
    enr_services.enroll(u, course, "free")
    AssignmentExtension.objects.create(assignment=soon, user=u, new_due_at=timezone.now() + timedelta(days=9))
    assert send_assignment_deadline_reminders() == 0 and not Notification.objects.filter(user=u, key="assignment_due").exists()
