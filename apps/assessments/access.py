from apps.catalog.models import Course, CourseStaff
from apps.rbac.services import user_has_perm


def can_author(user, course: Course) -> bool:
    """May create/edit quizzes, assignments and questions for the course."""
    if course.teacher_id == user.pk:
        return True
    if CourseStaff.objects.filter(course=course, user=user, can_edit_content=True).exists():
        return True
    return user_has_perm(user, "course.update")


def can_grade(user, course: Course) -> bool:
    if course.teacher_id == user.pk:
        return True
    if CourseStaff.objects.filter(course=course, user=user, can_grade=True).exists():
        return True
    return user_has_perm(user, "grade.update")
