from django.urls import path

from . import views as v

urlpatterns = [
    path("certificates/", v.MyCertificatesView.as_view()),
    path("certificates/<int:pk>/linkedin/", v.CertificateLinkedInView.as_view()),
    path("certificates/verify/<str:code>/", v.VerifyCertificateView.as_view()),
    path("teacher/certificates/", v.TeacherCertificatesView.as_view()),
    path("admin/certificates/", v.AdminCertificateListView.as_view()),
    path("admin/certificates/issue/", v.AdminCertificateIssueView.as_view()),
    path("admin/certificates/bulk-issue/", v.AdminCertificateBulkIssueView.as_view()),
    path("admin/certificates/<int:pk>/revoke/", v.AdminCertificateRevokeView.as_view()),
    path("admin/certificates/<int:pk>/reissue/", v.AdminCertificateReissueView.as_view()),
    path("admin/certificate-templates/", v.AdminTemplateListCreateView.as_view()),
    path("admin/certificate-templates/<int:pk>/", v.AdminTemplateDetailView.as_view()),
]
