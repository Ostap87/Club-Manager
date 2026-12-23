"""Settings page of the change log («Журнал змін», ``/admin/audit``; settings
specification 4.5): the entries of the club, filtered and paged (web + API), the query
behind them and the CSV export. The page, its export and its API are the
super-administrator's alone: anybody else gets the neutral refusal of a head-only page
(2.8), which names nobody."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, false, func, select
from sqlalchemy.orm import Session

from app.core import clock, timezones
from app.core.audit import export as audit_export
from app.core.audit import kinds, retention
from app.core.audit.describe import AuditDescriber, Described
from app.core.audit.labels import module_of
from app.core.audit.privacy import AuditEntry, Gettext, default_gettext, visible_entry
from app.core.audit.visibility import visible_to
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, DbSession
from app.core.context import Actor
from app.core.i18n import Translator
from app.core.models import AuditLog, Role, User, UserClub
from app.core.modules.registry import registry
from app.core.options import AUDIT_DAYS
from app.core.rbac.admin_rights import HEAD_ONLY_MESSAGE
from app.core.rbac.service import PermissionDenied
from app.core.web.templating import FLASH_COOKIE, PageDep, redirect

# Mounted under the admin routers (``app/core/admin/router.py``), which add the admin
# area's guard: /admin{path} and /api/v1/admin{path}.
web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["admin"])

BASE = "/admin/audit"
# Fewer than the API gives: the page is read on a phone, the rest is a tap away.
WEB_PAGE_SIZE = 12
SYSTEM = "system"  # ``actor``: the automatic entries
CABINET = "cabinet"  # ``actor``: athletes and parents in their cabinets
CORE = "core"  # ``section``: core's own entities
SECTION_VALUE = "section:"  # the «Розділ» select's value of a whole section
CORE_SECTION = "admin.audit.f.section.core"


def require_audit_reader(actor: AdminActor) -> Actor:
    """The super-administrator alone; anybody else: the neutral 403 of a head-only page
    (web, export and API alike)."""
    if not actor.is_superadmin:
        raise PermissionDenied("admin", HEAD_ONLY_MESSAGE)
    return actor


AuditReader = Annotated[Actor, Depends(require_audit_reader)]


# ---- service ------------------------------------------------------------------------------


@dataclass
class AuditFilter:
    entity_type: str | None = None
    entity_id: str | None = None
    # One action or ``g:<group>`` (``app/core/audit/kinds.py``).
    action: str | None = None
    # A user's id, ``system`` or ``cabinet``.
    actor: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    # A module's name or ``core``: every entity of the section.
    section: str | None = None

    def params(self) -> dict[str, str]:
        """The filters as query parameters, the empty ones left out."""
        params = {
            "date_from": self.date_from.isoformat() if self.date_from else None,
            "date_to": self.date_to.isoformat() if self.date_to else None,
            "actor": self.actor,
            "action": self.action,
            "section": self.section,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
        }
        return {k: v for k, v in params.items() if v}

    def href(self, base: str = BASE, **extra: Any) -> str:
        params = self.params() | {k: str(v) for k, v in extra.items() if v}
        return f"{base}?{urlencode(params)}" if params else base

    @property
    def active(self) -> bool:
        return bool(self.params())


class AuditQueryService:
    PAGE_SIZE = 50  # of the API

    def __init__(self, db: Session, actor: Actor, gettext: Gettext | None = None) -> None:
        if not actor.is_superadmin:
            raise PermissionDenied("admin", HEAD_ONLY_MESSAGE)
        self.db = db
        self.actor = actor
        self.club_id = actor.club_id
        self.gettext = gettext or default_gettext()

    def query(
        self, f: AuditFilter, page: int = 1, size: int = PAGE_SIZE
    ) -> tuple[list[AuditEntry], int]:
        """One page of ``size`` entries, newest first, with the private fields masked (also in
        old rows that still hold their values; see ``app/core/audit/privacy.py``)."""
        stmt = self.statement(f)
        total = int(self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        offset = (max(page, 1) - 1) * size
        if offset >= total:  # past the last page (also a page number too big for SQL)
            return [], total
        rows = self.db.scalars(
            stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(size).offset(offset)
        ).all()
        superadmin = self.actor.is_superadmin
        return [visible_entry(r, self.gettext, superadmin=superadmin) for r in rows], total

    def _club(self) -> ColumnElement[bool]:
        return (AuditLog.club_id == self.club_id) | AuditLog.club_id.is_(None)

    def statement(self, f: AuditFilter) -> Select[AuditLog]:
        """The entries of the club that match ``f``, unordered: the page, the API and the
        CSV export (``app/core/audit/export.py``) read the same rows."""
        stmt = select(AuditLog).where(self._club(), visible_to(self.db, self.actor))
        if f.entity_type:
            stmt = stmt.where(AuditLog.entity_type == f.entity_type)
        elif f.section:
            stmt = stmt.where(AuditLog.entity_type.in_(self.section_types(f.section)))
        if f.entity_id:
            stmt = stmt.where(AuditLog.entity_id == f.entity_id)
        if f.action:
            cond = kinds.condition(f.action)
            stmt = stmt.where(cond if cond is not None else false())
        if f.actor == SYSTEM:
            stmt = stmt.where(AuditLog.actor_id.is_(None))
        elif f.actor == CABINET:
            stmt = stmt.where(AuditLog.actor_id.in_(self._cabinet_users()))
        elif f.actor:
            stmt = stmt.where(AuditLog.actor_id == f.actor)
        if f.date_from:
            stmt = stmt.where(AuditLog.created_at >= self._day_start(f.date_from))
        if f.date_to:
            stmt = stmt.where(AuditLog.created_at < self._day_start(f.date_to + timedelta(days=1)))
        return stmt

    def _cabinet_users(self) -> Select[str]:
        return select(UserClub.user_id).where(
            UserClub.club_id == self.club_id, UserClub.role == Role.ATHLETE.value
        )

    def zone(self) -> ZoneInfo:
        if self.club_id:
            return clock.club_timezone(self.db, self.club_id)
        return timezones.installation_zone()

    def _day_start(self, day: date) -> datetime:
        """The moment the day begins in the club. The dates of the filter are the club's
        days, as the page prints them; the rows hold moments in UTC."""
        return datetime.combine(day, time.min, tzinfo=self.zone()).astimezone(UTC)

    def entity_types(self) -> list[str]:
        """The kinds of records the club's entries are about."""
        return list(
            self.db.scalars(
                select(AuditLog.entity_type)
                .where(self._club(), visible_to(self.db, self.actor))
                .distinct()
                .order_by(AuditLog.entity_type)
            )
        )

    def actions(self) -> list[str]:
        return list(
            self.db.scalars(
                select(AuditLog.action)
                .where(self._club(), visible_to(self.db, self.actor))
                .distinct()
                .order_by(AuditLog.action)
            )
        )

    def section_types(self, section: str) -> list[str]:
        wanted = "" if section == CORE else section
        return [t for t in self.entity_types() if module_of(t) == wanted]

    def has_entries(self) -> bool:
        return (
            self.db.scalar(
                select(AuditLog.id).where(self._club(), visible_to(self.db, self.actor)).limit(1)
            )
            is not None
        )

    def people(self) -> list[tuple[str, str, bool]]:
        """(id, name, deleted) of the club's administrators and coaches and of anybody of
        the staff with entries in the log (a deleted account: the name it acted under),
        by name. Athletes and parents are «Спортсмени й батьки»."""
        cabinet = set(self.db.scalars(self._cabinet_users()))
        members = set(
            self.db.scalars(
                select(UserClub.user_id).where(
                    UserClub.club_id == self.club_id, UserClub.role != Role.ATHLETE.value
                )
            )
        )
        acted: dict[str, str | None] = {
            uid: name
            for uid, name in self.db.execute(
                select(AuditLog.actor_id, func.max(AuditLog.actor_name))
                .where(
                    self._club(),
                    visible_to(self.db, self.actor),
                    AuditLog.actor_id.is_not(None),
                )
                .group_by(AuditLog.actor_id)
            )
            if uid
        }
        ids = (members | set(acted)) - cabinet
        users = {u.id: u for u in self.db.scalars(select(User).where(User.id.in_(ids)))}
        found: list[tuple[str, str, bool]] = []
        for uid in ids:
            user = users.get(uid)
            if user is not None:
                found.append((uid, user.display_name or user.username, False))
            elif acted.get(uid):
                found.append((uid, str(acted[uid]), True))
        return sorted(found, key=lambda p: p[1].lower())


