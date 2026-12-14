"""Video lessons: who may read and change the library, whom a lesson is for, and what a
cabinet sees.

The staff: ``lesson`` read shows the whole library (it is the club's teaching material,
not data about people); write adds and changes lessons addressed to the member clubs and
the training groups the coach works with. Lessons for everybody are the administrator's.

The cabinets: an account sees the active lessons addressed to its athlete (everybody,
the athlete's member club, the athlete's training groups today) and may mark one as
watched. The caller checks the ownership through the portal.

The audiences follow the announcements of the messages module (all / club / group); the
approach is repeated here rather than imported, the lessons do not depend on messages.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete, Discipline
from app.modules.athletes.service import MemberClubService
from app.modules.lessons.links import LinkRefused, parse_link
from app.modules.lessons.models import Lesson, LessonSection, LessonView

MODULE = "lessons"
LESSON = "lesson"  # the permission resource
PORTAL = "portal"  # the module that owns the cabinets
GROUPS = "groups"  # training groups; used only while that module is on
GROUP_RESOURCE = "training.group"
ALL, CLUB, GROUP = "all", "club", "group"
LEVELS = ("beginner", "advanced", "competitor")
TITLE_MAX = 160
DESCRIPTION_MAX = 1000
SECTION_MAX = 80
DURATION_MAX = 600  # minutes
BULK_MAX = 200  # lines in one bulk add
LIBRARY_MAX = 1000
CARD_COUNT = 3


class _LessonRepo(TenantRepository[Lesson]):
    model = Lesson


class _SectionRepo(TenantRepository[LessonSection]):
    model = LessonSection


@dataclass(frozen=True)
class LibraryRow:
    lesson: Lesson
    audience: str  # in words: everybody, a member club or a group with its name
    watched: int  # athletes whose cabinet marked it as watched
    can_manage: bool


@dataclass
class BulkLine:
    line: int
    title: str
    url: str
    section: str
    new_section: bool = False
    error: str | None = None


@dataclass
class BulkResult:
    rows: list[BulkLine] = field(default_factory=list)
    created: int = 0

    @property
    def good(self) -> list[BulkLine]:
        return [r for r in self.rows if r.error is None]

    @property
    def refused(self) -> list[BulkLine]:
        return [r for r in self.rows if r.error is not None]


def _words(raw: Any) -> str:
    return " ".join(str(raw or "").split())


def _text(raw: Any) -> str:
    return str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _int(raw: Any) -> int | None:
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return -1  # reported as wrong by the caller


def groups_on(session: Session, club_id: str) -> bool:
    """Training groups exist for the club: a lesson for a group reaches its athletes."""
    return GROUPS in registry and ModuleAccess(session, club_id).is_enabled(GROUPS)


def cabinets_on(session: Session, club_id: str) -> bool:
    """The personal cabinets are open (the cabinet side lives inside them)."""
    return PORTAL in registry and ModuleAccess(session, club_id).is_enabled(PORTAL, Role.ATHLETE)


class LessonService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)
        self.lessons = _LessonRepo(session, ctx)
        self.sections = _SectionRepo(session, ctx)

    def can_write(self) -> bool:
        return self.perms.can(f"{LESSON}.update")

    # ---- whom a lesson is for -------------------------------------------------------------

    def audience_choices(self) -> list[tuple[str, str, list[tuple[str, str]]]]:
        """(kind, label key, [(id, name)]) the actor may address; "all" has no ids and is
        the administrator's. Training groups are offered while the groups module is on
        for the club and the actor may see the groups."""
        out: list[tuple[str, str, list[tuple[str, str]]]] = []
        if self.ctx.actor.is_admin:
            out.append((ALL, "lessons.audience.all", []))
        clubs = [(c.id, c.label) for c in MemberClubService(self.session, self.ctx).visible()]
        if clubs:
            out.append((CLUB, "lessons.audience.club", clubs))
        role = self.ctx.actor.role
        if (
            groups_on(self.session, self.ctx.club_id)
            and ModuleAccess(self.session, self.ctx.club_id).is_enabled(GROUPS, role)
            and self.perms.can_read(GROUP_RESOURCE)
        ):
            from app.modules.groups.service import group_service

            groups = [(g.id, g.name) for g in group_service(self.session, self.ctx).groups()]
            if groups:
                out.append((GROUP, "lessons.audience.group", groups))
        return out

    def _allowed_targets(self) -> set[tuple[str, str]]:
        return {
            (kind, option_id)
            for kind, _label, options in self.audience_choices()
            for option_id in ([o[0] for o in options] or [""])
        }

    def may_manage(self, lesson: Lesson, allowed: set[tuple[str, str]] | None = None) -> bool:
        """The actor may change this lesson: write, and the lesson is addressed to an
        audience the actor may address (the administrator: any)."""
        if not self.can_write():
            return False
        if self.ctx.actor.is_admin:
            return True
        targets = allowed if allowed is not None else self._allowed_targets()
        return (lesson.audience, lesson.audience_id or "") in targets

    def audience_name(self, lesson: Lesson, t: Any) -> str:
        label = f"lessons.audience.{lesson.audience}"
        name = ""
        if lesson.audience == ALL:
            return str(t.gettext(label))
        if lesson.audience == CLUB:
            club = MemberClubService(self.session, self.ctx).find(lesson.audience_id or "")
            name = club.label if club is not None else ""
        elif lesson.audience == GROUP and GROUPS in registry:
            from app.modules.groups.models import TrainingGroup

            group = self.session.get(TrainingGroup, lesson.audience_id or "")
            name = group.name if group is not None and group.club_id == self.ctx.club_id else ""
        else:
            label = "lessons.audience.gone"
        return f"{t.gettext(label)}: {name}" if name else str(t.gettext(label))

    # ---- the library ----------------------------------------------------------------------

    def section_list(self, *, include_inactive: bool = False) -> list[LessonSection]:
        stmt = self.sections.query().order_by(LessonSection.sort_order, LessonSection.name)
        if not include_inactive:
            stmt = stmt.where(LessonSection.is_active.is_(True))
        return list(self.sections.list(stmt))

    def disciplines(self) -> list[Discipline]:
        return list(
            self.session.scalars(
                select(Discipline)
                .where(
                    Discipline.club_id == self.ctx.club_id,
                    Discipline.deleted_at.is_(None),
                    Discipline.is_active.is_(True),
                )
                .order_by(Discipline.sort_order, Discipline.name)
            )
        )

    def library(self, t: Any, *, q: str = "", include_inactive: bool = False) -> list[LibraryRow]:
        """Lessons of the club by section order, then their own order and title."""
        stmt = (
            self.lessons.query()
            .outerjoin(LessonSection, LessonSection.id == Lesson.section_id)
            .order_by(
                LessonSection.sort_order.is_(None),
                LessonSection.sort_order,
                Lesson.sort_order,
                Lesson.title,
            )
            .limit(LIBRARY_MAX)
        )
        if not include_inactive:
            stmt = stmt.where(Lesson.is_active.is_(True))
        rows = list(self.lessons.list(stmt))
        needle = q.strip().casefold()
        if needle:  # SQLite's lower() knows no Cyrillic: the title is matched here
            rows = [r for r in rows if needle in r.title.casefold()]
        counts = self.watched_counts([r.id for r in rows])
        allowed = self._allowed_targets()
        return [
            LibraryRow(
                r, self.audience_name(r, t), counts.get(r.id, 0), self.may_manage(r, allowed)
            )
            for r in rows
        ]

    def watched_counts(self, lesson_ids: Sequence[str]) -> dict[str, int]:
        """Lesson id -> how many athletes' cabinets marked it as watched (not who)."""
        if not lesson_ids:
            return {}
        rows = self.session.execute(
            select(LessonView.lesson_id, func.count(func.distinct(LessonView.athlete_id)))
            .join(Athlete, Athlete.id == LessonView.athlete_id)
            .where(
                LessonView.club_id == self.ctx.club_id,
                LessonView.lesson_id.in_(lesson_ids),
                Athlete.deleted_at.is_(None),
            )
            .group_by(LessonView.lesson_id)
        )
        return {lesson_id: int(n) for lesson_id, n in rows}

    def get(self, lesson_id: str) -> Lesson:
        return self.lessons.get(lesson_id)

    def managed(self, lesson_id: str) -> Lesson:
        """A lesson the actor may change (403 when it is addressed elsewhere)."""
        lesson = self.get(lesson_id)
        if not self.may_manage(lesson):
            raise PermissionDenied(f"{LESSON}.update")
        return lesson

    # ---- one lesson -----------------------------------------------------------------------

    def _target(
        self, raw: Any, errors: dict[str, str], current: Lesson | None
    ) -> tuple[str, str | None]:
        kind, _, target_id = str(raw or "").strip().partition(":")
        unchanged = current is not None and (kind, target_id) == (
            current.audience,
            current.audience_id or "",
        )
        if not unchanged and (kind, target_id) not in self._allowed_targets():
            errors["target"] = "lessons.error.target"
        return kind, target_id or None

    def _section(self, raw: Any, errors: dict[str, str]) -> str | None:
        section_id = str(raw or "").strip()
        if not section_id:
            return None
        found = self.session.scalar(self.sections.query().where(LessonSection.id == section_id))
        if found is None:
            errors["section_id"] = "lessons.error.section"
            return None
        return found.id

    def clean(self, raw: Mapping[str, Any], current: Lesson | None = None) -> dict[str, Any]:
        """The values of a lesson as they will be kept, or ValidationFailed with every
        field that is wrong."""
        errors: dict[str, str] = {}
        title = _words(raw.get("title"))
        if not title:
            errors["title"] = "lessons.error.title"
        elif len(title) > TITLE_MAX:
            errors["title"] = "lessons.error.too_long"
        description = _text(raw.get("description")) or None
        if description and len(description) > DESCRIPTION_MAX:
            errors["description"] = "lessons.error.too_long"
        link = None
        try:
            link = parse_link(raw.get("url"))
        except LinkRefused as exc:
            errors["url"] = exc.key
        level = str(raw.get("level") or "").strip() or None
        if level is not None and level not in LEVELS:
            errors["level"] = "lessons.error.level"
        duration = _int(raw.get("duration_min"))
        if duration is not None and not 1 <= duration <= DURATION_MAX:
            errors["duration_min"] = "lessons.error.duration"
        sort_order = _int(raw.get("sort_order"))
        if sort_order is not None and not 0 <= sort_order <= 100000:
            errors["sort_order"] = "lessons.error.sort_order"
        discipline_id = str(raw.get("discipline_id") or "").strip() or None
        kept = current is not None and discipline_id == current.discipline_id
        if discipline_id and not kept and discipline_id not in {d.id for d in self.disciplines()}:
            errors["discipline_id"] = "lessons.error.discipline"
        section_id = self._section(raw.get("section_id"), errors)
        audience, audience_id = self._target(raw.get("target"), errors, current)
        if errors:
            raise ValidationFailed(errors)
        assert link is not None
        return {
            "title": title,
            "description": description,
            "url": link.url,
            "provider": link.provider,
            "ref": link.ref,
            "level": level,
            "duration_min": duration,
            "sort_order": sort_order or 0,
            "discipline_id": discipline_id,
            "section_id": section_id,
            "audience": audience,
            "audience_id": audience_id,
        }

    def create(self, raw: Mapping[str, Any]) -> Lesson:
        """Add a lesson. The caller has checked the write level. Does not commit."""
        values = self.clean(raw)
        lesson = self.lessons.add(Lesson(**values, is_active=True))
        self.session.flush()
        return lesson

    def change(self, lesson: Lesson, raw: Mapping[str, Any]) -> Lesson:
        """Change a lesson the actor may manage; ``raw`` has every field. Does not commit."""
        values = self.clean(raw, lesson)
        if "is_active" in raw:
            values["is_active"] = bool(raw["is_active"])
        self.lessons.update(lesson, values)
        self.session.flush()
        return lesson

    def set_active(self, lesson: Lesson, active: bool) -> Lesson:
        self.lessons.update(lesson, {"is_active": active})
        return lesson

    def remove(self, lesson: Lesson) -> None:
        """Delete (soft) a lesson: the administrator's; the caller checks."""
        self.lessons.soft_delete(lesson)

    def values_of(self, lesson: Lesson) -> dict[str, Any]:
        """The form's values of an existing lesson."""
        return {
            "title": lesson.title,
            "description": lesson.description or "",
            "url": lesson.url,
            "level": lesson.level or "",
            "duration_min": "" if lesson.duration_min is None else str(lesson.duration_min),
            "sort_order": str(lesson.sort_order),
            "discipline_id": lesson.discipline_id or "",
            "section_id": lesson.section_id or "",
            "target": f"{lesson.audience}:{lesson.audience_id}"
            if lesson.audience_id
            else lesson.audience,
            "is_active": lesson.is_active,
        }

    # ---- sections -------------------------------------------------------------------------

    def _section_name(
        self, raw: Any, errors: dict[str, str], current: LessonSection | None = None
    ) -> str:
        name = _words(raw)
        if not name:
            errors["name"] = "lessons.error.section_name"
        elif len(name) > SECTION_MAX:
            errors["name"] = "lessons.error.too_long"
        elif any(
            s.name.casefold() == name.casefold() and (current is None or s.id != current.id)
            for s in self.section_list(include_inactive=True)
        ):
            errors["name"] = "lessons.error.section_taken"
        return name

    def add_section(self, raw_name: Any, raw_order: Any = None) -> LessonSection:
        errors: dict[str, str] = {}
        name = self._section_name(raw_name, errors)
        order = _int(raw_order)
        if order is not None and not 0 <= order <= 100000:
            errors["sort_order"] = "lessons.error.sort_order"
        if errors:
            raise ValidationFailed(errors)
        if order is None:
            last = max((s.sort_order for s in self.section_list(include_inactive=True)), default=0)
            order = last + 10
        section = self.sections.add(LessonSection(name=name, sort_order=order, is_active=True))
        self.session.flush()
        return section

    def section(self, section_id: str) -> LessonSection:
        return self.sections.get(section_id)

    def update_section(self, section: LessonSection, raw: Mapping[str, Any]) -> LessonSection:
        """Change the fields that are sent: name, sort_order, is_active."""
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}
        if "name" in raw:
            values["name"] = self._section_name(raw["name"], errors, section)
        if "sort_order" in raw:
            order = _int(raw["sort_order"])
            if order is None or not 0 <= order <= 100000:
                errors["sort_order"] = "lessons.error.sort_order"
            else:
                values["sort_order"] = order
        if "is_active" in raw:
            values["is_active"] = bool(raw["is_active"])
        if errors:
            raise ValidationFailed(errors)
        self.sections.update(section, values)
        return section

    def remove_section(self, section: LessonSection) -> None:
        """Delete (soft) a section, the administrator's; its lessons stay without one."""
        self.session.execute(
            update(Lesson)
            .where(Lesson.club_id == self.ctx.club_id, Lesson.section_id == section.id)
            .values(section_id=None)
        )
        self.sections.soft_delete(section)

    # ---- many at once ---------------------------------------------------------------------

    def bulk(self, text: Any, target: Any, *, dry_run: bool) -> BulkResult:
        """Lessons from lines "title | link | section" for one audience. Lines that are
        wrong are reported and skipped; with ``dry_run`` nothing is created. A section
        that does not exist yet is created with the first lesson in it. Does not commit."""
        errors: dict[str, str] = {}
        lines = [
            (n, line.strip())
            for n, line in enumerate(str(text or "").splitlines(), start=1)
            if line.strip()
        ]
        if not lines:
            errors["text"] = "lessons.error.bulk_empty"
        elif len(lines) > BULK_MAX:
            errors["text"] = "lessons.error.bulk_many"
        audience, audience_id = self._target(target, errors, None)
        if errors:
            raise ValidationFailed(errors)
        sections = {s.name.casefold(): s for s in self.section_list(include_inactive=True)}
        existing = {
            (r.url, r.audience, r.audience_id or "")
            for r in self.lessons.list(self.lessons.query())
        }
        result = BulkResult()
        seen: set[str] = set()
        planned: set[str] = set()
        for number, line in lines:
            parts = [p.strip() for p in line.split("|")]
            title = _words(parts[0]) if parts else ""
            raw_url = parts[1] if len(parts) > 1 else ""
            section_name = _words(parts[2]) if len(parts) > 2 else ""
            row = BulkLine(number, title, raw_url, section_name)
            result.rows.append(row)
            if len(parts) > 3:
                row.error = "lessons.error.bulk_parts"
                continue
            if not title:
                row.error = "lessons.error.title"
                continue
            if len(title) > TITLE_MAX:
                row.error = "lessons.error.too_long"
                continue
            try:
                link = parse_link(raw_url)
            except LinkRefused as exc:
                row.error = exc.key
                continue
            row.url = link.url
            if link.url in seen or (link.url, audience, audience_id or "") in existing:
                row.error = "lessons.error.duplicate"
                continue
            seen.add(link.url)
            if section_name:
                if len(section_name) > SECTION_MAX:
                    row.error = "lessons.error.too_long"
                    continue
                known = sections.get(section_name.casefold())
                if known is not None and not known.is_active:
                    row.error = "lessons.error.section_off"
                    continue
                row.new_section = known is None and section_name.casefold() not in planned
                if known is None:
                    planned.add(section_name.casefold())
            if dry_run:
                continue
            section_id = None
            if section_name:
                known = sections.get(section_name.casefold())
                if known is None:
                    known = self.add_section(section_name)
                    sections[section_name.casefold()] = known
                section_id = known.id
            self.lessons.add(
                Lesson(
                    title=title,
                    url=link.url,
                    provider=link.provider,
                    ref=link.ref,
                    section_id=section_id,
                    audience=audience,
                    audience_id=audience_id,
                    sort_order=number * 10,
                    is_active=True,
                )
            )
            result.created += 1
        self.session.flush()
        return result


