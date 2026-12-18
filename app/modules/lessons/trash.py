"""What the lessons module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.purge import purge_kind
from app.core.trash import TrashKind, join, restore_row
from app.modules.lessons.models import Lesson, LessonSection


def _live_section(session: Session, lesson: Lesson) -> LessonSection | None:
    section = session.get(LessonSection, lesson.section_id) if lesson.section_id else None
    if section is None or section.deleted_at is not None or section.club_id != lesson.club_id:
        return None
    return section


def _lesson(session: Session, lesson: Lesson) -> str:
    section = _live_section(session, lesson)
    return join(lesson.title, section.name if section is not None else "")


def _section(session: Session, section: LessonSection) -> str:
    return section.name


def _restore_lesson(session: Session, ctx: ClubContext, lesson: Lesson) -> None:
    """A lesson comes back into its section, or without one when the section is deleted:
    a live lesson never points to a section that is not there (the rule of
    ``LessonService.remove_section``)."""
    if lesson.section_id and _live_section(session, lesson) is None:
        lesson.section_id = None
    restore_row(session, ctx, lesson)


def _restore_section(session: Session, ctx: ClubContext, section: LessonSection) -> None:
    """One live section of a name: the rule of ``LessonService.add_section``, which the
    database does not keep by itself (no unique index, the names are compared without
    regard to case). The section comes back empty: deleting it took its lessons out."""
    name = section.name.casefold()
    live = session.scalars(
        select(LessonSection.name).where(
            LessonSection.club_id == ctx.club_id, LessonSection.deleted_at.is_(None)
        )
    )
    if any(other.casefold() == name for other in live):
        raise ValidationFailed({"name": "lessons.error.section_taken"})
    restore_row(session, ctx, section)


KINDS = [
    # A lesson outlives its section (it stays in the library without one), so the section
    # is not a parent.
    TrashKind(
        "lesson",
        Lesson,
        "lessons.trash.lesson",
        _lesson,
        restore=_restore_lesson,
        # Who has watched it goes with it.
        purge=purge_kind("lesson_view"),
        order=90,
    ),
    TrashKind(
        "lesson_section",
        LessonSection,
        "lessons.trash.section",
        _section,
        restore=_restore_section,
        purge=purge_kind(),
        order=92,
    ),
]
