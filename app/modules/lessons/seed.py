"""Demo library: two sections and four lessons. The YouTube links are public wrestling
technique videos (checked to exist through YouTube's oEmbed on 2026-12-14); the Google
Drive one is only an example of the form, taken off, because a club's Drive files are
its own."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.lessons.links import parse_link
from app.modules.lessons.models import Lesson, LessonSection

SECTIONS = ("Проходи в ноги", "Захист від проходів")
# title, link, section index, level, active
DEMO = (
    (
        "Проходи: контроль ніг і базова вправа",
        "https://www.youtube.com/watch?v=8MQWWOInuRk",
        0,
        "beginner",
        True,
    ),
    (
        "Прохід зі спини",
        "https://youtu.be/XFsOEwZVQ5k",
        0,
        "advanced",
        True,
    ),
    (
        "Захист від проходу в дві ноги",
        "https://www.youtube.com/watch?v=d3xFf_QmjxA",
        1,
        None,
        True,
    ),
    (
        "Приклад: відео з Google Drive (замініть своїм)",
        "https://drive.google.com/file/d/DEMO-replace-with-your-own-file/view?usp=sharing",
        1,
        None,
        False,
    ),
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    if db.scalar(select(Lesson.id).where(Lesson.club_id == ctx.club_id).limit(1)):
        return
    sections = []
    for i, name in enumerate(SECTIONS):
        section = LessonSection(club_id=ctx.club_id, name=name, sort_order=(i + 1) * 10)
        db.add(section)
        sections.append(section)
    db.flush()
    for i, (title, url, section, level, active) in enumerate(DEMO):
        link = parse_link(url)
        db.add(
            Lesson(
                club_id=ctx.club_id,
                title=title,
                url=link.url,
                provider=link.provider,
                ref=link.ref,
                section_id=sections[section].id,
                level=level,
                sort_order=(i + 1) * 10,
                audience="all",
                is_active=active,
            )
        )
