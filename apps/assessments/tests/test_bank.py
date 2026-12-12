import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.assessments import bank
from apps.assessments.models import Question
from apps.common.models import AuditLog
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
API = "/api/v1"


def payload(**kw):
    d = {"type": "single", "text": "<p>2+2?</p><script>x</script>", "options": [{"text": "3"}, {"text": "4", "is_correct": True}], "marks": "2"}
    d.update(kw)
    return d


def test_visitor_and_student_blocked(client, sc):
    assert client.get(f"{API}/teacher/questions/").status_code == 401
    assert sc.get(f"{API}/teacher/questions/").status_code == 403
    assert sc.post(f"{API}/teacher/questions/", payload(), format="json").status_code == 403


def test_create_single_sanitises_and_audits(tc, course):
    r = tc.post(f"{API}/teacher/questions/", payload(course=course.pk, tags=["x"], topic="Math"), format="json")
    assert r.status_code == 201, r.content
    q = Question.objects.get(pk=r.json()["id"])
    assert "script" not in q.text and q.options.count() == 2
    assert AuditLog.objects.filter(action="question.create", target_id=str(q.pk)).exists()


@pytest.mark.parametrize("bad", [
    {"options": [{"text": "a"}, {"text": "b"}]},                                   # no correct
    {"options": [{"text": "a", "is_correct": True}, {"text": "b", "is_correct": True}]},  # two correct on single
    {"options": [{"text": "a", "is_correct": True}]},                              # one option
    {"marks": "0"}, {"marks": "-1"}, {"negative_marks": "5"}, {"type": "nope"}, {"text": ""}, {"difficulty": "extreme"},
])
def test_single_validation(tc, bad):
    assert tc.post(f"{API}/teacher/questions/", payload(**bad), format="json").status_code == 400


def test_all_types_validate(tc):
    ok = [
        {"type": "multiple", "text": "m", "options": [{"text": "a", "is_correct": True}, {"text": "b", "is_correct": True}]},
        {"type": "true_false", "text": "t", "config": {"answer": False}},
        {"type": "fill_blank", "text": "f", "config": {"answers": [["x"]]}},
        {"type": "short", "text": "s", "config": {"accepted": ["a"]}},
        {"type": "short", "text": "s2"},
        {"type": "long", "text": "l"},
        {"type": "coding", "text": "c", "config": {"language": "python"}},
        {"type": "ordering", "text": "o", "options": [{"text": "1"}, {"text": "2"}]},
        {"type": "matching", "text": "mt", "options": [{"text": "a", "match_text": "1"}, {"text": "b", "match_text": "2"}]},
    ]
    for p in ok:
        assert tc.post(f"{API}/teacher/questions/", p, format="json").status_code == 201, p
    tf = Question.objects.get(type="true_false")
    assert [o.is_correct for o in tf.options.all()] == [False, True]
    bad = [{"type": "multiple", "text": "m", "options": [{"text": "a"}, {"text": "b"}]},
           {"type": "fill_blank", "text": "f"}, {"type": "matching", "text": "x", "options": [{"text": "a", "match_text": "1"}, {"text": "b", "match_text": "1"}]},
           {"type": "ordering", "text": "o", "options": [{"text": "1"}]}]
    for p in bad:
        assert tc.post(f"{API}/teacher/questions/", p, format="json").status_code == 400, p


def test_idor_other_teacher_cannot_touch(tc, other_teacher, course):
    qid = tc.post(f"{API}/teacher/questions/", payload(course=course.pk), format="json").json()["id"]
    oc = auth_client(other_teacher)
    assert oc.get(f"{API}/teacher/questions/{qid}/").status_code == 404
    assert oc.patch(f"{API}/teacher/questions/{qid}/", {"text": "x"}, format="json").status_code == 404
    assert oc.delete(f"{API}/teacher/questions/{qid}/").status_code == 404
    assert oc.post(f"{API}/teacher/questions/{qid}/duplicate/").status_code == 404
    assert oc.get(f"{API}/teacher/questions/").json()["results"] == []
    assert oc.post(f"{API}/teacher/questions/", payload(course=course.pk), format="json").status_code == 404  # not their course


def test_patch_partial_and_type_change_and_delete(tc):
    qid = tc.post(f"{API}/teacher/questions/", payload(), format="json").json()["id"]
    r = tc.patch(f"{API}/teacher/questions/{qid}/", {"marks": "5"}, format="json")
    assert r.status_code == 200 and r.json()["marks"] == "5.00" and len(r.json()["options"]) == 2
    assert tc.patch(f"{API}/teacher/questions/{qid}/", {"type": "multiple"}, format="json").status_code == 400  # options missing
    assert tc.patch(f"{API}/teacher/questions/{qid}/", {"type": "long"}, format="json").status_code == 200
    assert tc.delete(f"{API}/teacher/questions/{qid}/").status_code == 204
    assert Question.objects.get(pk=qid).is_active is False


def test_duplicate_and_filters(tc, course):
    qid = tc.post(f"{API}/teacher/questions/", payload(course=course.pk, topic="Algebra", difficulty="hard", tags=["t1"]), format="json").json()["id"]
    assert tc.post(f"{API}/teacher/questions/{qid}/duplicate/").status_code == 201
    assert tc.get(f"{API}/teacher/questions/?topic=algebra&difficulty=hard&tag=t1").json()["count"] == 2
    assert tc.get(f"{API}/teacher/questions/?difficulty=easy").json()["count"] == 0
    assert tc.get(f"{API}/teacher/questions/?scope=global").json()["count"] == 0
    assert tc.get(f"{API}/teacher/questions/?q=2%2B2").json()["count"] == 2


