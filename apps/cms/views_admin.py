"""Admin CMS. One generic CRUD pair serves every content type (permission prefix per resource) so there is no per-model duplication."""
from django.db.models import Count, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.services import unique_slug
from apps.common.audit import log_action
from apps.common.exceptions import Conflict, NotFound, ServiceError
from apps.common.exports import export_response
from apps.common.permissions import require
from apps.engagement.serializers import passthrough

from . import services
from .models import Banner, BlogCategory, BlogPost, ContactSubmission, FeaturedSection, Menu, NewsletterSubscriber, Partner, SiteFAQ, StaticPage, Testimonial
from .serializers import (BannerSerializer, BlogCategorySerializer, BlogPostSerializer, ContactSerializer, FAQSerializer, FeaturedSectionSerializer, MenuSerializer, PartnerSerializer,
                          StaticPageSerializer, SubscriberSerializer, TestimonialSerializer)

Obj = passthrough
PARSERS = [MultiPartParser, FormParser, JSONParser]


def make_views(name, model, serializer, perm, tag, *, slug_from=None, pagination=True, before_save=None, protect=None):
    """Returns (ListCreateView, DetailView) for `model`. perm = RBAC prefix (view/create/update/delete)."""

    class ListCreate(generics.ListCreateAPIView):
        parser_classes = PARSERS
        queryset = model.objects.all()
        serializer_class = serializer
        pagination_class = generics.ListCreateAPIView.pagination_class if pagination else None
        filterset_fields = None

        def get_permissions(self):
            return [IsAuthenticated(), require(f"{perm}.{'view' if self.request.method == 'GET' else 'create'}")()]

        @extend_schema(tags=[tag], summary=f"List {name}")
        def get(self, request, *a, **kw):
            return super().get(request, *a, **kw)

        @extend_schema(tags=[tag], summary=f"Create {name}")
        def post(self, request, *a, **kw):
            ser = self.get_serializer(data=request.data)
            ser.is_valid(raise_exception=True)
            extra = {}
            if slug_from and not ser.validated_data.get("slug"):
                extra["slug"] = unique_slug(model, ser.validated_data[slug_from], max_len=model._meta.get_field("slug").max_length)
            if before_save:
                extra.update(before_save(request, ser.validated_data, None))
            obj = ser.save(**extra)
            log_action(request.user, f"cms.{name}.create", obj)
            services.invalidate_public_cache()
            return Response(self.get_serializer(obj).data, status=status.HTTP_201_CREATED)

    class Detail(APIView):
        parser_classes = PARSERS

        def get_permissions(self):
            action = {"GET": "view", "DELETE": "delete"}.get(self.request.method, "update")
            return [IsAuthenticated(), require(f"{perm}.{action}")()]

        def _obj(self, pk):
            o = model.objects.filter(pk=pk).first()
            if not o:
                raise NotFound(f"{name.capitalize()} not found.")
            return o

        @extend_schema(tags=[tag], summary=f"Get {name}", responses=serializer)
        def get(self, request, pk):
            return Response(serializer(self._obj(pk)).data)

        @extend_schema(tags=[tag], summary=f"Edit {name}", request=serializer, responses=serializer)
        def patch(self, request, pk):
            o = self._obj(pk)
            ser = serializer(o, data=request.data, partial=True)
            ser.is_valid(raise_exception=True)
            extra = before_save(request, ser.validated_data, o) if before_save else {}
            if slug_from and ser.validated_data.get("slug") and model.objects.filter(slug=ser.validated_data["slug"]).exclude(pk=o.pk).exists():
                raise Conflict("That slug is already in use.", "slug_taken")
            ser.save(**extra)
            log_action(request.user, f"cms.{name}.update", o, fields=sorted(ser.validated_data))
            services.invalidate_public_cache()
            return Response(ser.data)

        @extend_schema(tags=[tag], summary=f"Delete {name}", responses={204: None})
        def delete(self, request, pk):
            o = self._obj(pk)
            if protect and protect(o):
                raise Conflict(protect(o), "in_use")
            log_action(request.user, f"cms.{name}.delete", o)
            o.delete()
            services.invalidate_public_cache()
            return Response(status=status.HTTP_204_NO_CONTENT)

    ListCreate.__name__ = f"{name.title().replace(' ', '')}ListCreate"
    Detail.__name__ = f"{name.title().replace(' ', '')}Detail"
    return ListCreate, Detail


def _page_save(request, data, obj):
    extra = {"updated_by": request.user}
    if obj is not None and ("body" in data or "title" in data):
        extra["version"] = obj.version + 1                  # legal pages: consent records reference the version
    return extra


def _post_save(request, data, obj):
    extra = {}
    if obj is None:
        extra["author"] = request.user
    st = data.get("status", obj.status if obj else "draft")
    if st == "published" and not data.get("published_at") and not (obj and obj.published_at):
        extra["published_at"] = timezone.now()
    return extra


