from django.urls import path

from . import views_admin as A
from . import views_public as P
from . import views_teacher as T
from .media import SecureMediaView

urlpatterns = [
    # public
    path("courses/", P.CourseListView.as_view()),
    path("courses/collections/<str:name>/", P.CourseCollectionView.as_view()),
    path("courses/suggest/", P.CourseSuggestView.as_view()),
    path("courses/compare/", P.CourseCompareView.as_view()),
    path("courses/<slug:slug>/", P.CourseDetailView.as_view()),
    path("courses/<slug:slug>/preview/<int:lesson_id>/", P.FreePreviewLessonView.as_view()),
    path("courses/<slug:slug>/reviews/", P.CourseReviewsView.as_view()),
    path("courses/<slug:slug>/my-review/", P.MyReviewView.as_view()),
    path("categories/", P.CategoryTreeView.as_view()),
    path("bundles/", P.BundleListView.as_view()),
    path("bundles/<slug:slug>/", P.BundleDetailView.as_view()),
    path("wishlist/", P.WishlistView.as_view()),
    path("wishlist/<int:course_id>/", P.WishlistToggleView.as_view()),
    path("media/secure/<str:token>/", SecureMediaView.as_view()),
    # teacher
    path("teacher/courses/", T.TeacherCourseListCreateView.as_view()),
    path("teacher/courses/<int:pk>/", T.TeacherCourseDetailView.as_view()),
    path("teacher/courses/<int:pk>/actions/<str:action>/", T.TeacherCourseActionView.as_view()),
    path("teacher/courses/<int:pk>/media/", T.TeacherCourseMediaView.as_view()),
    path("teacher/courses/<int:pk>/versions/", T.TeacherCourseVersionsView.as_view()),
    path("teacher/courses/<int:course_id>/sections/", T.TeacherSectionListCreateView.as_view()),
    path("teacher/courses/<int:course_id>/sections/reorder/", T.TeacherSectionReorderView.as_view()),
    path("teacher/courses/<int:course_id>/faqs/", T.TeacherFAQView.as_view()),
    path("teacher/courses/<int:course_id>/regional-prices/", T.TeacherRegionalPriceView.as_view()),
    path("teacher/courses/<int:course_id>/regional-prices/<str:country>/", T.TeacherRegionalPriceDeleteView.as_view()),
    path("teacher/courses/<int:course_id>/staff/", T.TeacherCourseStaffView.as_view()),
    path("teacher/courses/<int:course_id>/staff/<int:pk>/", T.TeacherCourseStaffDeleteView.as_view()),
    path("teacher/faqs/<int:pk>/", T.TeacherFAQDetailView.as_view()),
    path("teacher/sections/<int:pk>/", T.TeacherSectionDetailView.as_view()),
    path("teacher/sections/<int:section_id>/lessons/", T.TeacherSectionLessonsView.as_view()),
    path("teacher/sections/<int:section_id>/lessons/reorder/", T.TeacherLessonReorderView.as_view()),
    path("teacher/lessons/", T.TeacherLessonCreateView.as_view()),
    path("teacher/lessons/<int:pk>/", T.TeacherLessonDetailView.as_view()),
    path("teacher/lessons/<int:pk>/move/", T.TeacherLessonMoveView.as_view()),
    path("teacher/lessons/<int:pk>/upload/", T.TeacherLessonUploadView.as_view()),
    path("teacher/lessons/<int:pk>/resources/<int:resource_id>/", T.TeacherLessonResourceDeleteView.as_view()),
    path("teacher/reviews/", T.TeacherReviewListView.as_view()),
    path("teacher/reviews/<int:pk>/reply/", T.TeacherReviewReplyView.as_view()),
    # admin
    path("admin/courses/", A.AdminCourseListView.as_view()),
    path("admin/courses/create/", A.AdminCourseCreateView.as_view()),
    path("admin/courses/<int:pk>/", A.AdminCourseDetailView.as_view()),
    path("admin/courses/<int:pk>/review/", A.AdminCourseReviewView.as_view()),
    path("admin/courses/<int:pk>/flags/", A.AdminCourseFlagsView.as_view()),
    path("admin/courses/<int:pk>/actions/<str:action>/", A.AdminCourseActionView.as_view()),
    path("admin/categories/", A.AdminCategoryListCreateView.as_view()),
    path("admin/categories/<int:pk>/", A.AdminCategoryDetailView.as_view()),
    path("admin/tags/", A.AdminTagListCreateView.as_view()),
    path("admin/tags/<int:pk>/", A.AdminTagDeleteView.as_view()),
    path("admin/bundles/", A.AdminBundleListCreateView.as_view()),
    path("admin/bundles/<int:pk>/", A.AdminBundleDetailView.as_view()),
    path("admin/reviews/", A.AdminReviewListView.as_view()),
    path("admin/reviews/<int:pk>/moderate/", A.AdminReviewModerateView.as_view()),
]
