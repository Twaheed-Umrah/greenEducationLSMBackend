from django.contrib import admin

from apps.common.admin import auto_register

from .models import (
    Bundle,
    BundleCourse,
    Category,
    CompletionSurvey,
    Course,
    CourseFAQ,
    CourseStaff,
    CourseVersion,
    Lesson,
    LessonResource,
    RegionalPrice,
    Review,
    Section,
    Subtitle,
    Tag,
    Wishlist,
)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "slug", "parent", "position", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "slug")


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "teacher", "category", "status", "price", "enrolled_count", "is_featured")
    list_filter = ("status", "level", "is_featured", "is_trending")
    search_fields = ("title", "slug", "teacher__email", "teacher__name")


@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    list_display = ("id", "course", "title", "position", "is_active")
    list_filter = ("is_active",)
    search_fields = ("title", "course__title")


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    list_display = ("id", "section", "title", "type", "position", "is_preview", "is_active")
    list_filter = ("type", "is_preview", "is_active")
    search_fields = ("title", "section__title", "section__course__title")


auto_register(
    Tag,
    CourseVersion,
    CourseFAQ,
    CourseStaff,
    RegionalPrice,
    LessonResource,
    Subtitle,
    Review,
    CompletionSurvey,
    Wishlist,
    Bundle,
    BundleCourse,
)