# ---- the filters --------------------------------------------------------------------------

TOO_MANY = "admin.audit.export.too_many"
DATES_ERROR = "admin.audit.f.dates"
DATES_RANGE_ERROR = "admin.audit.f.dates_range"
# The days a filter may name (also the ``min``/``max`` of the date inputs); a day outside
# them is no day of the log: it is left out, and the page says so.
DATE_MIN = date(2000, 1, 1)
DATE_MAX = date(2999, 12, 31)


def _parse_date(value: date | str | None) -> date | None:
    if not isinstance(value, date):
        try:
            value = date.fromisoformat(value) if value else None
        except ValueError:
            return None
    if value is None or not DATE_MIN <= value <= DATE_MAX:
        return None
    return value


def _out_of_range(value: date | str | None) -> bool:
    """A real day the log cannot hold: the filter leaves it out and says so."""
    if not isinstance(value, date):
        try:
            value = date.fromisoformat(value) if value else None
        except ValueError:
            return False
    return value is not None and not DATE_MIN <= value <= DATE_MAX


def _filter(
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: date | str | None = None,
    date_to: date | str | None = None,
    actor: str | None = None,
    section: str | None = None,
) -> tuple[AuditFilter, str | None]:
    """The filter of a request and the key of its error: an end date before the start date
    leaves both dates out; a day outside ``DATE_MIN``..``DATE_MAX`` is left out. The «Розділ»
    select sends a whole section as ``entity_type=section:<module>``."""
    if entity_type and entity_type.startswith(SECTION_VALUE):
        section, entity_type = entity_type.removeprefix(SECTION_VALUE), None
    start, end = _parse_date(date_from), _parse_date(date_to)
    error = None
    if _out_of_range(date_from) or _out_of_range(date_to):
        error = DATES_RANGE_ERROR
    elif start and end and end < start:
        start = end = None
        error = DATES_ERROR
    f = AuditFilter(
        entity_type=entity_type or None,
        entity_id=entity_id or None,
        action=action or None,
        actor=actor or None,
        date_from=start,
        date_to=end,
        section=None if entity_type else (section or None),
    )
    return f, error