# ---- the cabinets: no viewer, the caller owns the athlete ---------------------------------


def _groups_of(session: Session, club_id: str, athlete: Athlete, today: date) -> set[str]:
    """Training groups the athlete is in today (the groups module is on)."""
    from app.modules.groups.models import TrainingGroup, TrainingGroupMember

    return set(
        session.scalars(
            select(TrainingGroup.id)
            .join(TrainingGroupMember, TrainingGroupMember.group_id == TrainingGroup.id)
            .where(
                TrainingGroup.club_id == club_id,
                TrainingGroup.deleted_at.is_(None),
                TrainingGroupMember.athlete_id == athlete.id,
                TrainingGroupMember.deleted_at.is_(None),
                TrainingGroupMember.joined_on <= today,
                or_(TrainingGroupMember.left_on.is_(None), TrainingGroupMember.left_on >= today),
            )
        )
    )


def _addressed_to(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> list[ColumnElement[bool]]:
    """Conditions selecting the active lessons addressed to the athlete."""
    audience = [Lesson.audience == ALL]
    if athlete.member_club_id:
        audience.append(and_(Lesson.audience == CLUB, Lesson.audience_id == athlete.member_club_id))
    if groups_on(session, club_id):
        groups = _groups_of(session, club_id, athlete, today)
        if groups:
            audience.append(and_(Lesson.audience == GROUP, Lesson.audience_id.in_(groups)))
    return [
        Lesson.club_id == club_id,
        Lesson.deleted_at.is_(None),
        Lesson.is_active.is_(True),
        or_(LessonSection.id.is_(None), LessonSection.is_active.is_(True)),
        or_(*audience),
    ]


def _cabinet_query(session: Session, club_id: str, athlete: Athlete, today: date) -> Any:
    return (
        select(Lesson, LessonSection)
        .outerjoin(
            LessonSection,
            and_(LessonSection.id == Lesson.section_id, LessonSection.deleted_at.is_(None)),
        )
        .where(*_addressed_to(session, club_id, athlete, today))
    )


def lessons_for(
    session: Session, club_id: str, athlete: Athlete, today: date, q: str = ""
) -> list[tuple[Lesson, LessonSection | None]]:
    """Lessons the athlete's cabinet shows, by section, with an optional title search."""
    stmt = _cabinet_query(session, club_id, athlete, today).order_by(
        LessonSection.sort_order.is_(None),
        LessonSection.sort_order,
        LessonSection.name,
        Lesson.sort_order,
        Lesson.title,
    )
    rows = [(lesson, section) for lesson, section in session.execute(stmt.limit(LIBRARY_MAX))]
    needle = q.strip().casefold()
    if needle:
        rows = [r for r in rows if needle in r[0].title.casefold()]
    return rows


def newest_for(
    session: Session, club_id: str, athlete: Athlete, today: date, limit: int = CARD_COUNT
) -> list[Lesson]:
    stmt = _cabinet_query(session, club_id, athlete, today).order_by(
        Lesson.created_at.desc(), Lesson.id.desc()
    )
    return [lesson for lesson, _section in session.execute(stmt.limit(limit))]


def lesson_for(
    session: Session, club_id: str, athlete: Athlete, today: date, lesson_id: str
) -> Lesson:
    """A lesson the athlete's cabinet shows (404 otherwise)."""
    stmt = _cabinet_query(session, club_id, athlete, today).where(Lesson.id == lesson_id)
    found = session.execute(stmt).first()
    if found is None:
        raise NotFound(f"Lesson {lesson_id}")
    lesson: Lesson = found[0]
    return lesson


def watched_by(session: Session, club_id: str, user_id: str | None, athlete: Athlete) -> set[str]:
    """Lessons the account marked as watched for the athlete."""
    if not user_id:
        return set()
    return set(
        session.scalars(
            select(LessonView.lesson_id).where(
                LessonView.club_id == club_id,
                LessonView.user_id == user_id,
                LessonView.athlete_id == athlete.id,
            )
        )
    )


def mark_watched(
    session: Session, club_id: str, user_id: str | None, athlete: Athlete, lesson: Lesson, on: bool
) -> None:
    """Set or take back the account's "watched" mark. Does not commit."""
    if not user_id:
        return
    mine = (
        LessonView.club_id == club_id,
        LessonView.user_id == user_id,
        LessonView.athlete_id == athlete.id,
        LessonView.lesson_id == lesson.id,
    )
    if not on:
        session.execute(delete(LessonView).where(*mine))
        return
    if session.scalar(select(LessonView.id).where(*mine)) is not None:
        return
    try:
        with session.begin_nested():
            session.add(
                LessonView(
                    club_id=club_id, user_id=user_id, athlete_id=athlete.id, lesson_id=lesson.id
                )
            )
    except IntegrityError:  # marked at the same moment from another tab
        pass