def test_list_query_count_constant(tc, mk_question, course, django_assert_max_num_queries):
    for _ in range(12):
        mk_question(course)
    with django_assert_max_num_queries(12):
        assert tc.get(f"{API}/teacher/questions/?page_size=50").json()["count"] == 12


def csv_file(text, name="q.csv"):
    return SimpleUploadedFile(name, text.encode(), content_type="text/csv")


HEADER = "type,text,option_1,option_2,option_3,correct,marks,difficulty,topic,tags\n"


def test_import_row_level_errors_nothing_saved(tc, course):
    body = HEADER + "single,Q1,a,b,,2,1,easy,t,x\nsingle,Q2,a,b,,9,1,easy,t,x\nmultiple,Q3,a,b,,,1,easy,t,x\nsingle,Q4,a,b,,1,NaN,easy,t,x\nsingle,,a,b,,1,1,easy,,\n"
    r = tc.post(f"{API}/teacher/questions/import/", {"file": csv_file(body), "course": course.pk}, format="multipart")
    assert r.status_code == 400
    errs = r.json()["error"]["details"]["errors"]
    assert [e["row"] for e in errs] == [3, 4, 5, 6] and r.json()["error"]["details"]["total_errors"] == 4
    assert Question.objects.count() == 0


def test_import_ok_and_skip_invalid(tc, course):
    body = HEADER + "single,Q1,a,b,,2,1,easy,t,x\nsingle,Q2,a,b,,9,1,easy,t,x\n"
    r = tc.post(f"{API}/teacher/questions/import/", {"file": csv_file(body), "course": course.pk, "skip_invalid": "true"}, format="multipart")
    assert r.status_code == 201 and r.json()["created"] == 1 and r.json()["skipped"] == 1


def test_import_rejects_bad_files(tc):
    assert tc.post(f"{API}/teacher/questions/import/", {"file": SimpleUploadedFile("q.txt", b"x")}, format="multipart").status_code == 400
    assert tc.post(f"{API}/teacher/questions/import/", {"file": csv_file("")}, format="multipart").status_code == 400
    assert tc.post(f"{API}/teacher/questions/import/", {"file": SimpleUploadedFile("q.csv", b"\xff\xfe\x00bad")}, format="multipart").status_code == 400
    assert tc.post(f"{API}/teacher/questions/import/", {"file": SimpleUploadedFile("q.xlsx", b"notzip")}, format="multipart").status_code == 400
    assert tc.post(f"{API}/teacher/questions/import/", {}, format="multipart").status_code == 400


def test_import_other_teachers_course_404(other_teacher, course):
    r = auth_client(other_teacher).post(f"{API}/teacher/questions/import/", {"file": csv_file(HEADER + "single,Q,a,b,,1,1,easy,,\n"), "course": course.pk}, format="multipart")
    assert r.status_code == 404


def test_xlsx_roundtrip_export_import(tc, course):
    from apps.common.exports import to_xlsx

    rows = [["single", "XQ", "a", "b", *[""] * 8, "1", "1", "0", "easy", "t", "g", "", ""]]
    data = to_xlsx(bank.TEMPLATE_HEADER, rows)
    r = tc.post(f"{API}/teacher/questions/import/", {"file": SimpleUploadedFile("q.xlsx", data), "course": course.pk}, format="multipart")
    assert r.status_code == 201, r.content
    exp = tc.get(f"{API}/teacher/questions/export/?fmt=xlsx")
    assert exp.status_code == 200 and exp["Content-Type"].startswith("application/vnd")
    csvr = tc.get(f"{API}/teacher/questions/export/")
    assert b"XQ" in csvr.content
    assert tc.get(f"{API}/teacher/questions/export/?fmt=pdf").status_code == 400
    assert tc.get(f"{API}/teacher/questions/template/").status_code == 200


def test_export_neutralises_formula_injection(tc, teacher):
    Question.objects.create(owner=teacher, type="long", text="=cmd|' /C calc'!A0")
    assert b"'=cmd" in tc.get(f"{API}/teacher/questions/export/").content


def test_question_media_upload_and_secure_serving(tc, enrolled, course, mk_quiz, mk_question, sc):
    q = mk_question(course)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    r = tc.post(f"{API}/teacher/questions/{q.pk}/media/", {"kind": "image", "file": SimpleUploadedFile("a.png", png, content_type="image/png")}, format="multipart")
    assert r.status_code == 200 and r.json()["image_url"]
    bad = tc.post(f"{API}/teacher/questions/{q.pk}/media/", {"kind": "image", "file": SimpleUploadedFile("a.png", b"not a png", content_type="image/png")}, format="multipart")
    assert bad.status_code == 400
    # author can fetch; an unrelated student cannot; a learner who was served the question can
    token_url = r.json()["image_url"].split("/api/v1")[1]
    assert tc.get(f"{API}{token_url}").status_code == 200
    stranger = auth_client(make_user("student"))
    assert stranger.get(f"{API}{token_url}").status_code in (404, 403)
    assert tc.delete(f"{API}/teacher/questions/{q.pk}/media/?kind=image").status_code == 204
    assert tc.delete(f"{API}/teacher/questions/{q.pk}/media/?kind=x").status_code == 400
