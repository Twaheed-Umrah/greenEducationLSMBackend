from django.contrib import admin

from apps.common.admin import auto_register

from .models import (
    Assignment,
    AssignmentAttachment,
    AssignmentExtension,
    Attempt,
    AttemptAnswer,
    AttemptQuestion,
    GradeHistory,
    Question,
    QuestionOption,
    Quiz,
    QuizQuestion,
    QuizRule,
    RubricCriterion,
    RubricScore,
    Submission,
    SubmissionComment,
    SubmissionFile,
)


@admin.register(Quiz)
class QuizAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "course", "kind", "pass_percent", "is_published", "created_at")
    list_filter = ("kind", "is_published")
    search_fields = ("title", "course__title")


@admin.register(Assignment)
class AssignmentAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "course", "total_marks", "due_at", "is_published", "created_at")
    list_filter = ("is_published", "late_policy")
    search_fields = ("title", "course__title")


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("id", "assignment", "user", "attempt_no", "status", "marks", "is_late", "submitted_at")
    list_filter = ("status", "is_late")
    search_fields = ("assignment__title", "user__email", "user__name")


auto_register(
    Question,
    QuestionOption,
    QuizQuestion,
    QuizRule,
    Attempt,
    AttemptQuestion,
    AttemptAnswer,
    AssignmentAttachment,
    RubricCriterion,
    AssignmentExtension,
    SubmissionFile,
    RubricScore,
    SubmissionComment,
    GradeHistory,
)