BannerList, BannerDetail = make_views("banner", Banner, BannerSerializer, "cms", "Admin: CMS")
TestimonialList, TestimonialDetail = make_views("testimonial", Testimonial, TestimonialSerializer, "cms", "Admin: CMS")
PartnerList, PartnerDetail = make_views("partner", Partner, PartnerSerializer, "cms", "Admin: CMS")
SectionList, SectionDetail = make_views("featured section", FeaturedSection, FeaturedSectionSerializer, "cms", "Admin: CMS")
PageList, PageDetail = make_views("page", StaticPage, StaticPageSerializer, "cms", "Admin: CMS", slug_from="title", before_save=_page_save)
FAQList, FAQDetail = make_views("faq", SiteFAQ, FAQSerializer, "faq", "Admin: CMS")
PostList, PostDetail = make_views("post", BlogPost, BlogPostSerializer, "blog", "Admin: blog", slug_from="title", before_save=_post_save)
BlogCatList, BlogCatDetail = make_views("blog category", BlogCategory, BlogCategorySerializer, "blog", "Admin: blog", slug_from="name", pagination=False)


class MenuAdminView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("cms.view" if self.request.method == "GET" else "cms.update")()]

    @extend_schema(tags=["Admin: CMS"], summary="Both menus", responses=Obj("Menus"))
    def get(self, request):
        return Response({m.location: MenuSerializer(m).data for m in Menu.objects.all()})

    @extend_schema(tags=["Admin: CMS"], summary="Create/replace one menu: {location: header|footer, items:[{label,url,children}], footer_text, social_links}", request=MenuSerializer, responses=MenuSerializer)
    def put(self, request):
        loc = request.data.get("location")
        if loc not in ("header", "footer"):
            raise ServiceError("location must be header or footer.", "validation_error", 400)
        m = Menu.objects.filter(location=loc).first()
        ser = MenuSerializer(m, data=request.data, partial=m is not None)
        ser.is_valid(raise_exception=True)
        m = ser.save()
        log_action(request.user, "cms.menu.update", m, location=loc)
        return Response(MenuSerializer(m).data)


class ContactInboxView(generics.ListAPIView):
    serializer_class = ContactSerializer

    def get_permissions(self):
        return [IsAuthenticated(), require("cms.view")()]

    def get_queryset(self):
        qs = ContactSubmission.objects.all().order_by("-created_at")
        p = self.request.query_params
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("q"):
            qs = qs.filter(Q(email__icontains=p["q"]) | Q(subject__icontains=p["q"]) | Q(name__icontains=p["q"]))
        return qs

    @extend_schema(tags=["Admin: CMS"], summary="Contact submissions", parameters=[OpenApiParameter("status", str), OpenApiParameter("q", str)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)


class ContactDetailView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("cms.view" if self.request.method == "GET" else "cms.update")()]

    def _get(self, pk):
        c = ContactSubmission.objects.filter(pk=pk).first()
        if not c:
            raise NotFound("Submission not found.")
        return c

    @extend_schema(tags=["Admin: CMS"], responses=ContactSerializer)
    def get(self, request, pk):
        return Response(ContactSerializer(self._get(pk)).data)

    @extend_schema(tags=["Admin: CMS"], summary="Set status new|handled|spam", request=Obj("StatusIn"), responses=ContactSerializer)
    def patch(self, request, pk):
        return Response(ContactSerializer(services.set_contact_status(request.user, self._get(pk), request.data.get("status", ""))).data)


class SubscribersView(generics.ListAPIView):
    serializer_class = SubscriberSerializer

    def get_permissions(self):
        return [IsAuthenticated(), require("cms.view")()]

    def get_queryset(self):
        qs = NewsletterSubscriber.objects.all().order_by("-created_at")
        s = self.request.query_params.get("status")
        if s == "confirmed":
            qs = qs.filter(confirmed_at__isnull=False, unsubscribed_at__isnull=True)
        elif s == "pending":
            qs = qs.filter(confirmed_at__isnull=True, unsubscribed_at__isnull=True)
        elif s == "unsubscribed":
            qs = qs.filter(unsubscribed_at__isnull=False)
        return qs

    @extend_schema(tags=["Admin: CMS"], summary="Newsletter subscribers", parameters=[OpenApiParameter("status", str)])
    def get(self, request, *a, **kw):
        return super().get(request, *a, **kw)


class SubscribersExportView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("cms.view")()]

    @extend_schema(tags=["Admin: CMS"], summary="Export confirmed subscribers (fmt=csv|xlsx)", parameters=[OpenApiParameter("fmt", str)], responses={200: bytes})
    def get(self, request):
        fmt = request.query_params.get("fmt", "csv")
        if fmt not in ("csv", "xlsx"):
            raise ServiceError("fmt must be csv or xlsx.", "validation_error", 400)
        rows = [[s.email, s.confirmed_at.date().isoformat()] for s in NewsletterSubscriber.objects.filter(confirmed_at__isnull=False, unsubscribed_at__isnull=True).order_by("email")]
        log_action(request.user, "cms.subscribers.export", None, count=len(rows))
        return export_response(fmt, ["Email", "Confirmed on"], rows, "subscribers", "Subscribers")
