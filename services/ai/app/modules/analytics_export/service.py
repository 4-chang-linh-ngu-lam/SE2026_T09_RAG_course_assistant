from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

MIN_STUDENTS = 5


@dataclass(frozen=True)
class TopicParticipation:
    school_id: UUID
    class_id: UUID
    student_id: UUID
    topic_id: UUID


@dataclass(frozen=True)
class TopicCount:
    topic_id: UUID
    students: int


def summarize_topics(
    rows: Iterable[TopicParticipation], *, class_id: UUID, school_id: UUID
) -> tuple[TopicCount, ...]:
    """Aggregate structured topic IDs from a single class release with O6 k-anonymity."""
    topics_by_student: dict[UUID, set[UUID]] = defaultdict(set)
    students_by_topic: dict[UUID, set[UUID]] = defaultdict(set)
    for row in rows:
        if (row.class_id, row.school_id) != (class_id, school_id):
            raise ValueError("Participation outside the requested school/class")
        topics_by_student[row.student_id].add(row.topic_id)
        students_by_topic[row.topic_id].add(row.student_id)

    if len(topics_by_student) < MIN_STUDENTS:
        return ()

    # Iteratively suppress small topics and any remaining topic whose non-suppressed
    # complement drops below MIN_STUDENTS (protects against differencing overlap cells).
    suppressed: set[UUID] = {
        topic for topic, students in students_by_topic.items() if len(students) < MIN_STUDENTS
    }
    changed = True
    while changed:
        changed = False
        for topic, students in students_by_topic.items():
            if topic in suppressed:
                continue
            clean_count = sum(
                1 for sid in students if not (topics_by_student[sid] & suppressed)
            )
            if clean_count < MIN_STUDENTS:
                suppressed.add(topic)
                changed = True

    return tuple(
        TopicCount(topic, len(students))
        for topic, students in sorted(students_by_topic.items())
        if topic not in suppressed
    )
