"""The sections the summary module contributes itself: athletes, attendance and money.

Attendance and money read other modules that the summary does not depend on: their code
is imported only when the section is built, which happens only while the module is
installed and switched on (``SummarySection.requires``).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import ColumnElement, String, and_, select
from sqlalchemy.orm import Session

from app.core import clock
from app.core.audit.retention import AuditKeep
from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import AuditLog
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.service import CORE, AthleteRepository
from app.modules.summary.extensions import SectionData, SummarySection
from app.modules.summary.service import (
    add_months,
    aware,
    club_zone,
    figure,
    module_on,
    month_bounds,
    offered_months,
)

ATHLETE_ENTITY = "athlete"  # the entity type of athletes in the core change log
ACTIVE = AthleteStatus.ACTIVE.value
LEFT = AthleteStatus.LEFT.value
# The trials module and its resource, by name: the summary does not depend on it.
TRIALS_MODULE = "trials"
TRIAL = "trial"


# ---- athletes -----------------------------------------------------------------------------


def _status_changes(
    session: Session, ctx: ClubContext, ids: set[str]
) -> dict[str, list[tuple[datetime, str | None, str | None, str]]]:
    """Every change of an athlete's status in the change log: (moment, before, after,
    action) per athlete, oldest first. Only the athletes of ``ids`` (the visible ones)."""
    rows = session.execute(
        select(AuditLog.entity_id, AuditLog.created_at, AuditLog.changes, AuditLog.action)
        .where(
            AuditLog.club_id == ctx.club_id,
            AuditLog.entity_type == ATHLETE_ENTITY,
            # A cheap first sieve; the key is checked again below.
            AuditLog.changes.cast(String).like('%"status"%'),
        )
        .order_by(AuditLog.created_at, AuditLog.id)
    ).all()
    out: dict[str, list[tuple[datetime, str | None, str | None, str]]] = defaultdict(list)
    for entity_id, moment, changes, action in rows:
        if entity_id not in ids or not isinstance(changes, dict):
            continue
        pair = changes.get("status")
        if not isinstance(pair, list) or len(pair) != 2:
            continue
        out[entity_id].append((aware(moment), pair[0], pair[1], action))
    return out


def _kept_status_changes(session: Session, club_id: str, today: date) -> ColumnElement[bool]:
    """The entries ``_status_changes`` still needs (extension point ``audit.keep``): the
    changes of status of the club's athletes since the earliest month the page offers, and
    the one before it that the figures are compared with."""
    first = add_months(offered_months(today)[-1], -1)
    start, _ = month_bounds(clock.club_timezone(session, club_id), first)
    return and_(
        AuditLog.club_id == club_id,
        AuditLog.entity_type == ATHLETE_ENTITY,
        # A new card's entry and a removed one's say nothing about a change.
        AuditLog.action.not_in(("create", "purge")),
        AuditLog.created_at >= start,
        AuditLog.changes.cast(String).like('%"status"%'),
        AuditLog.entity_id.in_(select(Athlete.id).where(Athlete.club_id == club_id)),
    )


AUDIT_KEEP = AuditKeep("summary.athletes", _kept_status_changes)


def _status_at(
    current: str, changes: list[tuple[datetime, str | None, str | None, str]], moment: datetime
) -> str:
    """The athlete's status at ``moment``: what the first change after it found, else
    the status of today."""
    for when, before, _after, _action in changes:
        if when >= moment and before is not None:
            return before
    return current


def athletes(session: Session, ctx: ClubContext, first: date) -> SectionData | None:
    """Active at the end of the month, new (created in the month) and left (their status
    became «Вибув» in the month, by the change log); each with the month before. Only
    athletes the viewer may see and that are not deleted.

    ``trial_new``: of the new ones, those the trials list «Лише новачки» of the month
    shows (only for a viewer who may read trials while that module is on). It counts
    only athletes also counted in ``new``, so it is never larger: a newcomer whose card
    was added in another month (a first contact entered later, an import) is in the
    linked trials list but not in this figure."""
    zone = club_zone(session, ctx)
    start, end = month_bounds(zone, first)
    prev_start, _ = month_bounds(zone, add_months(first, -1))
    rows = session.execute(
        AthleteRepository(session, ctx)
        .query()
        .with_only_columns(Athlete.id, Athlete.status, Athlete.created_at)
    ).all()
    created = {a_id: aware(at) for a_id, _status, at in rows}
    current = {a_id: status for a_id, status, _at in rows}
    changes = _status_changes(session, ctx, set(created))

    def active_at(moment: datetime) -> int:
        return sum(
            1
            for a_id, at in created.items()
            if at < moment and _status_at(current[a_id], changes.get(a_id, []), moment) == ACTIVE
        )

    def new_in(lo: datetime, hi: datetime) -> int:
        return sum(1 for at in created.values() if lo <= at < hi)

    def left_in(lo: datetime, hi: datetime) -> int:
        return sum(
            1
            for items in changes.values()
            if any(
                action == "update" and after == LEFT and before != LEFT and lo <= when < hi
                for when, before, after, action in items
            )
        )

    data = {
        "active": figure(active_at(end), active_at(start)),
        "new": figure(new_in(start, end), new_in(prev_start, start)),
        "left": figure(left_in(start, end), left_in(prev_start, start)),
    }
    # Hidden only when both months are empty: a drop to 0 is still news.
    if not any(fig["value"] or fig["previous"] for fig in data.values()):
        return None
    perms = PermissionService(session, ctx.actor)
    may_list = perms.can_read(CORE)
    trials_on = trials_visible(session, ctx, perms)
    data["trial_new"] = None
    if trials_on:

        def created_in(lo: datetime, hi: datetime) -> set[str]:
            return {a_id for a_id, at in created.items() if lo <= at < hi}

        data["trial_new"] = figure(
            len(_trial_newcomers(session, ctx, first) & created_in(start, end)),
            len(
                _trial_newcomers(session, ctx, add_months(first, -1))
                & created_in(prev_start, start)
            ),
        )
    data["links"] = {
        "active": f"/athletes?status={ACTIVE}" if may_list else None,
        # The athletes list has no filter by the day a card was added.
        "new": "/athletes" if may_list else None,
        "trial_new": newcomers_link(first) if trials_on else None,
        "left": f"/athletes?status={LEFT}&left=1" if may_list else None,
    }
    return data


def trials_visible(session: Session, ctx: ClubContext, perms: PermissionService) -> bool:
    """The viewer may read trials while the trials module is on for them."""
    return module_on(session, ctx, TRIALS_MODULE) and perms.can_read(TRIAL)


def _trial_newcomers(session: Session, ctx: ClubContext, first: date) -> set[str]:
    """The athletes of the trials list «Лише новачки» of the month: the same rule and the
    same scope as that list (read only when the trials module is on for the viewer)."""
    from app.modules.trials.service import TrialFilter, TrialService

    last = add_months(first, 1) - timedelta(days=1)
    rows = TrialService(session, ctx).rows(TrialFilter(first, last, newcomers=True))
    return {row.athlete.id for row in rows}


def newcomers_link(first: date) -> str:
    """The trials list of the month's newcomers (the people who first came for a trial
    this month)."""
    last = add_months(first, 1) - timedelta(days=1)
    return f"/trials?from={first.isoformat()}&to={last.isoformat()}&newcomers=1"


def athletes_lines(data: SectionData, t: Translator) -> list[str]:
    return [
        _line(t, "summary.athletes.active", data["active"]),
        _line(t, "summary.athletes.new", data["new"]),
        *(
            [t.gettext("summary.athletes.from_trials_line", value=data["trial_new"]["value"])]
            if data.get("trial_new")
            else []
        ),
        _line(t, "summary.athletes.left", data["left"]),
    ]


# ---- attendance ---------------------------------------------------------------------------


def attendance(session: Session, ctx: ClubContext, first: date) -> SectionData | None:
    from app.modules.summary import attendance_figures

    return attendance_figures.build(session, ctx, first)


def attendance_lines(data: SectionData, t: Translator) -> list[str]:
    return [
        _line(t, "summary.attendance.trainings", data["trainings"]),
        _line(t, "summary.attendance.present", data["present"]),
        t.gettext("summary.attendance.average_line", value=data["average"]),
    ]


# ---- money --------------------------------------------------------------------------------


def money(session: Session, ctx: ClubContext, first: date) -> SectionData | None:
    from app.modules.summary import money_figures

    return money_figures.build(session, ctx, first)


def money_lines(data: SectionData, t: Translator) -> list[str]:
    return [
        t.gettext(
            "summary.money.received_line",
            value=data["display"]["received"],
            previous=data["display"]["previous"],
        ),
        t.gettext("summary.money.debt_line", value=data["display"]["debt"]),
    ]


def _line(t: Translator, key: str, fig: dict[str, int]) -> str:
    return t.gettext(
        "summary.line", label=t.gettext(key), value=fig["value"], previous=fig["previous"]
    )


SECTIONS = [
    SummarySection(
        "athletes",
        "summary.athletes.title",
        "summary/_athletes.html",
        athletes,
        athletes_lines,
        order=10,
        icon="users",
    ),
    SummarySection(
        "attendance",
        "summary.attendance.title",
        "summary/_attendance.html",
        attendance,
        attendance_lines,
        order=20,
        icon="check",
        requires=("attendance",),
    ),
    SummarySection(
        "money",
        "summary.money.title",
        "summary/_money.html",
        money,
        money_lines,
        order=30,
        icon="wallet",
        requires=("membership",),
    ),
]
