"""Idempotent full-platform seed command: RBAC, settings, users, catalog, CMS, assessments, enrollments, certificates, engagement, commerce."""
import hashlib
import io
from datetime import timedelta
from decimal import Decimal

import requests
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas

from apps.accounts.models import Profile, TeacherAgreement, TeacherDocument, TeacherProfile, User
from apps.assessments.models import Assignment, Attempt, Question, QuestionOption, Quiz, QuizQuestion, RubricCriterion, Submission
from apps.catalog.models import Bundle, BundleCourse, Category, Course, CourseFAQ, Lesson, LessonResource, Review, Section, Tag, Wishlist
from apps.certificates.models import Certificate, CertificateTemplate
from apps.certificates.services import _sign as sign_certificate
from apps.cms.models import Banner, BlogCategory, BlogPost, ContactSubmission, FeaturedSection, Menu, NewsletterSubscriber, Partner, SiteFAQ, StaticPage, Testimonial
from apps.commerce.models import Cart, CartItem, Coupon, Invoice, LedgerEntry, Order, OrderItem, Payment, ReferralCode
from apps.common.models import AuditLog
from apps.engagement.models import Announcement, Attendance, Badge, Bookmark, Discussion, Highlight, LearnerGoal, LiveClass, Message, Note, Notification, PointsLedger, Reply, StreakState, SupportTicket, TicketReply, UserBadge
from apps.enrollments.models import Enrollment, LearningActivity, LessonProgress
from apps.payouts.models import Payout, TeacherEarning
from apps.rbac.services import seed_defaults as seed_rbac
from apps.reports.models import ScheduledReport
from apps.site_config.services import clear_caches, set_feature, set_setting


