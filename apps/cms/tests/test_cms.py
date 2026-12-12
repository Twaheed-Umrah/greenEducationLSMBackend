import io
from datetime import timedelta

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image

from apps.cms.models import ContactSubmission, NewsletterSubscriber, StaticPage
from conftest import auth_client, make_user

pytestmark = pytest.mark.django_db
U = "/api/v1/"
A = U + "admin/cms/"


def img(name="a.png"):
    b = io.BytesIO()
    Image.new("RGB", (20, 10), "red").save(b, "PNG")
    return SimpleUploadedFile(name, b.getvalue(), content_type="image/png")


@pytest.fixture
def adm():
    return auth_client(make_user("admin"))


# ------------------------------------------------------------------ permissions
@pytest.mark.parametrize("path", ["banners", "testimonials", "partners", "sections", "pages", "faqs", "blog/posts", "blog/categories", "contact", "subscribers", "menus"])
def test_admin_endpoints_role_gates(client, path, adm):
    assert client.get(f"{A}{path}/").status_code == 401
    assert auth_client(make_user("student")).get(f"{A}{path}/").status_code == 403
    assert auth_client(make_user("teacher")).get(f"{A}{path}/").status_code == 403
    assert auth_client(make_user("support")).get(f"{A}{path}/").status_code == 403
    assert adm.get(f"{A}{path}/").status_code == 200


def test_sub_admin_can_view_not_write(adm):
    sub = auth_client(make_user("sub_admin"))
    assert sub.post(f"{A}faqs/", {"question": "q", "answer": "a"}, format="json").status_code == 403


# ------------------------------------------------------------------ pages
def test_page_lifecycle_versioning_and_sanitising(adm, client):
    r = adm.post(f"{A}pages/", {"title": "Terms of Use", "kind": "terms", "body": "<p>ok</p><script>alert(1)</script><a href='javascript:x'>l</a>", "is_published": False}, format="json")
    assert r.status_code == 201, r.content
    pg = r.json()
    assert pg["slug"] == "terms-of-use" and "<script" not in pg["body"] and "javascript:" not in pg["body"] and pg["version"] == 1
    assert client.get(f"{U}cms/pages/terms-of-use/").status_code == 404            # draft invisible
    adm.patch(f"{A}pages/{pg['id']}/", {"is_published": True}, format="json")
    assert client.get(f"{U}cms/pages/terms-of-use/").json()["version"] == 1
    adm.patch(f"{A}pages/{pg['id']}/", {"body": "<p>new</p>"}, format="json")
    assert client.get(f"{U}cms/pages/terms-of-use/").json()["version"] == 2
    assert adm.post(f"{A}pages/", {"title": "Terms of Use", "body": "x"}, format="json").json()["slug"] == "terms-of-use-2"
    assert adm.patch(f"{A}pages/{pg['id']}/", {"slug": "terms-of-use-2"}, format="json").status_code == 409
    assert adm.post(f"{A}pages/", {"title": "x", "body": "y", "structured_data": [1]}, format="json").status_code == 400
    assert client.get(f"{U}cms/pages/").json()[0]["slug"] == "terms-of-use"
    assert adm.delete(f"{A}pages/{pg['id']}/").status_code == 204
    assert adm.delete(f"{A}pages/{pg['id']}/").status_code == 404


# ------------------------------------------------------------------ banners/home
def test_banners_window_and_validation(adm, client):
    mk = lambda **kw: adm.post(f"{A}banners/", {"title": "Sale", "image": img(), "link_url": "/courses", **kw}, format="multipart")
    assert mk().status_code == 201
    assert mk(link_url="javascript:alert(1)").status_code == 400
    assert mk(link_url="http://insecure.com").status_code == 400
    now = timezone.now()
    assert mk(title="Past", ends_at=(now - timedelta(days=1)).isoformat(), starts_at=(now - timedelta(days=2)).isoformat()).status_code == 201
    assert mk(title="Future", starts_at=(now + timedelta(days=1)).isoformat()).status_code == 201
    assert mk(title="Bad", starts_at=now.isoformat(), ends_at=(now - timedelta(hours=1)).isoformat()).status_code == 400
    bad_img = SimpleUploadedFile("x.png", b"not an image", content_type="image/png")
    assert adm.post(f"{A}banners/", {"title": "x", "image": bad_img}, format="multipart").status_code == 400
    titles = [b["title"] for b in client.get(f"{U}cms/home/").json()["banners"]]
    assert titles == ["Sale"]


