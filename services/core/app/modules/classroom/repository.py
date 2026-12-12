from uuid import UUID

from sqlalchemy import exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.classroom.models import (
    AcademicYear,
    ClassMembership,
    ClassStatus,
    Course,
    EnrollmentMode,
    HomeroomClass,
    HomeroomRoster,
    MembershipStatus,
    School,
    Semester,
    SubjectClass,
    TeachingAssignment,
    TeachingRole,
)


class ClassroomRepository:
    def __init__(self, session: Session):
        self.session = session

    def ensure_school(self, school_id: UUID) -> None:
        # Identity school IDs are preassigned; this creates only their Classroom-owned row.
        self.session.execute(
            insert(School).values(id=school_id).on_conflict_do_nothing(index_elements=[School.id])
        )

    def ensure_academic_year(self, school_id: UUID, label: str) -> AcademicYear:
        self.session.execute(
            insert(AcademicYear)
            .values(school_id=school_id, label=label)
            .on_conflict_do_nothing(index_elements=[AcademicYear.school_id, AcademicYear.label])
        )
        return self.session.scalar(
            select(AcademicYear).where(
                AcademicYear.school_id == school_id, AcademicYear.label == label
            )
        )

    def ensure_semester(self, academic_year_id: UUID, name: str) -> Semester:
        self.session.execute(
            insert(Semester)
            .values(academic_year_id=academic_year_id, name=name)
            .on_conflict_do_nothing(index_elements=[Semester.academic_year_id, Semester.name])
        )
        return self.session.scalar(
            select(Semester).where(
                Semester.academic_year_id == academic_year_id, Semester.name == name
            )
        )

    def get_course(self, course_id: UUID) -> Course | None:
        return self.session.get(Course, course_id)

    def get_course_by_code(self, school_id: UUID, code: str) -> Course | None:
        return self.session.scalar(
            select(Course).where(Course.school_id == school_id, Course.code == code)
        )

    def list_courses(self, school_id: UUID) -> list[Course]:
        return list(
            self.session.scalars(
                select(Course).where(Course.school_id == school_id).order_by(Course.code, Course.id)
            )
        )

    def list_academic_years(self, school_id: UUID) -> list[AcademicYear]:
        return list(
            self.session.scalars(
                select(AcademicYear)
                .where(AcademicYear.school_id == school_id)
                .order_by(AcademicYear.label, AcademicYear.id)
            )
        )

    def list_semesters(self, school_id: UUID) -> list[Semester]:
        return list(
            self.session.scalars(
                select(Semester)
                .join(AcademicYear, AcademicYear.id == Semester.academic_year_id)
                .where(AcademicYear.school_id == school_id)
                .order_by(AcademicYear.label, Semester.name, Semester.id)
            )
        )

    def list_homerooms(self, school_id: UUID) -> list[HomeroomClass]:
        return list(
            self.session.scalars(
                select(HomeroomClass)
                .where(HomeroomClass.school_id == school_id)
                .order_by(
                    HomeroomClass.academic_year_id,
                    HomeroomClass.grade_level,
                    HomeroomClass.name,
                    HomeroomClass.id,
                )
            )
        )

    def active_roster_counts(self, homeroom_ids: list[UUID]) -> dict[UUID, int]:
        if not homeroom_ids:
            return {}
        rows = self.session.execute(
            select(HomeroomRoster.homeroom_class_id, func.count(HomeroomRoster.id))
            .where(
                HomeroomRoster.homeroom_class_id.in_(homeroom_ids),
                HomeroomRoster.ended_at.is_(None),
            )
            .group_by(HomeroomRoster.homeroom_class_id)
        )
        return {homeroom_id: count for homeroom_id, count in rows}

    def get_homeroom(self, homeroom_id: UUID, *, for_update: bool = False) -> HomeroomClass | None:
        query = select(HomeroomClass).where(HomeroomClass.id == homeroom_id)
        if for_update:
            query = query.with_for_update()
        return self.session.scalar(query)

    def get_homeroom_by_name(
        self, school_id: UUID, academic_year_id: UUID, name: str
    ) -> HomeroomClass | None:
        return self.session.scalar(
            select(HomeroomClass).where(
                HomeroomClass.school_id == school_id,
                HomeroomClass.academic_year_id == academic_year_id,
                HomeroomClass.name == name,
            )
        )

    def active_roster(self, homeroom_id: UUID) -> list[HomeroomRoster]:
        return list(
            self.session.scalars(
                select(HomeroomRoster)
                .where(
                    HomeroomRoster.homeroom_class_id == homeroom_id,
                    HomeroomRoster.ended_at.is_(None),
                )
                .order_by(HomeroomRoster.student_id, HomeroomRoster.id)
            )
        )

    def auto_classes_for_homeroom(self, homeroom_id: UUID) -> list[SubjectClass]:
        return list(
            self.session.scalars(
                select(SubjectClass)
                .where(
                    SubjectClass.homeroom_class_id == homeroom_id,
                    SubjectClass.enrollment_mode == EnrollmentMode.AUTO,
                    SubjectClass.status == ClassStatus.ACTIVE,
                )
                .order_by(SubjectClass.id)
                .with_for_update()
            )
        )

    def get_class(
        self, class_id: UUID, *, for_update: bool = False, for_share: bool = False
    ) -> SubjectClass | None:
        query = select(SubjectClass).where(SubjectClass.id == class_id)
        if for_share:
            # FOR SHARE serializes with Classroom's own FOR UPDATE mutations
            # without blocking other readers.
            query = query.with_for_update(read=True)
        elif for_update:
            query = query.with_for_update()
        return self.session.scalar(query)

    def list_classes(
        self, school_id: UUID, user_id: UUID, *, is_admin: bool, limit: int, cursor: UUID | None
    ) -> list[SubjectClass]:
        query = select(SubjectClass).where(SubjectClass.school_id == school_id)
        if not is_admin:
            enrolled = exists(
                select(ClassMembership.id)
                .where(
                    ClassMembership.class_id == SubjectClass.id,
                    ClassMembership.student_id == user_id,
                    ClassMembership.status == MembershipStatus.ACTIVE,
                )
                .order_by(ClassMembership.student_id, ClassMembership.id)
            )
            assigned = exists(
                select(TeachingAssignment.id).where(
                    TeachingAssignment.class_id == SubjectClass.id,
                    TeachingAssignment.lecturer_id == user_id,
                    TeachingAssignment.ended_at.is_(None),
                )
            )
            query = query.where(or_(enrolled, assigned))
        if cursor is not None:
            query = query.where(SubjectClass.id > cursor)
        return list(self.session.scalars(query.order_by(SubjectClass.id).limit(limit + 1)))

    def school_class_ids(self, school_id: UUID) -> list[UUID]:
        return list(
            self.session.scalars(
                select(SubjectClass.id)
                .where(SubjectClass.school_id == school_id)
                .order_by(SubjectClass.id)
            )
        )

    def display_summaries(self, class_ids: list[UUID]):
        counts = dict(
            self.session.execute(
                select(ClassMembership.class_id, func.count(ClassMembership.id))
                .where(
                    ClassMembership.class_id.in_(class_ids),
                    ClassMembership.status == MembershipStatus.ACTIVE,
                )
                .group_by(ClassMembership.class_id)
            ).all()
        )
        primary = dict(
            self.session.execute(
                select(TeachingAssignment.class_id, TeachingAssignment.lecturer_id).where(
                    TeachingAssignment.class_id.in_(class_ids),
                    TeachingAssignment.role == TeachingRole.PRIMARY,
                    TeachingAssignment.ended_at.is_(None),
                )
            ).all()
        )
        return counts, primary

    def active_student_class_ids(self, class_ids: list[UUID], student_id: UUID):
        return set(
            self.session.scalars(
                select(ClassMembership.class_id).where(
                    ClassMembership.class_id.in_(class_ids),
                    ClassMembership.student_id == student_id,
                    ClassMembership.status == MembershipStatus.ACTIVE,
                )
            )
        )

    def active_memberships(self, class_id: UUID) -> list[ClassMembership]:
        return list(
            self.session.scalars(
                select(ClassMembership)
                .where(
                    ClassMembership.class_id == class_id,
                    ClassMembership.status == MembershipStatus.ACTIVE,
                )
                .order_by(ClassMembership.student_id, ClassMembership.id)
            )
        )

    def active_membership(self, class_id: UUID, student_id: UUID) -> ClassMembership | None:
        return self.session.scalar(
            select(ClassMembership).where(
                ClassMembership.class_id == class_id,
                ClassMembership.student_id == student_id,
                ClassMembership.status == MembershipStatus.ACTIVE,
            )
        )

    def has_membership_history(self, class_id: UUID, student_id: UUID) -> bool:
        return (
            self.session.scalar(
                select(ClassMembership.id)
                .where(
                    ClassMembership.class_id == class_id,
                    ClassMembership.student_id == student_id,
                )
                .limit(1)
            )
            is not None
        )

    def active_teachers(self, class_id: UUID) -> list[TeachingAssignment]:
        return list(
            self.session.scalars(
                select(TeachingAssignment).where(
                    TeachingAssignment.class_id == class_id,
                    TeachingAssignment.ended_at.is_(None),
                )
            )
        )

    def active_teacher(self, class_id: UUID, lecturer_id: UUID) -> TeachingAssignment | None:
        return self.session.scalar(
            select(TeachingAssignment).where(
                TeachingAssignment.class_id == class_id,
                TeachingAssignment.lecturer_id == lecturer_id,
                TeachingAssignment.ended_at.is_(None),
            )
        )

    def active_teacher_roles(
        self, class_ids: list[UUID], lecturer_id: UUID
    ) -> dict[UUID, TeachingRole]:
        if not class_ids:
            return {}
        rows = self.session.execute(
            select(TeachingAssignment.class_id, TeachingAssignment.role).where(
                TeachingAssignment.class_id.in_(class_ids),
                TeachingAssignment.lecturer_id == lecturer_id,
                TeachingAssignment.ended_at.is_(None),
            )
        )
        return {class_id: role for class_id, role in rows}

    def add(self, row):
        self.session.add(row)
        self.session.flush()
        return row