@dataclass(frozen=True)
class Option:
    value: str
    label: str


@dataclass(frozen=True)
class OptionGroup:
    label: str
    options: list[Option]


@dataclass(frozen=True)
class Link:
    label: str
    href: str
    active: bool = False


class AuditForm:
    """What the filter form, its quick periods and the chips of the active filters
    show."""

    def __init__(
        self,
        svc: AuditQueryService,
        f: AuditFilter,
        d: AuditDescriber,
        today: date | None = None,
    ) -> None:
        self.svc, self.f, self.d, self.t = svc, f, d, d.t
        self.today = today or clock.local_now_in(svc.zone()).date()
        self.people = svc.people()

    def _(self, key: str, **kw: Any) -> str:
        return self.t.gettext(key, **kw)

    def who(self) -> list[Option]:
        out = [
            Option(uid, self._("admin.audit.f.deleted_user", name=name) if gone else name)
            for uid, name, gone in self.people
        ]
        out.append(Option(SYSTEM, self._("admin.audit.system")))
        out.append(Option(CABINET, self._("admin.audit.f.who.cabinet")))
        return out

    def action_groups(self) -> list[OptionGroup]:
        present = self.svc.actions()
        groups: list[OptionGroup] = []
        for g in kinds.GROUPS:
            extra = sorted(a for a in present if g.has(a) and a not in g.actions)
            options = [Option(f"{kinds.GROUP_PREFIX}{g.key}", self._("admin.audit.f.kind.all"))]
            options += [Option(a, self.d.action_label(a)) for a in (*g.actions, *extra)]
            groups.append(OptionGroup(self._(g.label_key), options))
        return groups

    def _section_name(self, section: str) -> str:
        spec = registry.get(section) if section != CORE else None
        return self._(spec.label_key if spec else CORE_SECTION)

    def sections(self) -> list[OptionGroup]:
        by_section: dict[str, list[str]] = {}
        for entity_type in self.svc.entity_types():
            by_section.setdefault(module_of(entity_type) or CORE, []).append(entity_type)
        groups: list[tuple[bool, OptionGroup]] = []
        for section, types in by_section.items():
            options = [Option(f"{SECTION_VALUE}{section}", self._("admin.audit.f.section.all"))]
            options += sorted(
                (Option(t, self.d.entity_label(t)) for t in types), key=lambda o: o.label.lower()
            )
            groups.append((section != CORE, OptionGroup(self._section_name(section), options)))
        return [g for _, g in sorted(groups, key=lambda p: (p[0], p[1].label.lower()))]

    @property
    def section_value(self) -> str:
        if self.f.entity_type:
            return self.f.entity_type
        return f"{SECTION_VALUE}{self.f.section}" if self.f.section else ""

    def quick(self) -> list[Link]:
        out = []
        for key, days in (("today", 1), ("week", 7), ("month", 30)):
            start = self.today - timedelta(days=days - 1)
            f = replace(self.f, date_from=start, date_to=self.today)
            active = self.f.date_from == start and self.f.date_to == self.today
            out.append(Link(self._(f"admin.audit.f.{key}"), f.href(), active))
        return out

    def _actor_name(self, actor: str) -> str:
        if actor == SYSTEM:
            return self._("admin.audit.system")
        if actor == CABINET:
            return self._("admin.audit.f.who.cabinet")
        return next((name for uid, name, _ in self.people if uid == actor), actor)

    def _action_name(self, action: str) -> str:
        if action.startswith(kinds.GROUP_PREFIX):
            group = kinds.BY_KEY.get(action.removeprefix(kinds.GROUP_PREFIX))
            if group is not None:
                return self._(group.label_key)
        return self.d.action_label(action)

    def chips(self) -> list[Link]:
        """One per active filter: «Хто: Ковальчук Олена», with the page without it."""
        f = self.f
        out: list[Link] = []

        def chip(name_key: str, text: str, **cleared: Any) -> None:
            out.append(Link(f"{self._(name_key)}: {text}", replace(f, **cleared).href()))

        if f.date_from:
            chip("common.date_from", self.d.day(f.date_from), date_from=None)
        if f.date_to:
            chip("common.date_to", self.d.day(f.date_to), date_to=None)
        if f.actor:
            chip("admin.audit.f.who", self._actor_name(f.actor), actor=None)
        if f.action:
            chip("admin.audit.f.kind", self._action_name(f.action), action=None)
        if f.entity_id:
            which = (
                self.d.record_label(f.entity_type, f.entity_id) if f.entity_type else f.entity_id
            )
            label = self._("admin.audit.f.record", title=which)
            out.append(Link(label, replace(f, entity_type=None, entity_id=None).href()))
        elif f.entity_type:
            chip("admin.audit.f.section", self.d.entity_label(f.entity_type), entity_type=None)
        elif f.section:
            chip("admin.audit.f.section", self._section_name(f.section), section=None)
        return out


