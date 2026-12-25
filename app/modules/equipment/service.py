"""The club's things and their issues: validation, who sees which issues, returns.

Things: everybody with ``equipment.item`` read sees the list; the write level manages it.

Issues: ``equipment.issue`` on top of the read level of the things. An administrator sees
all of them, a coach those of the athletes of their member clubs. A thing that is with an
athlete the viewer may not see is shown as issued, without a name.

One thing is with one athlete at a time. The service checks it under a lock of the thing's
row and says so in words; the unique index of the open issue stops whatever gets past.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.models import User
from app.core.money import CURRENCIES, parse_money
from app.core.rbac.admin_rights import visible_users
from app.core.rbac.service import PermissionService
from app.core.search import matches, words
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.finding import people_and_things
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import NAMES_ONLY, scoped
from app.modules.athletes.records import Cleaner
from app.modules.equipment.models import EquipmentIssue, EquipmentItem

ITEM = "equipment.item"
ISSUE = "equipment.issue"
KINDS = (
    "kimono",
    "gloves",
    "helmet",
    "shin_guards",
    "protection",
    "pads",
    "clothing",
    "other",
)
LOST = "lost"  # lost or written off: kept in the list, never given out
CONDITIONS = ("new", "good", "worn", "damaged", LOST)
FREE, ISSUED, OVERDUE = "free", "issued", "overdue"
ITEM_STATUSES = (FREE, ISSUED, OVERDUE, LOST)
ISSUE_STATUSES = ("open", OVERDUE, "returned")
NAME_MAX, SIZE_MAX, NUMBER_MAX, NOTE_MAX = 160, 40, 40, 500
DEPOSIT_MAX = Decimal("9999999.99")
PAGE = 300  # issues returned by the API at once

TAKEN = "equipment.error.already_issued"
NUMBER_TAKEN = "equipment.error.number_taken"


class ItemRepository(TenantRepository[EquipmentItem]):
    model = EquipmentItem


class IssueRepository(TenantRepository[EquipmentIssue]):
    model = EquipmentIssue


@dataclass(frozen=True)
class ItemRow:
    item: EquipmentItem
    status: str  # ITEM_STATUSES
    issue: EquipmentIssue | None = None  # the open one
    athlete: Athlete | None = None  # None: free, or an athlete the viewer may not see


@dataclass(frozen=True)
class IssueRow:
    issue: EquipmentIssue
    item: EquipmentItem
    athlete: Athlete
    status: str  # ISSUE_STATUSES
    issued_by: str | None = None  # the name of who gave it out, when the viewer may see them


def issue_status(issue: EquipmentIssue, today: date) -> str:
    if issue.returned_on is not None:
        return "returned"
    return OVERDUE if issue.overdue_on(today) else "open"


def conflict(
    session: Session, item_id: str, start: date, end: date | None, *, skip: str | None = None
) -> str | None:
    """Why the thing cannot be with somebody from ``start`` to ``end`` (None: still
    there): it is issued now, or it was with somebody else on those days. It may be
    returned and issued again on one day."""
    others = select(EquipmentIssue).where(
        EquipmentIssue.item_id == item_id, EquipmentIssue.deleted_at.is_(None)
    )
    if skip is not None:
        others = others.where(EquipmentIssue.id != skip)
    if end is None:
        now = session.scalar(others.where(EquipmentIssue.returned_on.is_(None)).limit(1))
        if now is not None:
            return TAKEN
    else:
        others = others.where(EquipmentIssue.issued_on < end)
    then = others.where(
        or_(EquipmentIssue.returned_on.is_(None), EquipmentIssue.returned_on > start)
    )
    return "equipment.error.overlap" if session.scalar(then.limit(1)) is not None else None


def _texts(item: EquipmentItem) -> tuple[str | None, ...]:
    """What a thing is found by; a number is typed with «№» or without it."""
    number = item.inventory_number
    return item.name, item.size, f"№{number}" if number else None


def _given(raw: Mapping[str, Any]) -> dict[str, Any]:
    """What a partial change says: a field left out (or null) stays, "" clears it."""
    return {k: v for k, v in raw.items() if v is not None}


class EquipmentService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)
        self.items_repo = ItemRepository(session, ctx)
        self.issues_repo = IssueRepository(session, ctx)

    # ---- rights -------------------------------------------------------------------------

    def _issue_right(self, action: str) -> None:
        """The issues are a part of the list of things: its read level is needed too."""
        self.perms.require(f"{ITEM}.read")
        self.perms.require(f"{ISSUE}.{action}")

    def can_manage(self) -> bool:
        return self.perms.can(f"{ITEM}.update")

    def can_see_issues(self) -> bool:
        return self.perms.can(f"{ITEM}.read") and self.perms.can(f"{ISSUE}.read")

    def can_issue(self) -> bool:
        return self.perms.can(f"{ITEM}.read") and self.perms.can(f"{ISSUE}.create")

    def can_update_issues(self) -> bool:
        return self.can_see_issues() and self.perms.can(f"{ISSUE}.update")

    # ---- things -------------------------------------------------------------------------

    def items(self, *, q: str = "", kind: str = "", status: str = "") -> list[ItemRow]:
        """The club's things by name. ``q``: every word in the name, the size, the number
        or the name of who has the thing now (when the viewer may see that)."""
        self.perms.require(f"{ITEM}.read")
        if kind and kind not in KINDS:
            raise ValidationFailed({"kind": "athletes.error.choice"})
        if status and status not in ITEM_STATUSES:
            raise ValidationFailed({"status": "athletes.error.choice"})
        stmt = self.items_repo.query()
        if kind:
            stmt = stmt.where(EquipmentItem.kind == kind)
        things = self.items_repo.list(
            stmt.order_by(
                EquipmentItem.name, EquipmentItem.inventory_number.nulls_first(), EquipmentItem.id
            )
        )
        rows = self._item_rows(things, self.issues_repo.query())
        if q.strip():
            terms = words(q)
            rows = [
                r
                for r in rows
                if terms
                and matches(terms, *_texts(r.item), r.athlete.search_text if r.athlete else None)
            ]
        if status == ISSUED:  # everything that is with somebody, the overdue too
            return [r for r in rows if r.issue is not None]
        return [r for r in rows if not status or r.status == status]

    def kinds(self) -> list[str]:
        """The kinds the club has things of, in their order."""
        self.perms.require(f"{ITEM}.read")
        stmt = self.items_repo.query().with_only_columns(EquipmentItem.kind).distinct()
        used = set(self.session.scalars(stmt))
        return [k for k in KINDS if k in used]

    def has_items(self) -> bool:
        self.perms.require(f"{ITEM}.read")
        return self.session.scalar(self.items_repo.query().limit(1)) is not None

    def _item_rows(self, items: Iterable[EquipmentItem], issues: Select[Any]) -> list[ItemRow]:
        today = self.ctx.today()
        given = {
            i.item_id: i
            for i in self.issues_repo.list(issues.where(EquipmentIssue.returned_on.is_(None)))
        }
        people = (
            self._people({i.athlete_id for i in given.values()}) if self.can_see_issues() else {}
        )
        rows = []
        for item in items:
            issue = given.get(item.id)
            status = LOST if item.condition == LOST else FREE
            if issue is not None:
                status = OVERDUE if issue.overdue_on(today) else ISSUED
            athlete = people.get(issue.athlete_id) if issue is not None else None
            rows.append(ItemRow(item, status, issue, athlete))
        return rows

    def item(self, item_id: str) -> EquipmentItem:
        self.perms.require(f"{ITEM}.read")
        return self.items_repo.get(item_id)

    def item_row(self, item: EquipmentItem) -> ItemRow:
        issues = self.issues_repo.query().where(EquipmentIssue.item_id == item.id)
        return self._item_rows([item], issues)[0]

    def free_items(self) -> list[EquipmentItem]:
        return [r.item for r in self.items(status=FREE)]

    def _clean_item(self, raw: Mapping[str, Any], existing: EquipmentItem | None) -> dict[str, Any]:
        if existing is not None:
            kept = {k: getattr(existing, k) for k in ("name", "kind", "size", "inventory_number")}
            raw = {**kept, "condition": existing.condition, **_given(raw)}
        c = Cleaner(raw, "equipment")
        number = c.text("inventory_number", NUMBER_MAX)
        values = {
            "name": c.text("name", NAME_MAX, required=True),
            "kind": c.choice("kind", KINDS) or "other",
            "size": c.text("size", SIZE_MAX),
            "inventory_number": number.upper() if number else None,
            "condition": c.choice("condition", CONDITIONS) or "good",
        }
        if values["inventory_number"] and self._number_taken(values["inventory_number"], existing):
            c.error("inventory_number", NUMBER_TAKEN)
        c.done()
        return values

    def _number_taken(self, number: str, existing: EquipmentItem | None) -> bool:
        stmt = select(EquipmentItem.id).where(
            EquipmentItem.club_id == self.ctx.club_id,
            EquipmentItem.deleted_at.is_(None),
            EquipmentItem.inventory_number == number,
        )
        if existing is not None:
            stmt = stmt.where(EquipmentItem.id != existing.id)
        return self.session.scalar(stmt.limit(1)) is not None

    def save_item(
        self, raw: Mapping[str, Any], existing: EquipmentItem | None = None
    ) -> EquipmentItem:
        self.perms.require(f"{ITEM}.{'update' if existing else 'create'}")
        values = self._clean_item(raw, existing)
        try:
            with savepoint(self.session):
                if existing is None:
                    item = self.items_repo.add(EquipmentItem(**values))
                else:
                    if values["condition"] == LOST:  # an issue is closed by a return
                        self._lock(existing.id)
                        if self._open_issue(existing.id) is not None:
                            raise ValidationFailed({"condition": "equipment.error.lost_issued"})
                    item = self.items_repo.update(existing, values)
                self.session.flush()
        except IntegrityError:  # another request took the number a moment ago
            raise ValidationFailed({"inventory_number": NUMBER_TAKEN}) from None
        return item

    def delete_item(self, item: EquipmentItem) -> None:
        """Into the deleted records; refused while the thing is with an athlete."""
        self.perms.require(f"{ITEM}.delete")
        with savepoint(self.session):
            self._lock(item.id)
            if self._open_issue(item.id) is not None:
                raise ValidationFailed({"_": "equipment.error.delete_issued"})
            self.items_repo.soft_delete(item)
            self.session.flush()

    def _lock(self, item_id: str) -> EquipmentItem:
        """The thing, held until the end of the transaction: two requests about one
        thing take turns (SQLite: ``savepoint`` holds the write lock already)."""
        item = self.session.scalar(
            self.items_repo.query(include_deleted=False)
            .where(EquipmentItem.id == item_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if item is None:
            raise NotFound(item_id)
        return item

    def _open_issue(self, item_id: str) -> EquipmentIssue | None:
        issue: EquipmentIssue | None = self.session.scalar(
            self.issues_repo.query(include_deleted=False).where(
                EquipmentIssue.item_id == item_id, EquipmentIssue.returned_on.is_(None)
            )
        )
        return issue

    # ---- people -------------------------------------------------------------------------

    def _visible_athletes(self) -> Select[Any]:
        """An administrator also sees the issues of a deleted athlete: the thing is still
        to be returned."""
        stmt = select(Athlete).where(Athlete.club_id == self.ctx.club_id)
        if self.ctx.actor.is_admin:
            return stmt
        return scoped(stmt.where(Athlete.deleted_at.is_(None)), self.ctx)

    def _people(self, ids: Iterable[str], names_only: bool = False) -> dict[str, Athlete]:
        wanted = set(ids)
        if not wanted:
            return {}
        stmt = self._visible_athletes().where(Athlete.id.in_(wanted))
        if names_only:
            stmt = stmt.options(*NAMES_ONLY)
        return {a.id: a for a in self.session.scalars(stmt)}

    def _receivers(self) -> Select[Any]:
        """Whom the viewer may give a thing to: the athletes who have not left."""
        return self._visible_athletes().where(
            Athlete.deleted_at.is_(None), Athlete.status != AthleteStatus.LEFT.value
        )

    def athletes(self) -> list[Athlete]:
        return list(self.session.scalars(self._receivers().order_by(Athlete.sort_name)))

    # ---- issues -------------------------------------------------------------------------

    def _issues(self) -> Select[Any]:
        visible = self._visible_athletes().with_only_columns(Athlete.id)
        return self.issues_repo.query().where(EquipmentIssue.athlete_id.in_(visible))

    def issues(
        self,
        *,
        status: str = "",
        athlete_id: str = "",
        item_id: str = "",
        limit: int = PAGE,
        names_only: bool = False,
    ) -> list[IssueRow]:
        """Visible issues: the open ones by the day of return, then the returned ones,
        the latest first. ``status`` ``open`` includes the overdue."""
        self._issue_right("read")
        if status and status not in ISSUE_STATUSES:
            raise ValidationFailed({"status": "athletes.error.choice"})
        stmt = self._in_order(self._issues(), status)
        if athlete_id:
            stmt = stmt.where(EquipmentIssue.athlete_id == athlete_id)
        if item_id:
            stmt = stmt.where(EquipmentIssue.item_id == item_id)
        return self.issue_rows(self.session.scalars(stmt.limit(limit)).all(), names_only)

    def _in_order(self, stmt: Select[Any], status: str) -> Select[Any]:
        if status == "returned":
            stmt = stmt.where(EquipmentIssue.returned_on.is_not(None))
        elif status:
            stmt = stmt.where(EquipmentIssue.returned_on.is_(None))
            if status == OVERDUE:
                stmt = stmt.where(EquipmentIssue.due_on < self.ctx.today())
        return stmt.order_by(
            EquipmentIssue.returned_on.is_not(None),
            EquipmentIssue.returned_on.desc().nulls_last(),
            EquipmentIssue.due_on.nulls_last(),
            EquipmentIssue.id,
        )

    def find_issues(
        self,
        *,
        status: str = "",
        q: str = "",
        kind: str = "",
        due: tuple[date | None, date | None] = (None, None),
        club: str = "",
        narrow: Select[tuple[str]] | None = None,
    ) -> list[str]:
        """The ids of the visible issues in the order of :meth:`issues`. ``q``: every word
        in the name of the athlete or in the thing (a deleted one too); ``due``: the days
        they are to be returned between; ``club``: the member club of the athlete;
        ``narrow``: the ids of the athletes to keep."""
        self._issue_right("read")
        stmt = self._in_order(self._issues(), status)
        first, last = due
        if first is not None:
            stmt = stmt.where(EquipmentIssue.due_on >= first)
        if last is not None:
            stmt = stmt.where(EquipmentIssue.due_on <= last)
        if club:
            members = select(Athlete.id).where(Athlete.member_club_id == club)
            stmt = stmt.where(EquipmentIssue.athlete_id.in_(members))
        if narrow is not None:
            stmt = stmt.where(EquipmentIssue.athlete_id.in_(narrow))
        rows = self.session.execute(
            stmt.with_only_columns(
                EquipmentIssue.id, EquipmentIssue.item_id, EquipmentIssue.athlete_id
            )
        ).all()
        if not q.strip() and not kind:
            return [r.id for r in rows]
        things = {
            i.id: i
            for i in self.session.scalars(
                select(EquipmentItem).where(EquipmentItem.club_id == self.ctx.club_id)
            )
            if not kind or i.kind == kind
        }
        found = people_and_things(self.session, self._visible_athletes(), self.perms, q)
        return [
            r.id
            for r in rows
            if r.item_id in things and found(r.athlete_id, *_texts(things[r.item_id]))
        ]

    def issue_kinds(self) -> list[str]:
        """The kinds of the things in the issues the viewer sees."""
        self._issue_right("read")
        items = self._issues().with_only_columns(EquipmentIssue.item_id)
        stmt = select(EquipmentItem.kind).where(
            EquipmentItem.club_id == self.ctx.club_id, EquipmentItem.id.in_(items)
        )
        used = set(self.session.scalars(stmt.distinct()))
        return [k for k in KINDS if k in used]

    def issues_by_ids(self, ids: Sequence[str]) -> list[IssueRow]:
        """Visible issues in the order of ``ids``."""
        rows: list[IssueRow] = []
        for i in range(0, len(ids), 500):
            part = ids[i : i + 500]
            by_id = {
                x.id: x
                for x in self.session.scalars(self._issues().where(EquipmentIssue.id.in_(part)))
            }
            rows += self.issue_rows(by_id[k] for k in part if k in by_id)
        return rows

    def issue_rows(
        self, found: Iterable[EquipmentIssue], names_only: bool = False
    ) -> list[IssueRow]:
        found = list(found)
        people = self._people((i.athlete_id for i in found), names_only)
        items = {
            i.id: i
            for i in self.session.scalars(
                # A deleted thing keeps its history.
                select(EquipmentItem).where(
                    EquipmentItem.club_id == self.ctx.club_id,
                    EquipmentItem.id.in_({i.item_id for i in found}),
                )
            )
        }
        staff = {
            uid: name or username
            for uid, name, username in self.session.execute(
                select(User.id, User.display_name, User.username).where(
                    User.id.in_({i.created_by for i in found if i.created_by}),
                    visible_users(self.ctx.actor),
                )
            )
        }
        today = self.ctx.today()
        return [
            IssueRow(
                i,
                items[i.item_id],
                people[i.athlete_id],
                issue_status(i, today),
                staff.get(i.created_by or ""),
            )
            for i in found
        ]

    def issue(self, issue_id: str) -> EquipmentIssue:
        self._issue_right("read")
        issue: EquipmentIssue | None = self.session.scalar(
            self._issues().where(EquipmentIssue.id == issue_id)
        )
        if issue is None:
            raise NotFound(issue_id)
        return issue

    def _day_or_today(self, c: Cleaner, raw: Mapping[str, Any], field: str) -> date:
        """The day sent, today when the field is left out; an emptied field is an error."""
        today = self.ctx.today()
        left_out = raw.get(field) is None
        return c.day(field, required=not left_out, not_future=today) or today

    def _clean_issue(self, raw: Mapping[str, Any], c: Cleaner) -> dict[str, Any]:
        issued = self._day_or_today(c, raw, "issued_on")
        due = c.day("due_on", required=True)
        if due is not None and due < issued:
            c.error("due_on", "equipment.error.due_before_issue")
        deposit = None
        if raw.get("deposit") not in (None, ""):
            deposit = parse_money(raw["deposit"])
            if deposit is None or not 0 <= deposit <= DEPOSIT_MAX:
                c.error("deposit", "equipment.error.deposit")
        return {
            "issued_on": issued,
            "due_on": due,
            "deposit": deposit or None,
            "currency": c.choice("currency", CURRENCIES) or "UAH",
            "note": c.long_text("note", NOTE_MAX),
        }

    def give(self, raw: Mapping[str, Any]) -> EquipmentIssue:
        """Give a thing to an athlete."""
        self._issue_right("create")
        c = Cleaner(raw, "equipment")
        item_id = c.text("item_id", 26, required=True)
        athlete_id = c.text("athlete_id", 26, required=True)
        if athlete_id:
            receiver = self._receivers().where(Athlete.id == athlete_id)
            if self.session.scalar(receiver) is None:
                c.error("athlete_id", "athletes.error.choice")
        values = self._clean_issue(raw, c)
        if (
            item_id
            and self.session.scalar(
                self.items_repo.query(include_deleted=False).where(EquipmentItem.id == item_id)
            )
            is None
        ):
            c.error("item_id", "athletes.error.choice")
        c.done()
        assert item_id is not None
        try:
            with savepoint(self.session):
                item = self._lock(item_id)
                self._refuse_conflict(item_id, values["issued_on"])
                if item.condition == LOST:
                    raise ValidationFailed({"item_id": "equipment.error.lost"})
                issue = self.issues_repo.add(
                    EquipmentIssue(item_id=item_id, athlete_id=athlete_id, **values)
                )
                self.session.flush()
        except IntegrityError:
            raise ValidationFailed({"item_id": TAKEN}) from None
        return issue

    def _refuse_conflict(self, item_id: str, start: date, skip: str | None = None) -> None:
        reason = conflict(self.session, item_id, start, None, skip=skip)
        if reason is not None:
            raise ValidationFailed({"item_id" if reason == TAKEN else "issued_on": reason})

    def _still_open(self, issue: EquipmentIssue, field: str) -> None:
        """Hold the thing and look again: another request may have closed the issue."""
        self._lock(issue.item_id)
        self.session.refresh(issue)
        if not issue.is_open or issue.deleted_at is not None:
            raise ValidationFailed({field: "equipment.error.already_returned"})

    def update_issue(self, issue: EquipmentIssue, raw: Mapping[str, Any]) -> EquipmentIssue:
        """Correct or extend an open issue (the dates, the deposit, the note)."""
        self._issue_right("update")
        kept = ("issued_on", "due_on", "deposit", "currency", "note")
        raw = {**{k: getattr(issue, k) for k in kept}, **_given(raw)}
        c = Cleaner(raw, "equipment")
        values = self._clean_issue(raw, c)
        c.done()
        with savepoint(self.session):
            self._still_open(issue, "_")
            self._refuse_conflict(issue.item_id, values["issued_on"], issue.id)
            self.issues_repo.update(issue, values)
            self.session.flush()
        return issue

    def take_back(self, issue: EquipmentIssue, raw: Mapping[str, Any]) -> EquipmentIssue:
        """The thing is back: the day and the condition, which becomes the thing's own. A
        lost thing is closed the same way, with the condition ``LOST``."""
        self._issue_right("update")
        c = Cleaner(raw, "equipment")
        day = self._day_or_today(c, raw, "returned_on")
        condition = c.choice("condition", CONDITIONS, required=True)
        if day < issue.issued_on:
            c.error("returned_on", "equipment.error.return_before_issue")
        c.done()
        with savepoint(self.session):
            self._still_open(issue, "_")
            self.issues_repo.update(issue, {"returned_on": day, "returned_condition": condition})
            self.items_repo.update(self._lock(issue.item_id), {"condition": condition})
            self.session.flush()
        return issue

    def delete_issue(self, issue: EquipmentIssue) -> None:
        """An issue recorded by mistake (administrators only); the thing is free again."""
        self.perms.require(f"{ISSUE}.delete")
        self.issues_repo.soft_delete(issue)
        self.session.flush()
