"""Video lessons: who may read and change the library, whom a lesson is for, and what a
cabinet sees.

The staff: ``lesson`` read shows the whole library (it is the club's teaching material,
not data about people); write adds and changes lessons addressed to the member clubs and
the training groups the coach works with. Lessons for everybody are the administrator's.
A section is shared by everybody's lessons, so a coach renames, reorders or takes off a
section only while every lesson in it is one the coach may change (an empty section
too); any other section is the administrator's. Deleting is the administrator's and
goes to the trash (``trash.py``).

The cabinets: an account sees the active lessons addressed to its athlete (everybody,
the athlete's member club, the athlete's training groups today) and may mark one as
watched. The caller checks the ownership through the portal.

The audiences follow the announcements of the messages module (all / club / group); the
approach is repeated here rather than imported, the lessons do not depend on messages.
As there, a member club or a group that is **deleted** counts as none: its lessons leave
the cabinets and come back when it is restored from the trash. One that is only
**switched off** still gets its lessons, like its announcements; it is no longer offered
for a new lesson, but whoever works with it may still change or take off the lessons
already addressed to it. The name of a club or a group is shown to those who work with
it; a coach who reads the library sees only the kind of audience for the others.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, or_, select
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
BULK_TEXT_MAX = 100_000  # characters in one bulk add: 200 honest lines are far shorter
ECHO_MAX = 300  # of a pasted field shown back in the preview; a kept value is shorter
LIBRARY_MAX = 1000
CARD_COUNT = 3


class _LessonRepo(TenantRepository[Lesson]):
    model = Lesson


class _SectionRepo(TenantRepository[LessonSection]):
    model = LessonSection


@dataclass(frozen=True)
class Scope:
    """The member clubs and the training groups the actor works with, by id: the live
    ones, switched off or not (the administrator: all of the club)."""

    clubs: Mapping[str, str]
    groups: Mapping[str, str]


@dataclass(frozen=True)
class LibraryRow:
    lesson: Lesson
    audience: str  # in words: everybody, or a member club / a group (see audience_name)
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


def _short(text: str) -> str:
    """What is shown back of a pasted field: a very long one is cut."""
    return text if len(text) <= ECHO_MAX else text[: ECHO_MAX - 1] + "\u2026"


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
        self._scope: Scope | None = None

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

    def scope(self) -> Scope:
        """Whose lessons the actor works with (read once for the request). Wider than
        ``audience_choices``: a club or a group that is switched off is not offered for a
        new lesson, but its lessons are still shown in the cabinets, so they must stay
        manageable."""
        if self._scope is None:
            admin = self.ctx.actor.is_admin
            service = MemberClubService(self.session, self.ctx)
            mine = None if admin else service.coach_clubs(self.ctx.actor.user_id)
            clubs = {
                c.id: c.label
                for c in service.list()
                if c.deleted_at is None and (mine is None or c.id in mine)
            }
            self._scope = Scope(clubs, self._groups_of_clubs(None if admin else set(clubs)))
        return self._scope

    def _groups_of_clubs(self, club_ids: set[str] | None) -> dict[str, str]:
        """Live training groups by id: of the member clubs given, or all of them (None,
        the administrator). A coach gets them while the groups module is on for the
        coach's role and the coach may see the groups."""
        if GROUPS not in registry:
            return {}
        if club_ids is not None:
            access = ModuleAccess(self.session, self.ctx.club_id)
            if not (
                club_ids
                and access.is_enabled(GROUPS, self.ctx.actor.role)
                and self.perms.can_read(GROUP_RESOURCE)
            ):
                return {}
        from app.modules.groups.models import TrainingGroup

        repo: TenantRepository[Any] = TenantRepository(self.session, self.ctx)
        repo.model = TrainingGroup
        stmt = repo.query(include_deleted=False)
        if club_ids is not None:
            stmt = stmt.where(TrainingGroup.member_club_id.in_(club_ids))
        return {g.id: g.name for g in repo.list(stmt)}

    def _in_scope(self, audience: str, audience_id: str | None) -> bool:
        scope = self.scope()
        if audience == CLUB:
            return (audience_id or "") in scope.clubs
        if audience == GROUP:
            return (audience_id or "") in scope.groups
        return False  # everybody: the administrator's

    def may_manage(self, lesson: Lesson) -> bool:
        """The actor may change this lesson: write, and the lesson is addressed to a
        member club or a group the actor works with (the administrator: any)."""
        if not self.can_write():
            return False
        return self.ctx.actor.is_admin or self._in_scope(lesson.audience, lesson.audience_id)

    def audience_name(self, lesson: Lesson, t: Any) -> str:
        """Whom the lesson is for, in words. A club or a group is named for those who
        work with it; the others see the kind only. The administrator works with all of
        them, so a missing name means the club or the group is deleted."""
        if lesson.audience == ALL:
            return str(t.gettext("lessons.audience.all"))
        scope = self.scope()
        names = {CLUB: scope.clubs, GROUP: scope.groups}.get(lesson.audience)
        name = names.get(lesson.audience_id or "") if names is not None else None
        if name:
            return f"{t.gettext(f'lessons.audience.{lesson.audience}')}: {name}"
        if names is None or self.ctx.actor.is_admin:
            return str(t.gettext("lessons.audience.gone"))
        return str(t.gettext(f"lessons.audience.{lesson.audience}"))

    def target_of(self, lesson: Lesson) -> str:
        """The lesson's audience as the forms and the API send it."""
        return f"{lesson.audience}:{lesson.audience_id}" if lesson.audience_id else lesson.audience

    def kept_target(self, lesson: Lesson, t: Any) -> tuple[str, str] | None:
        """The lesson's own audience as an extra choice of the edit form, when it is not
        among those offered any more (a group while the groups module is off, a club
        that is switched off or deleted): the form can be saved without changing it."""
        target = (lesson.audience, lesson.audience_id or "")
        if target in self._allowed_targets():
            return None
        return self.target_of(lesson), self.audience_name(lesson, t)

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
        return [
            LibraryRow(r, self.audience_name(r, t), counts.get(r.id, 0), self.may_manage(r))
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
            "target": self.target_of(lesson),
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

    def shared_sections(self) -> set[str]:
        """Sections that hold a lesson the actor may not change: renaming, reordering or
        taking off such a section would change what other people's athletes see."""
        if self.ctx.actor.is_admin:
            return set()
        rows = self.session.execute(
            select(Lesson.section_id, Lesson.audience, Lesson.audience_id)
            .where(
                Lesson.club_id == self.ctx.club_id,
                Lesson.deleted_at.is_(None),
                Lesson.section_id.is_not(None),
            )
            .distinct()
        )
        return {
            str(section_id)
            for section_id, audience, audience_id in rows
            if not self._in_scope(audience, audience_id)
        }

    def may_manage_section(self, section: LessonSection, shared: set[str] | None = None) -> bool:
        """The actor may rename, reorder, take off or put back the section: write, and
        every lesson in it is the actor's to change (the administrator: any section)."""
        if not self.can_write():
            return False
        return section.id not in (self.shared_sections() if shared is None else shared)

    def managed_section(self, section_id: str) -> LessonSection:
        """A section the actor may change (403 when it holds somebody else's lessons)."""
        section = self.section(section_id)
        if not self.may_manage_section(section):
            raise PermissionDenied(f"{LESSON}.update")
        return section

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
        """Delete (soft) a section, the administrator's; its lessons stay without one.
        The lessons are changed one by one as objects, so the audit log has each of
        them, and the deleted ones too: a lesson restored from the trash later must not
        point to a section that is not there."""
        self.sections.soft_delete(section)  # refuses anybody but an administrator
        in_section = self.lessons.query(include_deleted=True).where(Lesson.section_id == section.id)
        for lesson in self.lessons.list(in_section):
            self.lessons.update(lesson, {"section_id": None})

    # ---- many at once ---------------------------------------------------------------------

    def bulk(self, text: Any, target: Any, *, dry_run: bool) -> BulkResult:
        """Lessons from lines "title | link | section" for one audience. Lines that are
        wrong are reported and skipped; with ``dry_run`` nothing is created. A section
        that does not exist yet is created with the first lesson in it. A text that is
        too long is refused whole, and what is shown back of a refused line is cut, so
        the answer stays small whatever was pasted. Does not commit."""
        errors: dict[str, str] = {}
        pasted = str(text or "")
        lines: list[tuple[int, str]] = []
        if len(pasted) > BULK_TEXT_MAX:  # before any work on it
            errors["text"] = "lessons.error.bulk_long"
        else:
            lines = [
                (n, line.strip())
                for n, line in enumerate(pasted.splitlines(), start=1)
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
            row = BulkLine(number, _short(title), _short(raw_url), _short(section_name))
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
    """Conditions selecting the active lessons addressed to the athlete. A deleted
    member club counts as none (``Athlete.live_club``) and a deleted group is not a
    group, so their lessons wait in the library until the club or the group is restored;
    one that is only switched off still gets them."""
    audience = [Lesson.audience == ALL]
    club = athlete.live_club
    if club is not None:
        audience.append(and_(Lesson.audience == CLUB, Lesson.audience_id == club.id))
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
