from uuid import UUID

from notification_service.contracts import EventEnvelope
from notification_service.resolver import ResolvedNotification

_TEMPLATES = {
    "CLASS_ENROLLMENT_CHANGED": (
        "Danh sách lớp đã thay đổi",
        "Thông tin thành viên lớp đã được cập nhật.",
    ),
    "CLASS_ENROLLMENT_MODE_CHANGED": (
        "Cách ghi danh đã thay đổi",
        "Thông tin ghi danh lớp đã được cập nhật.",
    ),
    "CLASS_TEACHERS_CHANGED": (
        "Giáo viên lớp đã thay đổi",
        "Thông tin giáo viên phụ trách lớp đã được cập nhật.",
    ),
    "CLASS_STATUS_CHANGED": ("Trạng thái lớp đã thay đổi", "Trạng thái lớp học đã được cập nhật."),
    "CLASS_STUDENT_TRANSFERRED": (
        "Thông tin lớp học đã thay đổi",
        "Thông tin lớp học của bạn đã được cập nhật.",
    ),
    "HOMEROOM_STUDENT_TRANSFERRED": (
        "Thông tin lớp hành chính đã thay đổi",
        "Thông tin lớp hành chính của bạn đã được cập nhật.",
    ),
    "SOCIAL_POST_CREATED": ("Bài viết mới", "Lớp học có một bài viết mới."),
    "SOCIAL_COMMENT_CREATED": ("Bình luận mới", "Bài viết của bạn có một bình luận mới."),
    "CALENDAR_DEADLINE_CHANGED": (
        "Lịch lớp đã cập nhật",
        "Một mốc thời gian trong lớp đã thay đổi.",
    ),
    "learning.assignment_published": ("Bài tập mới", "Giáo viên đã giao một bài tập mới."),
    "learning.assignment_due_soon": ("Bài tập sắp đến hạn", "Một bài tập của bạn sắp đến hạn."),
    "learning.submission_received": ("Bài nộp mới", "Lớp có bài nộp cần được xem xét."),
    "learning.grade_published": ("Kết quả đã sẵn sàng", "Kết quả học tập của bạn đã được công bố."),
    "learning.grade_updated": ("Kết quả đã cập nhật", "Kết quả học tập của bạn đã được cập nhật."),
}


def render_notification(event: EventEnvelope, resolved: ResolvedNotification) -> dict:
    title, body = _TEMPLATES[event.event_type]
    resource_type, resource_id = resolved.resource_type, resolved.resource_id
    if resource_type not in {"classroom", "homeroom", "post", "calendar", "assignment"}:
        resource_type, resource_id = None, None
    if resource_id is not None and not isinstance(resource_id, UUID):
        resource_id = None
    return {
        "event_type": event.event_type,
        "title": title,
        "body": body,
        "resource_type": resource_type,
        "resource_id": resource_id,
    }
