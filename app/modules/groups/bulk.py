"""The bulk action «Змінити групу» (``athlete.bulk_action`` of the athletes module): the
chosen athletes move to one group, or are added to it.

The rules are those of the group's own page: only active athletes of the group's member
club, never over the limit of places, and whoever waits for a place already comes first.
Whoever does not fit is left alone, or waits in the queue and keeps the groups he has.
Moving out of a group with a limit frees a place there, and its queue moves in, once per
group. Whoever moves also leaves the queues of the other groups: otherwise a place freed
by the same action would bring him back at once."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.service import described_by_hand, record
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.modules.athletes.extensions import (
    BulkAction,
    BulkChange,
    BulkPlan,
    BulkSkip,
    named_once,
)
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.groups import waitlist
from app.modules.groups.models import TrainingGroup, TrainingGroupMember, WaitlistEntry
from app.modules.groups.service import GROUP, GroupService

MODES = ("move", "add")
OVERFLOW = ("skip", "queue")
# Written by hand, one entry per athlete, instead of one per membership.
_TABLES = ("training_group_member", "training_group_waitlist")


def _service(session: Session, ctx: ClubContext) -> GroupService:
    return GroupService(session, ctx, PermissionService(session, ctx.actor))


def _memberships(
    session: Session, ctx: ClubContext, group: TrainingGroup, athletes: Sequence[Athlete]
) -> dict[str, dict[str, TrainingGroupMember]]:
    """athlete id -> group id -> the current membership, in the groups of the member club
    of ``group`` (switched-off groups too)."""
    rows = session.execute(
        select(TrainingGroupMember, TrainingGroup.name)
        .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
        .where(
            TrainingGroupMember.club_id == ctx.club_id,
            TrainingGroupMember.athlete_id.in_([a.id for a in athletes]),
            TrainingGroupMember.deleted_at.is_(None),
            TrainingGroupMember.left_on.is_(None),
            TrainingGroup.deleted_at.is_(None),
            TrainingGroup.member_club_id == group.member_club_id,
        )
        .order_by(TrainingGroup.name, TrainingGroup.id)
    )
    found: dict[str, dict[str, TrainingGroupMember]] = {}
    for member, _name in rows:
        found.setdefault(member.athlete_id, {})[member.group_id] = member
    return found


def _waits(
    session: Session, ctx: ClubContext, group: TrainingGroup, athletes: Sequence[Athlete]
) -> dict[str, dict[str, WaitlistEntry]]:
    """athlete id -> group id -> the place in a queue, in the groups of the member club
    of ``group``."""
    rows = session.execute(
        select(WaitlistEntry, TrainingGroup.name)
        .join(TrainingGroup, TrainingGroup.id == WaitlistEntry.group_id)
        .where(
            WaitlistEntry.club_id == ctx.club_id,
            WaitlistEntry.athlete_id.in_([a.id for a in athletes]),
            WaitlistEntry.deleted_at.is_(None),
            WaitlistEntry.ended_on.is_(None),
            TrainingGroup.deleted_at.is_(None),
            TrainingGroup.member_club_id == group.member_club_id,
        )
        .order_by(TrainingGroup.name, TrainingGroup.id)
    )
    found: dict[str, dict[str, WaitlistEntry]] = {}
    for entry, _name in rows:
        found.setdefault(entry.athlete_id, {})[entry.group_id] = entry
    return found


def _state(groups: Sequence[str], waits: Sequence[str]) -> dict[str, Any]:
    """A value of the plan: the groups the athlete trains in and those he waits for."""
    return {"groups": list(groups), "waits": list(waits)}


class GroupAction(BulkAction):
    key = "group"
    label_key = "groups.bulk.label"
    icon = "users"
    permission = f"{GROUP}.update"
    order = 10
    template = "groups/_bulk_group.html"

    def context(self, session: Session, ctx: ClubContext) -> dict[str, Any]:
        svc = _service(session, ctx)
        groups = svc.groups()
        clubs = {c.id: c for c in svc.clubs()}
        return {
            "groups": [(g, clubs.get(g.member_club_id)) for g in groups],
            "places": svc.places(groups),
            "many_clubs": len({g.member_club_id for g in groups}) > 1,
        }

    def clean(self, session: Session, ctx: ClubContext, raw: Mapping[str, Any]) -> dict[str, Any]:
        errors: dict[str, str] = {}
        group_id = str(raw.get("group_id") or "")
        if not group_id:
            errors["group_id"] = "groups.bulk.error.pick"
        elif self._group(session, ctx, group_id) is None:
            errors["group_id"] = "groups.bulk.error.group"
        mode = str(raw.get("mode") or MODES[0])
        if mode not in MODES:
            errors["mode"] = "groups.bulk.error.mode"
        overflow = str(raw.get("overflow") or OVERFLOW[0])
        if overflow not in OVERFLOW:
            errors["overflow"] = "groups.bulk.error.overflow"
        if errors:
            raise ValidationFailed(errors)
        return {"group_id": group_id, "mode": mode, "overflow": overflow}

    @staticmethod
    def _group(session: Session, ctx: ClubContext, group_id: str) -> TrainingGroup | None:
        """A group that trains, within the actor's member clubs."""
        try:
            group = _service(session, ctx).get(group_id)
        except NotFound:
            return None
        return group if group.is_active else None

    def _target(
        self, session: Session, ctx: ClubContext, params: Mapping[str, Any]
    ) -> TrainingGroup:
        group = self._group(session, ctx, str(params["group_id"]))
        if group is None:
            raise ValidationFailed({"group_id": "groups.bulk.error.group"})
        return group

    def target(
        self, session: Session, ctx: ClubContext, params: Mapping[str, Any], t: Translator
    ) -> str:
        return self._target(session, ctx, params).name

    def plan(
        self,
        session: Session,
        ctx: ClubContext,
        athletes: Sequence[Athlete],
        params: Mapping[str, Any],
    ) -> BulkPlan:
        group = self._target(session, ctx, params)
        move, queue = params["mode"] == "move", params["overflow"] == "queue"
        now = _memberships(session, ctx, group, athletes)
        queues = _waits(session, ctx, group, athletes)
        # Whoever waits and has a place already moves in first (``GroupService.settle``).
        waiting = [a.id for _e, a in waitlist.queue(session, ctx.club_id, group.id)]
        free: int | None = None
        if group.capacity is not None:
            held = waitlist.taken(session, ctx.club_id, [group.id]).get(group.id, 0)
            free = max(group.capacity - held, 0)
        entering = set(waiting if free is None else waiting[:free])
        if free is not None:
            free -= len(entering)
        plan = BulkPlan()
        for a in athletes:
            mine = list(now.get(a.id, {}))
            waits = list(queues.get(a.id, {}))
            before = _state(mine, waits)
            others = [g for g in mine if g != group.id]
            if a.member_club_id != group.member_club_id:
                plan.skips.append(BulkSkip(a, "groups.bulk.skip.club"))
                continue
            if a.status != AthleteStatus.ACTIVE.value:
                plan.skips.append(BulkSkip(a, "groups.bulk.skip.not_active"))
                continue
            other_waits = [g for g in waits if g != group.id]
            after = _state([group.id], []) if move else _state([*others, group.id], other_waits)
            if group.id in mine:
                if move and (others or other_waits):
                    plan.changes.append(BulkChange(a, before, after))
                else:
                    plan.skips.append(BulkSkip(a, "groups.bulk.skip.already", settled=True))
                continue
            if a.id not in entering and free is not None:
                if free <= 0:
                    if not queue:
                        plan.skips.append(BulkSkip(a, "groups.bulk.skip.no_place"))
                    elif group.id in waits:
                        plan.skips.append(BulkSkip(a, "groups.bulk.skip.waits", settled=True))
                    else:
                        plan.changes.append(BulkChange(a, before, _state(mine, [*waits, group.id])))
                    continue
                free -= 1
            plan.changes.append(BulkChange(a, before, after))
        return plan

    def apply(
        self, session: Session, ctx: ClubContext, plan: BulkPlan, params: Mapping[str, Any]
    ) -> None:
        svc = _service(session, ctx)
        group = self._target(session, ctx, params)
        today = ctx.today()
        svc.settle(group, today)  # the queue goes first, with entries of its own
        if group.capacity is not None:
            # Places held by people who left the club: theirs, not of the chosen ones.
            waitlist.release_gone(session, ctx.club_id, today, group_id=group.id)
        enter = [c for c in plan.changes if group.id in c.after["groups"]]
        wait = [c for c in plan.changes if group.id in c.after["waits"]]
        athletes = [c.athlete for c in plan.changes]
        athlete_ids = [a.id for a in athletes]
        members = _memberships(session, ctx, group, athletes)
        queues = _waits(session, ctx, group, athletes)
        left: set[str] = set()
        left_queues: set[str] = set()
        with described_by_hand(session, *_TABLES, column="athlete_id", values=athlete_ids):
            if enter:
                svc.add_members(group, [c.athlete.id for c in enter], today)
            for change in enter:
                for group_id, member in members.get(change.athlete.id, {}).items():
                    if group_id not in change.after["groups"]:
                        member.left_on = today
                        left.add(group_id)
                for group_id, entry in queues.get(change.athlete.id, {}).items():
                    if group_id != group.id and group_id not in change.after["waits"]:
                        waitlist.end(entry, today, waitlist.REMOVED)
                        left_queues.add(group_id)
            if wait:
                svc.add_waiting(group, [c.athlete.id for c in wait], None, today)
        for group_id in sorted(left_queues):
            waitlist.renumber(session, ctx.club_id, group_id)
        names = _names(session, ctx, plan)
        for change in plan.changes:
            record(
                session,
                "update",
                "athlete",
                change.athlete.id,
                changes={
                    # The names, not the ids: the journal is read by people, also when
                    # the group is gone. ``_``: kept, not shown as a row.
                    "groups": [
                        _named(change.before["groups"], names),
                        _named(change.after["groups"], names),
                    ],
                    "_group_ids": [change.before["groups"], change.after["groups"]],
                    **(
                        {
                            "group_queue": [
                                _named(change.before["waits"], names),
                                _named(change.after["waits"], names),
                            ]
                        }
                        if change.before["waits"] != change.after["waits"]
                        else {}
                    ),
                },
            )
        session.flush()
        # The places that became free go to those who wait there.
        for group_id in sorted(left):
            waitlist.place_freed(session, ctx.club_id, svc.repo.get(group_id), today)

    def show(self, session: Session, ctx: ClubContext, value: Any, t: Translator) -> str:
        if not isinstance(value, Mapping):
            return "\u2014"
        text = self._list(session, ctx, value.get("groups"), t) or t.gettext("groups.bulk.none")
        queues = self._list(session, ctx, value.get("waits"), t)
        return t.gettext("groups.bulk.waits", groups=text, queues=queues) if queues else text

    @staticmethod
    def _list(session: Session, ctx: ClubContext, ids: Any, t: Translator) -> str:
        known = named_once(session, TrainingGroup, ctx.club_id, ids or [])
        return ", ".join(known.get(i) or t.gettext("groups.bulk.gone") for i in ids or [])


def _names(session: Session, ctx: ClubContext, plan: BulkPlan) -> dict[str, str]:
    ids = {
        g for c in plan.changes for v in (c.before, c.after) for g in (*v["groups"], *v["waits"])
    }
    rows = session.execute(
        select(TrainingGroup.id, TrainingGroup.name).where(
            TrainingGroup.club_id == ctx.club_id, TrainingGroup.id.in_(ids)
        )
    )
    return {gid: name for gid, name in rows}


def _named(ids: Sequence[str], names: Mapping[str, str]) -> list[str]:
    return [names[g] for g in ids if g in names]