def test_home_featured_only_published_courses(adm, client, teacher, make_course):
    pub = make_course(teacher, title="Pub")
    draft = make_course(teacher, title="Draft", published=False)
    assert adm.post(f"{A}sections/", {"title": "Picks", "kind": "courses", "courses": [draft.pk]}, format="json").status_code == 400
    assert adm.post(f"{A}sections/", {"title": "Picks", "kind": "courses", "courses": [pub.pk]}, format="json").status_code == 201
    assert adm.post(f"{A}sections/", {"title": "Coll", "kind": "collection"}, format="json").status_code == 400
    assert adm.post(f"{A}sections/", {"title": "Top", "kind": "collection", "collection": "new"}, format="json").status_code == 201
    data = client.get(f"{U}cms/home/").json()
    assert [c["title"] for c in data["sections"][0]["courses"]] == ["Pub"]
    from apps.catalog.models import Course
    Course.objects.filter(pk=pub.pk).update(status="archived")
    from django.core.cache import cache
    cache.clear()
    assert client.get(f"{U}cms/home/").json()["sections"][0]["courses"] == []


def test_home_cache_invalidated_on_write(adm, client):
    assert client.get(f"{U}cms/home/").json()["testimonials"] == []
    adm.post(f"{A}testimonials/", {"name": "Asha", "quote": "Great <b>course</b>", "rating": 5}, format="json")
    assert client.get(f"{U}cms/home/").json()["testimonials"][0]["quote"] == "Great course"
    assert adm.post(f"{A}testimonials/", {"name": "x", "quote": "y", "rating": 9}, format="json").status_code == 400


def test_partners_faqs_menus(adm, client):
    assert adm.post(f"{A}partners/", {"name": "Acme", "logo": img(), "website": "https://acme.com"}, format="multipart").status_code == 201
    assert adm.post(f"{A}partners/", {"name": "Evil", "logo": img(), "website": "javascript:1"}, format="multipart").status_code == 400
    adm.post(f"{A}faqs/", {"category": "Billing", "question": "Refunds?", "answer": "<p>7 days</p><img src=x onerror=1>"}, format="json")
    adm.post(f"{A}faqs/", {"question": "Hidden", "answer": "x", "is_active": False}, format="json")
    f = client.get(f"{U}cms/faqs/").json()
    assert f[0]["category"] == "Billing" and "onerror" not in f[0]["items"][0]["answer"] and len(f) == 1
    assert client.get(f"{U}cms/faqs/?q=refund").json()[0]["items"][0]["question"] == "Refunds?"
    items = [{"label": "Courses", "url": "/courses", "children": [{"label": "Free", "url": "/free"}]}]
    assert adm.put(f"{A}menus/", {"location": "header", "items": items}, format="json").status_code == 200
    assert adm.put(f"{A}menus/", {"location": "header", "items": [{"label": "x", "url": "javascript:1"}]}, format="json").status_code == 400
    deep = [{"label": "a", "url": "/a", "children": [{"label": "b", "url": "/b", "children": [{"label": "c", "url": "/c"}]}]}]
    assert adm.put(f"{A}menus/", {"location": "header", "items": deep}, format="json").status_code == 400
    assert adm.put(f"{A}menus/", {"location": "sidebar", "items": []}, format="json").status_code == 400
    assert client.get(f"{U}cms/menus/").json()["header"]["items"][0]["children"][0]["label"] == "Free"


# ------------------------------------------------------------------ blog
def test_blog_publish_schedule_search(adm, client):
    c = adm.post(f"{A}blog/categories/", {"name": "News"}, format="json").json()
    mk = lambda **kw: adm.post(f"{A}blog/posts/", {"title": "Hello World", "body": "<p>body text</p>", "category": c["id"], **kw}, format="json")
    assert mk().json()["status"] == "draft"
    live = mk(status="published", title="Live Post")
    assert live.status_code == 201 and live.json()["published_at"]
    future = mk(status="published", title="Soon", published_at=(timezone.now() + timedelta(days=2)).isoformat())
    assert future.status_code == 201
    slugs = [p["slug"] for p in client.get(f"{U}blog/").json()["results"]]
    assert slugs == ["live-post"]
    assert client.get(f"{U}blog/live-post/").status_code == 200
    assert client.get(f"{U}blog/soon/").status_code == 404
    assert client.get(f"{U}blog/hello-world/").status_code == 404
    assert client.get(f"{U}blog/?category=news").json()["count"] == 1
    assert client.get(f"{U}blog/?q=zzz").json()["count"] == 0
    assert client.get(f"{U}blog/categories/").json()[0]["post_count"] == 1
    assert "body" not in client.get(f"{U}blog/").json()["results"][0]
    sm = client.get(f"{U}cms/sitemap/").json()
    assert [p["slug"] for p in sm["posts"]] == ["live-post"]