def _pdf_bytes(title: str, subtitle: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(72, 740, title[:60])
    c.setFont("Helvetica", 12)
    c.drawString(72, 710, subtitle[:90])
    c.drawString(72, 680, "Green Education — Practical Course Resource PDF")
    c.showPage()
    c.save()
    return buf.getvalue()


def _png_bytes(width: int, height: int, bg: tuple[int, int, int], accent: tuple[int, int, int], label: str = "") -> bytes:
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, height - max(12, height // 10), width, height], fill=accent)
    draw.ellipse([width // 10, height // 6, width // 3, height // 6 + width // 5], fill=accent)
    if label:
        draw.text((width // 10, height // 2), label[:40], fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _partner_logo_bytes(name: str, idx: int = 0) -> bytes:
    img = Image.new("RGBA", (320, 88), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([2, 6, 318, 82], radius=12, fill=(255, 255, 255, 255), outline=(226, 232, 240, 255), width=2)
    colors = [
        (5, 150, 105, 255),
        (37, 99, 235, 255),
        (124, 58, 237, 255),
        (217, 119, 6, 255),
        (225, 29, 72, 255),
        (13, 148, 136, 255),
    ]
    accent = colors[idx % len(colors)]
    # Clean geometric brand emblem on the left
    shape = idx % 6
    if shape == 0:
        draw.rounded_rectangle([18, 22, 62, 66], radius=8, fill=accent)
        draw.rectangle([29, 33, 51, 55], outline=(255, 255, 255, 255), width=3)
    elif shape == 1:
        draw.polygon([(40, 20), (64, 66), (16, 66)], fill=accent)
        draw.polygon([(40, 36), (52, 60), (28, 60)], fill=(255, 255, 255, 255))
    elif shape == 2:
        draw.ellipse([18, 22, 62, 66], fill=accent)
        draw.ellipse([30, 34, 50, 54], fill=(255, 255, 255, 255))
    elif shape == 3:
        draw.polygon([(40, 20), (62, 44), (40, 68), (18, 44)], fill=accent)
        draw.ellipse([33, 37, 47, 51], fill=(255, 255, 255, 255))
    elif shape == 4:
        draw.rounded_rectangle([18, 22, 62, 66], radius=14, fill=accent)
        draw.line([(28, 54), (40, 30), (52, 54)], fill=(255, 255, 255, 255), width=4)
    else:
        draw.ellipse([18, 22, 62, 66], fill=accent)
        draw.rectangle([30, 34, 50, 54], outline=(255, 255, 255, 255), width=3)
    try:
        font = ImageFont.load_default(size=24)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((78, 30), name[:20], fill=(15, 23, 42, 255), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _download_or_fallback(url: str, fallback_fn) -> bytes:
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        if resp.ok and len(resp.content) > 5000:
            return resp.content
    except Exception:
        pass
    return fallback_fn()


def _attach_photo(field, filename: str, url: str, width: int, height: int, bg: tuple[int, int, int], accent: tuple[int, int, int], label: str = "", force: bool = False):
    if field and not force:
        try:
            if field.size > 15000:
                return
        except Exception:
            return
    data = _download_or_fallback(url, lambda: _png_bytes(width, height, bg, accent, label))
    if field:
        field.delete(save=False)
    field.save(filename, ContentFile(data), save=True)


def _attach_partner_logo(field, filename: str, name: str, idx: int = 0, force: bool = False):
    if field and not force:
        return
    if field:
        field.delete(save=False)
    field.save(filename, ContentFile(_partner_logo_bytes(name, idx)), save=True)


class Command(BaseCommand):
    help = "Seed complete demo/initial data for all LMS backend features (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--refresh-media", action="store_true", help="Re-download and replace existing seeded images.")

    @transaction.atomic
    def handle(self, *args, **options):
        now = timezone.now()
        force_media = bool(options.get("refresh_media"))

        # 1. RBAC & Site Settings
        seed_rbac()
        for k, v in {
            "site_name": "Green Education",
            "support_email": "support@greeneducations.com",
            "gst_rate_percent": "18.00",
            "default_commission_percent": "30.00",
            "tds_percent": "10.00",
            "refund_window_days": 7,
            "refund_max_progress_percent": 20,
            "review_min_progress_percent": 10,
            "min_payout_amount": "500.00",
            "password_min_length": 6,
            "seo_default_title": "Green Education | Learn In-Demand Skills & Build Real Projects",
            "seo_default_description": "Practical project-based courses in AutoCAD, SketchUp, 3D Rendering, Photography, and ChatGPT & AI.",
        }.items():
            set_setting(k, v)
        for fk, fv in {
            "maintenance_mode": False,
            "registration_open": True,
            "teacher_signup_open": True,
            "guest_checkout": False,
        }.items():
            set_feature(fk, fv)

        # 2. Users & Profiles
        admin_user, created = User.objects.get_or_create(
            email="admin@greeneducations.com",
            defaults={
                "name": "Green Education Admin",
                "role": User.Role.SUPER_ADMIN,
                "status": User.Status.ACTIVE,
                "is_staff": True,
                "is_superuser": True,
                "email_verified_at": now,
            },
        )
        if created:
            admin_user.set_password("Admin@123456")
            admin_user.save()
        Profile.objects.get_or_create(user=admin_user, defaults={"country": "IN", "state": "Maharashtra"})

        saad, created = User.objects.get_or_create(
            email="saad@greeneducations.com",
            defaults={
                "name": "Saad Shamzz",
                "mobile": "+919876543210",
                "role": User.Role.TEACHER,
                "status": User.Status.ACTIVE,
                "email_verified_at": now,
            },
        )
        if created:
            saad.set_password("Teacher@123456")
            saad.save()
        saad_prof, _ = Profile.objects.get_or_create(user=saad, defaults={"bio": "Founder & Lead Instructor", "country": "IN"})
        _attach_photo(saad_prof.avatar, "saad.jpg", "https://images.pexels.com/photos/7752811/pexels-photo-7752811.jpeg?auto=compress&cs=tinysrgb&w=600", 300, 300, (15, 23, 42), (16, 185, 129), "Saad Shamzz", force_media)
        TeacherProfile.objects.get_or_create(
            user=saad,
            defaults={
                "slug": "saad-shamzz",
                "headline": "Founder & Lead Instructor",
                "bio": "Interior designer and visualization specialist with 8+ years of experience in AutoCAD, SketchUp, 3D rendering, and AI workflows.",
                "expertise": ["AutoCAD", "SketchUp", "3D Rendering", "AI & ChatGPT"],
                "experience_years": 8,
                "website": "https://greeneducations.com",
                "approval_status": TeacherProfile.Approval.APPROVED,
                "approved_at": now,
                "approved_by": admin_user,
                "bank_account_name": "Saad Shamzz",
                "bank_ifsc": "HDFC0001234",
                "upi_id": "saad@upi",
            },
        )
        TeacherAgreement.objects.get_or_create(teacher=saad, version="v1.0")
        if not TeacherDocument.objects.filter(teacher=saad).exists():
            td = TeacherDocument(teacher=saad, kind=TeacherDocument.Kind.QUALIFICATION, original_name="saad-certification.pdf", status=TeacherDocument.Status.APPROVED, reviewed_by=admin_user, reviewed_at=now)
            td.file.save("saad-certification.pdf", ContentFile(_pdf_bytes("Instructor Verification", "Saad Shamzz — Certified Design & Visualization Specialist")), save=True)

        priya, created = User.objects.get_or_create(
            email="priya@greeneducations.com",
            defaults={
                "name": "Priya Verma",
                "role": User.Role.TEACHER,
                "status": User.Status.ACTIVE,
                "email_verified_at": now,
            },
        )
        if created:
            priya.set_password("Teacher@123456")
            priya.save()
        priya_prof, _ = Profile.objects.get_or_create(user=priya, defaults={"bio": "Photography & AI Specialist", "country": "IN"})
        _attach_photo(priya_prof.avatar, "priya.jpg", "https://images.pexels.com/photos/7752805/pexels-photo-7752805.jpeg?auto=compress&cs=tinysrgb&w=600", 300, 300, (30, 41, 59), (59, 130, 246), "Priya Verma", force_media)
        TeacherProfile.objects.get_or_create(
            user=priya,
            defaults={
                "slug": "priya-verma",
                "headline": "Photography & AI Specialist",
                "bio": "Commercial photographer and AI prompt engineer helping creators master practical workflows.",
                "expertise": ["Photography", "ChatGPT & AI"],
                "experience_years": 6,
                "approval_status": TeacherProfile.Approval.APPROVED,
                "approved_at": now,
                "approved_by": admin_user,
            },
        )
        TeacherAgreement.objects.get_or_create(teacher=priya, version="v1.0")

        ayesha, created = User.objects.get_or_create(
            email="ayesha@greeneducations.com",
            defaults={
                "name": "Ayesha Khan",
                "mobile": "+919811122233",
                "role": User.Role.STUDENT,
                "status": User.Status.ACTIVE,
                "email_verified_at": now,
            },
        )
        if created:
            ayesha.set_password("Student@123456")
            ayesha.save()
        ayesha_prof, _ = Profile.objects.get_or_create(user=ayesha, defaults={"bio": "Architecture & interior design learner", "country": "IN", "state": "Delhi"})
        _attach_photo(ayesha_prof.avatar, "ayesha.jpg", "https://images.pexels.com/photos/16160869/pexels-photo-16160869.jpeg?auto=compress&cs=tinysrgb&w=600", 300, 300, (6, 78, 59), (52, 211, 153), "Ayesha Khan", force_media)

        rohan, created = User.objects.get_or_create(
            email="student@greeneducations.com",
            defaults={
                "name": "Rohan Sharma",
                "role": User.Role.STUDENT,
                "status": User.Status.ACTIVE,
                "email_verified_at": now,
            },
        )
        if created:
            rohan.set_password("Student@123456")
            rohan.save()
        Profile.objects.get_or_create(user=rohan, defaults={"country": "IN"})

        # 3. Categories & Tags
        cat_specs = [
            ("AutoCAD", "autocad", "2D drafting, floor plans, and technical drawings."),
            ("SketchUp", "sketchup", "3D modeling, furniture, and interior layouts."),
            ("3D Rendering", "3d-rendering", "Realistic interiors, materials, lighting, and rendering."),
            ("Photography", "photography", "Camera basics, composition, lighting, and editing."),
            ("ChatGPT & AI", "chatgpt-ai", "Prompting, AI tools, and practical workflows."),
        ]
        categories = {}
        for pos, (name, slug, desc) in enumerate(cat_specs):
            cat, _ = Category.objects.get_or_create(slug=slug, defaults={"name": name, "description": desc, "position": pos, "is_active": True})
            categories[slug] = cat

        tags = []
        for tname, tslug in [("Beginner Friendly", "beginner-friendly"), ("Project-Based", "project-based"), ("Certification", "certification"), ("2D/3D Design", "2d-3d-design"), ("AI Workflows", "ai-workflows")]:
            t, _ = Tag.objects.get_or_create(slug=tslug, defaults={"name": tname})
            tags.append(t)

        # 4. Courses, Sections, Lessons, FAQs, Reviews
        course_specs = [
            ("AutoCAD Masterclass", "autocad-masterclass", "Learn 2D drafting, floor plans, and technical drawings.", "autocad", saad, Course.Level.BEGINNER, "1999.00", "1499.00", 600, (15, 23, 42), (220, 38, 38), "https://images.pexels.com/photos/3862379/pexels-photo-3862379.jpeg?auto=compress&cs=tinysrgb&w=1200"),
            ("SketchUp Interior Modeling", "sketchup-interior-modeling", "3D modeling, furniture, and interior layouts.", "sketchup", saad, Course.Level.BEGINNER, "2499.00", "1799.00", 1500, (30, 58, 138), (59, 130, 246), "https://images.pexels.com/photos/28456458/pexels-photo-28456458.jpeg?auto=compress&cs=tinysrgb&w=1200"),
            ("3D Rendering & Visualization", "3d-rendering-visualization", "Realistic interiors, materials, lighting, and rendering.", "3d-rendering", saad, Course.Level.INTERMEDIATE, "2999.00", "2199.00", 1800, (51, 65, 85), (245, 158, 11), "https://images.pexels.com/photos/33747726/pexels-photo-33747726.png?auto=compress&cs=tinysrgb&w=1200"),
            ("Photography Essentials", "photography-essentials", "Camera basics, composition, lighting, and editing.", "photography", priya, Course.Level.BEGINNER, "1499.00", "999.00", 1200, (24, 24, 27), (16, 185, 129), "https://images.pexels.com/photos/51383/photo-camera-subject-photographer-51383.jpeg?auto=compress&cs=tinysrgb&w=1200"),
            ("ChatGPT & AI Workflows", "chatgpt-ai-workflows", "Prompting, AI tools, and practical workflows.", "chatgpt-ai", priya, Course.Level.BEGINNER, "999.00", "0.00", 600, (6, 78, 59), (16, 185, 129), "https://images.pexels.com/photos/41390019/pexels-photo-41390019.jpeg?auto=compress&cs=tinysrgb&w=1200"),
        ]
        courses = []
        first_lessons = {}
        for title, slug, subtitle, cat_slug, teacher, level, price, disc, dur, bg, acc, img_url in course_specs:
            course, _ = Course.objects.get_or_create(
                slug=slug,
                defaults={
                    "teacher": teacher,
                    "title": title,
                    "subtitle": subtitle,
                    "description": f"<p>{subtitle} Built around real-world projects, step-by-step exercises, and downloadable templates.</p>",
                    "category": categories[cat_slug],
                    "level": level,
                    "language": "English",
                    "price": Decimal(price),
                    "discount_price": Decimal(disc),
                    "sale_starts_at": now - timedelta(days=1),
                    "sale_ends_at": now + timedelta(days=90),
                    "requirements": ["A laptop or desktop computer", "No prior experience required"],
                    "outcomes": [f"Master core {categories[cat_slug].name} tools", "Complete a portfolio-ready project", "Earn a verified certificate"],
                    "target_audience": ["Students", "Designers", "Working professionals"],
                    "status": Course.Status.PUBLISHED,
                    "published_at": now - timedelta(days=10),
                    "is_featured": True,
                    "is_trending": True,
                    "rating_avg": Decimal("4.80"),
                    "rating_count": 12,
                    "enrolled_count": 140,
                    "duration_minutes": dur,
                    "completion_min_progress": 50,
                },
            )
            course.tags.add(*tags[:3])
            _attach_photo(course.thumbnail, f"{slug}.jpg", img_url, 640, 360, bg, acc, title, force_media)
            courses.append(course)

            sec1, _ = Section.objects.get_or_create(course=course, position=0, defaults={"title": "Introduction & Setup", "description": "Getting started with tools and workspace."})
            sec2, _ = Section.objects.get_or_create(course=course, position=1, defaults={"title": "Practical Project", "description": "Hands-on real-world project."})
            l1, _ = Lesson.objects.get_or_create(
                section=sec1, position=0,
                defaults={
                    "title": f"Welcome to {title}",
                    "type": Lesson.Type.TEXT,
                    "text_content": f"<p>Welcome to <strong>{title}</strong>! In this introductory lesson, you will set up your workspace and learn how to get the most out of this course.</p>",
                    "duration_seconds": 300,
                    "is_preview": True,
                    "completion_mode": "manual",
                },
            )
            Lesson.objects.get_or_create(
                section=sec1, position=1,
                defaults={
                    "title": "Workspace & Core Tools Guide",
                    "type": Lesson.Type.TEXT,
                    "text_content": "<p>Step-by-step walkthrough of shortcuts, panels, layers, and essential settings.</p>",
                    "duration_seconds": 600,
                    "completion_mode": "manual",
                },
            )
            doc_lesson, _ = Lesson.objects.get_or_create(
                section=sec1, position=2,
                defaults={
                    "title": f"{title} — Quick Reference Guide (PDF)",
                    "type": Lesson.Type.DOCUMENT,
                    "duration_seconds": 300,
                    "completion_mode": "manual",
                },
            )
            if not doc_lesson.document_file:
                doc_lesson.document_file.save(f"{slug}-guide.pdf", ContentFile(_pdf_bytes(title, "Quick Reference Guide & Keyboard Shortcuts")), save=True)
            if not l1.resources.exists():
                pdf_bytes = _pdf_bytes(f"{title} Cheat Sheet", "Downloadable lesson resource")
                res = LessonResource(lesson=l1, title="Course Cheat Sheet (PDF)", size_bytes=len(pdf_bytes), original_name=f"{slug}-cheatsheet.pdf")
                res.file.save(f"{slug}-cheatsheet.pdf", ContentFile(pdf_bytes), save=True)
            Lesson.objects.get_or_create(
                section=sec2, position=0,
                defaults={
                    "title": "Hands-on Project Brief",
                    "type": Lesson.Type.TEXT,
                    "text_content": "<p>Apply everything you learned to complete your first portfolio-ready project.</p>",
                    "duration_seconds": 900,
                    "completion_mode": "manual",
                },
            )
            first_lessons[course.pk] = l1
            CourseFAQ.objects.get_or_create(course=course, question="Do I get lifetime access?", defaults={"answer": "Yes, once enrolled you have lifetime access to all lessons and updates.", "position": 0})

        bundle, _ = Bundle.objects.get_or_create(
            slug="complete-design-ai-bundle",
            defaults={"title": "Complete Design & AI Bundle", "description": "All 5 flagship Green Education courses in one discounted bundle.", "price": Decimal("4999.00"), "is_active": True},
        )
        _attach_photo(bundle.thumbnail, "bundle.jpg", "https://images.pexels.com/photos/1571460/pexels-photo-1571460.jpeg?auto=compress&cs=tinysrgb&w=1200", 640, 360, (6, 95, 70), (52, 211, 153), "Design & AI Bundle", force_media)
        for idx, c in enumerate(courses):
            BundleCourse.objects.get_or_create(bundle=bundle, course=c, defaults={"position": idx})
        Wishlist.objects.get_or_create(user=ayesha, course=courses[2])

        # 5. CMS (Banners, Sections, Menus, Testimonials, Partners, StaticPages, FAQs, Blog)
        hero, _ = Banner.objects.get_or_create(
            placement=Banner.Placement.HERO, position=0,
            defaults={
                "title": "Learn In-Demand Skills. Build Real Projects. Grow Your Future.",
                "subtitle": "At Green Education, we help you master industry-relevant software, creative tools, and AI skills through practical, project-based courses.",
                "link_url": "/courses",
                "cta_label": "Explore Courses",
                "is_active": True,
            },
        )
        _attach_photo(hero.image, "hero.jpg", "https://images.pexels.com/photos/8199137/pexels-photo-8199137.jpeg?auto=compress&cs=tinysrgb&w=1400", 1200, 720, (6, 78, 59), (16, 185, 129), "Green Education", force_media)

        strip, _ = Banner.objects.get_or_create(
            placement=Banner.Placement.STRIP, position=0,
            defaults={
                "title": "Explore Our Courses and Start Building Your Future",
                "subtitle": "Join thousands of learners and gain in-demand skills for a better tomorrow.",
                "link_url": "/courses",
                "cta_label": "Explore All Courses",
                "is_active": True,
            },
        )
        _attach_photo(strip.image, "strip.jpg", "https://images.pexels.com/photos/3184291/pexels-photo-3184291.jpeg?auto=compress&cs=tinysrgb&w=1200", 640, 320, (16, 185, 129), (6, 78, 59), "Start Learning", force_media)

        sec_courses, _ = FeaturedSection.objects.get_or_create(
            title="Explore Our Courses",
            defaults={"kind": "collection", "collection": "featured", "position": 0, "is_active": True},
        )
        sec_cats, _ = FeaturedSection.objects.get_or_create(
            title="Browse by Category",
            defaults={"kind": "categories", "position": 1, "is_active": True},
        )
        sec_cats.categories.set(list(categories.values()))

        Menu.objects.update_or_create(
            location="header",
            defaults={
                "items": [
                    {"label": "Home", "url": "/"},
                    {"label": "Courses", "url": "/courses"},
                    {"label": "Projects", "url": "/projects"},
                    {"label": "About Us", "url": "/about"},
                    {"label": "Contact", "url": "/contact"},
                    {"label": "Bundles", "url": "/bundles"},
                    {"label": "Blog", "url": "/blog"},
                ],
            },
        )
        Menu.objects.update_or_create(
            location="footer",
            defaults={
                "items": [
                    {"label": "Home", "url": "/"},
                    {"label": "Courses", "url": "/courses"},
                    {"label": "Projects", "url": "/projects"},
                    {"label": "About Us", "url": "/about"},
                    {"label": "Contact", "url": "/contact"},
                    {
                        "label": "Support",
                        "url": "",
                        "children": [
                            {"label": "FAQs", "url": "/faqs"},
                            {"label": "Help Center", "url": "/help-center"},
                            {"label": "Terms & Conditions", "url": "/terms-and-conditions"},
                            {"label": "Privacy Policy", "url": "/privacy-policy"},
                            {"label": "Refund Policy", "url": "/refund-policy"},
                        ],
                    },
                ],
                "footer_text": "Learn • Create • Grow — Practical, project-based courses for students and creators.",
                "social_links": {
                    "Instagram": "https://instagram.com",
                    "YouTube": "https://youtube.com",
                    "LinkedIn": "https://linkedin.com",
                    "Facebook": "https://facebook.com",
                },
            },
        )

        t1, _ = Testimonial.objects.get_or_create(
            name="Ayesha Khan",
            defaults={
                "designation": "SketchUp Course",
                "quote": "The course helped me understand 3D modeling and complete my first interior project. The practical approach and clear guidance made all the difference.",
                "rating": 5,
                "position": 0,
                "is_active": True,
            },
        )
        _attach_photo(t1.avatar, "testi-ayesha.jpg", "https://images.pexels.com/photos/16160869/pexels-photo-16160869.jpeg?auto=compress&cs=tinysrgb&w=400", 160, 160, (6, 78, 59), (52, 211, 153), "AK", force_media)
        t2, _ = Testimonial.objects.get_or_create(
            name="Rohan Sharma",
            defaults={
                "designation": "AutoCAD Masterclass",
                "quote": "Clear explanations and real floor-plan exercises helped me build confidence for client drafting projects.",
                "rating": 5,
                "position": 1,
                "is_active": True,
            },
        )
        _attach_photo(t2.avatar, "testi-rohan.jpg", "https://images.pexels.com/photos/2379004/pexels-photo-2379004.jpeg?auto=compress&cs=tinysrgb&w=400", 160, 160, (30, 58, 138), (96, 165, 250), "RS", force_media)

        for idx, (pname, pweb) in enumerate([
            ("Design Studio", "https://greeneducations.com"),
            ("ArchLabs", "https://greeneducations.com"),
            ("AI Creators", "https://greeneducations.com"),
            ("CADWorks", "https://greeneducations.com"),
            ("RenderForge", "https://greeneducations.com"),
            ("PixelCraft", "https://greeneducations.com"),
        ]):
            p, _ = Partner.objects.get_or_create(name=pname, defaults={"website": pweb, "position": idx, "is_active": True})
            _attach_partner_logo(p.logo, f"partner-{idx}.png", pname, idx, force_media)

        for slug, kind, ptitle, body in [
            ("about", StaticPage.Kind.ABOUT, "About Green Education", "<p>Green Education empowers learners with practical, project-based courses in AutoCAD, SketchUp, 3D Rendering, Photography, and ChatGPT & AI.</p>"),
            ("terms-and-conditions", StaticPage.Kind.TERMS, "Terms & Conditions", "<p>By using Green Education, you agree to our course access, fair use, and intellectual property guidelines.</p>"),
            ("privacy-policy", StaticPage.Kind.PRIVACY, "Privacy Policy", "<p>We protect your personal data and never sell learner information to third parties.</p>"),
            ("refund-policy", StaticPage.Kind.REFUND, "Refund Policy", "<p>Eligible courses can be refunded within 7 days of purchase if course progress is below 20%.</p>"),
        ]:
            StaticPage.objects.get_or_create(slug=slug, defaults={"kind": kind, "title": ptitle, "body": body, "is_published": True, "updated_by": admin_user})

        for idx, (fcat, fq, fa) in enumerate([
            ("Enrollment", "How do I enroll in a course?", "Create a student account, pick a course, and complete checkout or enroll directly in free courses."),
            ("Access", "How long do I have access to my courses?", "All standard courses include lifetime access to lessons and downloadable resources."),
            ("Certificates", "Do I receive a certificate after completion?", "Yes, verified certificates are issued automatically once you meet the completion criteria."),
            ("Payments", "Which payment methods are supported?", "UPI, cards, and net banking via Razorpay."),
        ]):
            SiteFAQ.objects.get_or_create(question=fq, defaults={"category": fcat, "answer": fa, "position": idx, "is_active": True})

        bcat, _ = BlogCategory.objects.get_or_create(slug="guides", defaults={"name": "Career & Guides"})
        for bslug, btitle, bexcerpt, burl in [
            ("getting-started-with-autocad", "Getting Started with AutoCAD for Interior Design", "Essential commands and drafting habits every beginner should know.", "https://images.pexels.com/photos/28976800/pexels-photo-28976800.jpeg?auto=compress&cs=tinysrgb&w=1200"),
            ("ai-workflows-for-architects", "5 Practical ChatGPT & AI Workflows for Designers", "Speed up concepting, client briefs, and documentation with AI.", "https://images.pexels.com/photos/8386440/pexels-photo-8386440.jpeg?auto=compress&cs=tinysrgb&w=1200"),
        ]:
            bp, _ = BlogPost.objects.get_or_create(
                slug=bslug,
                defaults={
                    "title": btitle,
                    "excerpt": bexcerpt,
                    "body": f"<p>{bexcerpt}</p><p>Start small, practice with real floor plans, and build a portfolio you can share with clients.</p>",
                    "category": bcat,
                    "author": saad,
                    "status": BlogPost.Status.PUBLISHED,
                    "published_at": now - timedelta(days=3),
                },
            )
            _attach_photo(bp.cover, f"{bslug}.jpg", burl, 800, 420, (15, 23, 42), (16, 185, 129), btitle, force_media)

        # 6. Assessments (Question Bank, Quizzes, Assignments, Sample Attempts & Submissions)
        seeded_quizzes = []
        seeded_assignments = []
        for c in courses:
            q1, _ = Question.objects.get_or_create(
                owner=c.teacher, course=c, text=f"Which skill is covered first in {c.title}?",
                defaults={"type": Question.Type.SINGLE, "difficulty": Question.Difficulty.EASY, "marks": Decimal("1.00")},
            )
            if not q1.options.exists():
                QuestionOption.objects.create(question=q1, text="Workspace setup & core tools", is_correct=True, position=0)
                QuestionOption.objects.create(question=q1, text="Unrelated topic", is_correct=False, position=1)
            quiz, _ = Quiz.objects.get_or_create(
                course=c, title=f"{c.title} — Module 1 Quiz",
                defaults={"created_by": c.teacher, "duration_minutes": 15, "pass_percent": 50, "is_published": True},
            )
            QuizQuestion.objects.get_or_create(quiz=quiz, question=q1, defaults={"position": 1})
            seeded_quizzes.append(quiz)
            asgn, _ = Assignment.objects.get_or_create(
                course=c, title=f"{c.title} — Practical Project",
                defaults={"created_by": c.teacher, "instructions": "Upload your project file or share a link.", "total_marks": Decimal("100.00"), "is_published": True},
            )
            RubricCriterion.objects.get_or_create(assignment=asgn, position=0, defaults={"title": "Project Accuracy", "description": "Clean layout and proportions", "max_points": Decimal("50.00")})
            RubricCriterion.objects.get_or_create(assignment=asgn, position=1, defaults={"title": "Presentation", "description": "Final polish and labeling", "max_points": Decimal("50.00")})
            seeded_assignments.append(asgn)

        # 7. Enrollments, Reviews, Certificates, Commerce, Payouts, Engagement
        enr_active, _ = Enrollment.objects.get_or_create(
            user=ayesha, course=courses[1],
            defaults={"status": Enrollment.Status.ACTIVE, "source": Enrollment.Source.PURCHASE, "progress_percent": Decimal("33.33"), "last_lesson": first_lessons[courses[1].pk], "last_accessed_at": now},
        )
        enr_done, _ = Enrollment.objects.get_or_create(
            user=ayesha, course=courses[4],
            defaults={"status": Enrollment.Status.COMPLETED, "source": Enrollment.Source.FREE, "progress_percent": Decimal("100.00"), "completed_at": now - timedelta(days=1), "last_lesson": first_lessons[courses[4].pk], "last_accessed_at": now},
        )
        LessonProgress.objects.get_or_create(enrollment=enr_done, lesson=first_lessons[courses[4].pk], defaults={"completed": True, "completed_at": now - timedelta(days=1), "watched_seconds": 300})
        LearningActivity.objects.get_or_create(user=ayesha, course=courses[4], day=now.date(), defaults={"seconds": 900, "lessons_completed": 1})

        Review.objects.get_or_create(
            course=courses[1], user=ayesha,
            defaults={"rating": 5, "comment": "Super practical! The SketchUp interior modeling workflow is easy to follow and practical.", "status": Review.Status.PUBLISHED},
        )

        tmpl, _ = CertificateTemplate.objects.get_or_create(
            is_default=True,
            defaults={"name": "Green Education Official", "signer_name": "Saad Shamzz", "signer_title": "Founder & Lead Instructor", "accent_color": "#047857"},
        )
        cert_num = "GE-CERT-2026-0001"
        if not Certificate.objects.filter(enrollment=enr_done, status=Certificate.Status.ACTIVE).exists():
            completed_on = (enr_done.completed_at or now).date()
            issued_at = now
            Certificate.objects.create(
                user=ayesha, course=courses[4], enrollment=enr_done,
                number=cert_num, verification_code="GE2026VERIFIED01",
                holder_name=ayesha.name, course_title=courses[4].title, teacher_name=courses[4].teacher.name,
                completed_on=completed_on, issued_at=issued_at, template=tmpl,
                signature=sign_certificate(cert_num, ayesha.pk, courses[4].pk, issued_at, ayesha.name, completed_on),
            )

        Coupon.objects.get_or_create(
            code="WELCOME20",
            defaults={"description": "20% welcome discount", "discount_type": Coupon.DiscountType.PERCENT, "value": Decimal("20.00"), "is_active": True, "created_by": admin_user},
        )
        order, _ = Order.objects.get_or_create(
            number="ORD-2026-0001",
            defaults={
                "user": ayesha, "status": Order.Status.PAID,
                "subtotal": Decimal("1799.00"), "tax_total": Decimal("323.82"), "total": Decimal("2122.82"),
                "paid_at": now - timedelta(days=2), "fulfilled_at": now - timedelta(days=2),
                "billing": {"name": ayesha.name, "country": "IN", "state": "Delhi"},
            },
        )
        oi, _ = OrderItem.objects.get_or_create(
            order=order, course=courses[1],
            defaults={"title": courses[1].title, "teacher": courses[1].teacher, "list_price": Decimal("2499.00"), "unit_price": Decimal("1799.00"), "tax": Decimal("323.82"), "total": Decimal("2122.82")},
        )
        if enr_active.order_item_id is None:
            enr_active.order_item = oi
            enr_active.save(update_fields=["order_item"])
        Payment.objects.get_or_create(
            razorpay_order_id="order_seed_0001",
            defaults={"order": order, "razorpay_payment_id": "pay_seed_0001", "status": Payment.Status.CAPTURED, "amount_paise": 212282, "method": "upi", "captured_at": now - timedelta(days=2)},
        )
        Invoice.objects.get_or_create(order=order, defaults={"number": "INV-2026-0001", "subtotal": Decimal("1799.00"), "discount_total": Decimal("0.00"), "tax_total": Decimal("323.82"), "total": Decimal("2122.82")})
        LedgerEntry.objects.get_or_create(key="seed:sale:order1", defaults={"entry_type": LedgerEntry.Type.PAYMENT, "order": order, "amount": Decimal("2122.82"), "description": "Seed order payment"})
        TeacherEarning.objects.get_or_create(
            order_item=oi,
            defaults={
                "teacher": courses[1].teacher, "course": courses[1],
                "sale_amount": Decimal("1799.00"), "platform_percent": Decimal("30.00"),
                "platform_fee": Decimal("539.70"), "teacher_amount": Decimal("1259.30"),
                "status": TeacherEarning.Status.AVAILABLE, "available_at": now - timedelta(days=1),
            },
        )

        Attempt.objects.get_or_create(
            quiz=seeded_quizzes[1], user=ayesha, number=1,
            defaults={"enrollment": enr_active, "status": Attempt.Status.GRADED, "submitted_at": now - timedelta(hours=6), "score": Decimal("1.00"), "max_score": Decimal("1.00"), "percent": Decimal("100.00"), "passed": True},
        )
        Submission.objects.get_or_create(
            assignment=seeded_assignments[1], user=ayesha, attempt_no=1,
            defaults={"text": "Completed the living room 3D interior layout and attached my portfolio link.", "link_url": "https://greeneducations.com/projects", "status": Submission.Status.SUBMITTED},
        )

        b1, _ = Badge.objects.get_or_create(code="first-step", defaults={"name": "First Step", "description": "Completed your first lesson", "points": 50})
        Badge.objects.get_or_create(code="course-finisher", defaults={"name": "Course Finisher", "description": "Completed a full course", "points": 200})
        Badge.objects.get_or_create(code="streak-7", defaults={"name": "7-Day Streak", "description": "Learned 7 days in a row", "points": 150})
        UserBadge.objects.get_or_create(user=ayesha, badge=b1)
        StreakState.objects.get_or_create(user=ayesha, defaults={"current": 3, "longest": 5, "last_active_date": now.date()})
        PointsLedger.objects.get_or_create(key="seed:ayesha:welcome", defaults={"user": ayesha, "points": 50, "reason": "Welcome bonus"})
        LearnerGoal.objects.get_or_create(user=ayesha, defaults={"daily_minutes": 30})
        Note.objects.get_or_create(user=ayesha, lesson=first_lessons[courses[1].pk], position_seconds=0, defaults={"content": "Remember to use shortcut keys for faster 3D navigation."})
        Bookmark.objects.get_or_create(user=ayesha, lesson=first_lessons[courses[1].pk], position_seconds=0, defaults={"label": "Intro & Setup"})
        Highlight.objects.get_or_create(user=ayesha, lesson=first_lessons[courses[1].pk], text="set up your workspace", defaults={"note": "Key first step", "color": "green"})
        disc, _ = Discussion.objects.get_or_create(course=courses[1], user=ayesha, title="Best SketchUp plugins for interiors?", defaults={"lesson": first_lessons[courses[1].pk], "body": "Which plugins do you recommend for beginners?"})
        Reply.objects.get_or_create(discussion=disc, user=saad, defaults={"body": "Start with the built-in Push/Pull and Follow Me tools before adding plugins!", "is_answer": True})
        if not Message.objects.filter(sender=ayesha, recipient=saad, course=courses[1]).exists():
            Message.objects.create(sender=ayesha, recipient=saad, course=courses[1], body="Hi Sir, I just started the SketchUp course and loved lesson 1!")
            Message.objects.create(sender=saad, recipient=ayesha, course=courses[1], body="Welcome Ayesha! Feel free to share your floor plan project when ready.")
        lc, _ = LiveClass.objects.get_or_create(
            course=courses[1], title="Live Q&A: Interior Floor Planning",
            defaults={"created_by": saad, "start_at": now + timedelta(days=3), "duration_minutes": 60, "provider": LiveClass.Provider.JITSI, "join_url": "https://meet.jit.si/greeneducation-live-1"},
        )
        Attendance.objects.get_or_create(live_class=lc, user=ayesha, defaults={"status": Attendance.Status.PRESENT, "joined_at": now})
        Announcement.objects.get_or_create(
            title="Welcome to Green Education", course=None,
            defaults={"author": admin_user, "audience": "all", "body": "Explore our new AutoCAD, SketchUp, 3D Rendering, Photography, and ChatGPT & AI courses!"},
        )
        Notification.objects.get_or_create(
            user=ayesha, dedupe_key="seed:welcome:ayesha",
            defaults={"category": "account", "key": "welcome", "title": "Welcome to Green Education", "body": "Your learning journey starts today!"},
        )
        ticket, _ = SupportTicket.objects.get_or_create(
            user=ayesha, subject="Question about certificate download",
            defaults={"category": "course", "priority": "normal", "status": SupportTicket.Status.PENDING},
        )
        if not ticket.replies.exists():
            TicketReply.objects.create(ticket=ticket, author=admin_user, body="Hi Ayesha, you can download your verified PDF anytime from Student > Certificates.")

        # 8. Cart, Referrals, Payouts, Contact, Newsletter, Scheduled Reports & Audit
        cart, _ = Cart.objects.get_or_create(user=rohan)
        CartItem.objects.get_or_create(cart=cart, course=courses[0])
        ReferralCode.objects.get_or_create(user=ayesha, defaults={"code": "AYESHA10"})
        Payout.objects.get_or_create(
            teacher=saad, payment_reference="UTR-SEED-2026-001",
            defaults={"gross_amount": Decimal("500.00"), "tds_rate": Decimal("10.00"), "tds_amount": Decimal("50.00"), "net_amount": Decimal("450.00"), "status": Payout.Status.PAID, "decided_by": admin_user, "decided_at": now - timedelta(days=1), "paid_by": admin_user, "paid_at": now - timedelta(days=1)},
        )
        ContactSubmission.objects.get_or_create(
            email="visitor@example.com", subject="Corporate training inquiry",
            defaults={"name": "Vikram Mehta", "message": "We would like to enroll 15 architects in AutoCAD & SketchUp.", "status": ContactSubmission.Status.NEW},
        )
        NewsletterSubscriber.objects.get_or_create(
            email="ayesha@greeneducations.com",
            defaults={"token_hash": hashlib.sha256(b"seed-sub-1").hexdigest(), "confirmed_at": now},
        )
        ScheduledReport.objects.get_or_create(
            name="Weekly Revenue Summary",
            defaults={"report": "revenue_summary", "params": {"days": 30}, "fmt": "csv", "recipients": ["admin@greeneducations.com"], "frequency": ScheduledReport.Frequency.WEEKLY, "next_run_at": now + timedelta(days=7), "created_by": admin_user},
        )
        if not AuditLog.objects.filter(action="seed.completed").exists():
            AuditLog.objects.create(actor=admin_user, actor_email=admin_user.email, action="seed.completed", target_type="system", target_repr="Green Education Seed")

        clear_caches("all")
        self.stdout.write(self.style.SUCCESS(
            "Seeded all data successfully!\n"
            "  Admin:   admin@greeneducations.com / Admin@123456\n"
            "  Teacher: saad@greeneducations.com  / Teacher@123456\n"
            "  Student: ayesha@greeneducations.com / Student@123456\n"
            "  Certificate Verify Code: GE2026VERIFIED01 (Number: GE-CERT-2026-0001)"
        ))