# ---- web ----------------------------------------------------------------------------------


def _describer(svc: AuditQueryService, t: Translator) -> AuditDescriber:
    return AuditDescriber(svc.db, t, svc.zone())


@web.get("/audit")
def audit_page(
    page: PageDep,
    db: DbSession,
    actor: AuditReader,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    who: str | None = Query(None, alias="actor"),
    section: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    p: int = Query(1, ge=1),
) -> Response:
    svc = AuditQueryService(db, actor, page.t.gettext)
    f, error = _filter(entity_type, entity_id, action, date_from, date_to, who, section)
    entries, total = svc.query(f, p, WEB_PAGE_SIZE)
    pages = max(1, -(-total // WEB_PAGE_SIZE))
    if p > pages:  # past the end: the last page
        p = pages
        entries, total = svc.query(f, p, WEB_PAGE_SIZE)
    d = _describer(svc, page.t)
    extra: dict[str, Any] = {}
    # The refused export comes back here with its filters: the toast names the count
    # (the flash cookie carries a key only).
    level, _, key = page.request.cookies.get(FLASH_COOKIE, "").partition(":")
    if key == TOO_MANY:
        extra["flash"] = {
            "level": level,
            "message": page.t.gettext(key, n=audit_export.number(total)),
        }
    return page.render(
        "core/admin/audit.html",
        rows=[d.describe(e) for e in entries],
        d=d,
        total=total,
        any_entries=bool(total) or svc.has_entries(),
        # No file of nothing.
        export_href=f.href(f"{BASE}/export") if total else None,
        page_no=p,
        pages=pages,
        prev_href=f.href(p=p - 1) if p > 1 else None,
        next_href=f.href(p=p + 1) if p < pages else None,
        f=f,
        form=AuditForm(svc, f, d, page.today()),
        raw_from=date_from or "",
        raw_to=date_to or "",
        date_min=DATE_MIN.isoformat(),
        date_max=DATE_MAX.isoformat(),
        dates_error=page.t.gettext(error) if error else None,
        kept=retention.kept_text(db, actor.club_id, page.t) if actor.club_id else "",
        pending=retention.pending_text(db, actor.club_id, page.t) if actor.club_id else "",
        retention_href=f"/admin/options#option-{AUDIT_DAYS.replace('.', '-')}",
        tab="audit",
        **extra,
    )


@web.get("/audit/export")
def audit_export_csv(
    db: DbSession,
    actor: AuditReader,
    _confirmed: Confirmed,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    who: str | None = Query(None, alias="actor"),
    section: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> Response:
    """The change log as CSV for the page's filters (settings specification 4.5). More
    than ``MAX_ROWS`` entries: nothing is downloaded; back to the page with the
    message."""
    f, _ = _filter(entity_type, entity_id, action, date_from, date_to, who, section)
    t = audit_export.export_translator()
    svc = AuditQueryService(db, actor, t.gettext)
    if audit_export.count(svc, f) > audit_export.MAX_ROWS:
        return redirect(f.href(), flash=("error", TOO_MANY))
    d = _describer(svc, t)
    used = [c.label for c in AuditForm(svc, f, d).chips()]
    return audit_export.csv_response(svc, f, d, used)


# ---- API ----------------------------------------------------------------------------------


class AuditOut(BaseModel):
    id: str
    created_at: datetime
    actor_id: str | None
    actor_name: str | None
    action: str
    entity_type: str
    entity_id: str | None
    changes: dict[str, Any] | None
    summary: str | None
    # The entry in words, as the page shows it.
    who: str
    action_label: str
    entity_label: str
    title: str | None
    section: str
    summary_text: str
    private_fields: list[str]


def _out(row: Described) -> AuditOut:
    e = row.entry
    return AuditOut(
        id=e.id,
        created_at=e.created_at,
        actor_id=e.actor_id,
        actor_name=e.actor_name,
        action=e.action,
        entity_type=e.entity_type,
        entity_id=e.entity_id,
        changes=e.changes,
        summary=e.summary,
        who=row.who,
        action_label=row.action,
        entity_label=row.entity,
        title=row.title,
        section=row.section,
        summary_text=row.summary.text,
        private_fields=row.private,
    )


@api.get("/audit", response_model=list[AuditOut])
def api_audit(
    db: DbSession,
    actor: AuditReader,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    who: str | None = Query(None, alias="actor"),
    section: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(1, ge=1),
) -> list[AuditOut]:
    """The entries of the page's filters, 50 per page (the page itself shows fewer),
    newest first, masked the same way: ``action`` is an action or ``g:<group>``; ``actor``
    a user's id, ``system`` or ``cabinet``; ``section`` a module's name or ``core``."""
    t = audit_export.export_translator()
    svc = AuditQueryService(db, actor, t.gettext)
    f, _ = _filter(entity_type, entity_id, action, date_from, date_to, who, section)
    entries, _total = svc.query(f, page)
    d = _describer(svc, t)
    return [_out(d.describe(e)) for e in entries]