# ------------------------------------------------------------------ contact + newsletter
def test_contact_form(client, adm, support_client=None):
    ok = {"name": "Ravi", "email": "ravi@example.com", "subject": "Hi", "message": "I need help with my course."}
    assert client.post(f"{U}cms/contact/", ok, format="json").status_code == 201
    assert client.post(f"{U}cms/contact/", {**ok, "email": "bad"}, format="json").status_code == 400
    assert client.post(f"{U}cms/contact/", {**ok, "message": "short"}, format="json").status_code == 400
    assert client.post(f"{U}cms/contact/", {**ok, "website": "http://spam"}, format="json").status_code == 201
    assert client.post(f"{U}cms/contact/", {**ok, "message": "<script>alert(1)</script>Please call me back"}, format="json").status_code == 201
    assert not any("<script" in c.message for c in ContactSubmission.objects.all())
    assert ContactSubmission.objects.filter(status="spam").count() == 1
    inbox = adm.get(f"{A}contact/?status=new").json()
    assert inbox["count"] == 2
    cid = inbox["results"][0]["id"]
    assert adm.patch(f"{A}contact/{cid}/", {"status": "handled"}, format="json").json()["status"] == "handled"
    assert adm.patch(f"{A}contact/{cid}/", {"status": "zzz"}, format="json").status_code == 400
    assert adm.get(f"{A}contact/?q=ravi").json()["count"] == 3


def test_contact_throttled(client, settings):
    from django.core.cache import cache
    settings.THROTTLE_ENABLED = True
    cache.clear()
    ok = {"name": "R", "email": "r@example.com", "message": "I need help with my course."}
    codes = [client.post(f"{U}cms/contact/", ok, format="json").status_code for _ in range(12)]
    assert codes.count(201) == 10 and 429 in codes
    assert client.get(f"{U}cms/home/").status_code == 200               # reads are not subject to the contact limit


def test_newsletter_double_opt_in(client, adm):
    r = client.post(f"{U}cms/newsletter/subscribe/", {"email": "N@Example.com"}, format="json")
    assert r.status_code == 202 and len(mail.outbox) == 1
    token = mail.outbox[0].body.split("token=")[1].split()[0]
    s = NewsletterSubscriber.objects.get()
    assert s.email == "n@example.com" and not s.confirmed_at and token not in s.token_hash
    assert adm.get(f"{A}subscribers/?status=pending").json()["count"] == 1
    assert client.post(f"{U}cms/newsletter/confirm/", {"token": "wrong"}, format="json").status_code == 404
    assert client.post(f"{U}cms/newsletter/confirm/", {"token": token}, format="json").status_code == 200
    assert client.post(f"{U}cms/newsletter/confirm/", {"token": token}, format="json").status_code == 200
    mail.outbox.clear()
    assert client.post(f"{U}cms/newsletter/subscribe/", {"email": "n@example.com"}, format="json").status_code == 202   # no enumeration, no second mail
    assert mail.outbox == [] and NewsletterSubscriber.objects.count() == 1
    assert client.post(f"{U}cms/newsletter/subscribe/", {"email": "bad"}, format="json").status_code == 400
    assert client.post(f"{U}cms/newsletter/subscribe/", {}, format="json").status_code == 400
    assert "n@example.com" in adm.get(f"{A}subscribers/export/").content.decode()
    from apps.cms import services
    assert client.post(f"{U}cms/newsletter/unsubscribe/", {"token": "x"}, format="json").status_code == 404
    t = services.unsubscribe_token("n@example.com")
    assert client.post(f"{U}cms/newsletter/unsubscribe/", {"token": t}, format="json").status_code == 200
    assert client.post(f"{U}cms/newsletter/unsubscribe/", {"token": t}, format="json").status_code == 200
    assert "n@example.com" not in adm.get(f"{A}subscribers/export/").content.decode()
    assert adm.get(f"{A}subscribers/export/?fmt=zip").status_code == 400
    client.post(f"{U}cms/newsletter/subscribe/", {"email": "n@example.com"}, format="json")      # re-subscribe needs a fresh confirmation
    assert NewsletterSubscriber.objects.get().unsubscribed_at is None and NewsletterSubscriber.objects.get().confirmed_at is not None


def test_expired_confirmation_rejected(client):
    client.post(f"{U}cms/newsletter/subscribe/", {"email": "old@example.com"}, format="json")
    token = mail.outbox[0].body.split("token=")[1].split()[0]
    NewsletterSubscriber.objects.update(updated_at=timezone.now() - timedelta(days=8))
    assert client.post(f"{U}cms/newsletter/confirm/", {"token": token}, format="json").status_code == 404
