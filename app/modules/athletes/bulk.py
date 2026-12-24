"""Actions over many athletes at once («Дії» over the chosen athletes of the list).

The modules contribute the actions (``athlete.bulk_action``, :mod:`.extensions`); this
file does what is the same for all of them:

* **who may**: an action is offered with its own permission. "write" does it, "propose"
  sends one request about all the athletes to the administrators, who approve or reject
  it as a whole. There is no bulk deletion.
* **the confirmation** (``preview``): what changes for whom, how many, who is left out
  and why. Its ``fingerprint`` stands for everything the person was shown.
* **all or nothing** (``execute``): the plan is made again under the write lock. When it
  is not the one that was confirmed, nothing is changed (``BulkStale``) and the person
  looks again. An error in the middle undoes the whole action.
* **the journal**: one entry about the action (``bulk_update`` of ``athlete_batch``; for
  an approved request the entry of the approval) and one per athlete, before and after,
  each leading to the first.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.core.audit.service import audit_batch, record
from app.core.changes.handlers import ChangeHandler, DiffRow
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.ids import new_id
from app.core.models import ChangeRequest, ChangeStatus
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.search import translator
from app.core.tenancy import NotFound
from app.core.ui import module_hidden
from app.modules.athletes.extensions import (
    BULK_ACTIONS,
    SELECTION_LINKS,
    BulkAction,
    BulkChange,
    BulkPlan,
    BulkSkip,
    SelectionLink,
)
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import CORE, AthleteRepository

ENTITY = "athlete_batch"
MAX_ATHLETES = 500  # the limit of the personal selection as well


class BulkStale(Exception):
    """What was confirmed is not what would happen now: nothing was changed."""


@dataclass
class BulkPreview:
    """What the action would do now, for the confirmation."""

    action: BulkAction
    params: dict[str, Any]
    target: str
    decision: Decision
    plan: BulkPlan
    # Chosen athletes who are deleted or out of the person's reach: a number, no names.
    unavailable: int = 0

    @property
    def changes(self) -> list[BulkChange]:
        return self.plan.changes

    @property
    def skips(self) -> list[BulkSkip]:
        return self.plan.skips

    @property
    def proposes(self) -> bool:
        return self.decision == Decision.PROPOSE

    @property
    def fingerprint(self) -> str:
        shown = [
            self.action.key,
            self.params,
            self.target,
            self.decision.value,
            [[c.athlete.id, c.before, c.after] for c in self.changes],
            [[s.athlete.id, s.reason_key] for s in self.skips],
            self.unavailable,
        ]
        return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class BulkOutcome:
    changed: int
    skipped: int
    batch_id: str | None = None  # the action was done: its entry in the journal
    change: ChangeRequest | None = None  # it waits for a decision


@dataclass
class _Loaded:
    athletes: list[Athlete] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def _contributed[T](
    session: Session, ctx: ClubContext, point: str, kind: type[T], *, everybody: bool = False
) -> list[T]:
    """The contributions of the modules that are on; without ``everybody`` also on for
    the actor and not hidden from them."""
    access = ModuleAccess(session, ctx.club_id)
    found: list[T] = []
    for module, action in registry.extensions(point):
        if not isinstance(action, kind):
            raise TypeError(f"{module}: {point} items must be {kind.__name__}")
        if everybody:
            on = access.is_enabled(module)
        else:
            on = access.is_enabled(module, ctx.actor.role) and not module_hidden(
                session, ctx.actor, module
            )
        if on:
            found.append(action)
    return found


def _all_actions(
    session: Session, ctx: ClubContext, *, everybody: bool = False
) -> list[BulkAction]:
    # An abstract class: mypy wants a concrete one where a ``type[T]`` is expected.
    found = _contributed(session, ctx, BULK_ACTIONS, BulkAction, everybody=everybody)  # type: ignore[type-abstract]
    return sorted(found, key=lambda a: (a.order, a.key))


def selection_links(
    session: Session, ctx: ClubContext, perms: PermissionService
) -> list[SelectionLink]:
    """Where the actor may go with the chosen athletes."""
    if not ctx.actor.user_id or not perms.can_read(CORE):
        return []
    found = _contributed(session, ctx, SELECTION_LINKS, SelectionLink)
    return sorted(
        (
            link
            for link in found
            if perms.can(link.permission)
            or (link.proposes and perms.decision(link.permission) == Decision.PROPOSE)
        ),
        key=lambda a: (a.order, a.key),
    )


def bulk_actions(session: Session, ctx: ClubContext, perms: PermissionService) -> list[BulkAction]:
    """What the actor may do with the chosen athletes, at least as a proposal."""
    if not ctx.actor.user_id or not perms.can_read(CORE):
        return []
    return [
        a
        for a in _all_actions(session, ctx)
        if perms.decision(a.permission) in (Decision.ALLOW, Decision.PROPOSE)
    ]


def _load(session: Session, ctx: ClubContext, ids: Sequence[str], *, lock: bool = False) -> _Loaded:
    """The athletes the actor may see, in the order of ``ids``, and the ids of the rest."""
    wanted = list(dict.fromkeys(str(i) for i in ids if i))
    if len(wanted) > MAX_ATHLETES:
        raise ValidationFailed({"athlete_ids": "athletes.bulk.error.too_many"})
    if not wanted:
        return _Loaded()
    stmt = AthleteRepository(session, ctx).query().where(Athlete.id.in_(wanted))
    if lock:
        # In one order for everybody: two actions over the same people do not lock each
        # other out.
        stmt = stmt.order_by(Athlete.id).with_for_update(of=Athlete)
    found = {a.id: a for a in session.scalars(stmt).unique()}
    return _Loaded([found[i] for i in wanted if i in found], [i for i in wanted if i not in found])


def _apply(
    session: Session,
    ctx: ClubContext,
    action: BulkAction,
    plan: BulkPlan,
    params: Mapping[str, Any],
    batch_id: str,
) -> None:
    with audit_batch(session, ENTITY, batch_id):
        action.apply(session, ctx, plan, params)


class BulkService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        perms.require(f"{CORE}.read")
        self.session = session
        self.ctx = ctx
        self.perms = perms

    def actions(self) -> list[BulkAction]:
        return bulk_actions(self.session, self.ctx, self.perms)

    def action(self, key: str) -> BulkAction:
        action = next((a for a in _all_actions(self.session, self.ctx) if a.key == key), None)
        if action is None:
            raise NotFound(f"BulkAction {key}")
        if not self.ctx.actor.user_id:
            raise PermissionDenied(action.permission)
        self.perms.require(action.permission, allow_propose=True)
        return action

    def athletes(self, ids: Sequence[str]) -> list[Athlete]:
        return _load(self.session, self.ctx, ids).athletes

    def preview(
        self, key: str, ids: Sequence[str], raw: Mapping[str, Any], *, lock: bool = False
    ) -> BulkPreview:
        """What would happen, changing nothing. ``ValidationFailed`` for bad fields and
        for an empty choice."""
        action = self.action(key)
        params = action.clean(self.session, self.ctx, raw)
        loaded = _load(self.session, self.ctx, ids, lock=lock)
        if not loaded.athletes:
            raise ValidationFailed({"athlete_ids": "athletes.bulk.error.empty"})
        return BulkPreview(
            action=action,
            params=params,
            target=action.target(self.session, self.ctx, params, translator()),
            decision=self.perms.decision(action.permission),
            plan=action.plan(self.session, self.ctx, loaded.athletes, params),
            unavailable=len(loaded.missing),
        )

    def execute(
        self, key: str, ids: Sequence[str], raw: Mapping[str, Any], fingerprint: str | None
    ) -> BulkOutcome:
        """Do what was confirmed, or send it for approval; all or nothing. ``BulkStale``
        when it is no longer the same; the caller then rolls back. ``fingerprint`` None:
        nobody was asked, for one athlete on a page that shows the state itself. Does
        not commit."""
        with savepoint(self.session):  # takes the write lock before anything is read
            self.session.expire_all()
            self.perms = PermissionService(self.session, self.ctx.actor)
            seen = self.preview(key, ids, raw, lock=True)
            if fingerprint is not None and seen.fingerprint != fingerprint:
                raise BulkStale(key)
            if not seen.changes:
                raise ValidationFailed({"form": "athletes.bulk.error.nothing"})
            skipped = len(seen.skips) + seen.unavailable
            if seen.proposes:
                change = self._propose(seen)
                return BulkOutcome(len(seen.changes), skipped, change=change)
            batch_id = new_id()
            _apply(self.session, self.ctx, seen.action, seen.plan, seen.params, batch_id)
            record(
                self.session,
                "bulk_update",
                "athlete_batch",
                batch_id,
                changes={
                    "batch_action": [None, seen.action.key],
                    "batch_target": [None, seen.target],
                    "batch_count": [None, len(seen.changes)],
                    "batch_skipped": [None, skipped],
                    "athletes": [None, [c.athlete.id for c in seen.changes]],
                },
            )
            return BulkOutcome(len(seen.changes), skipped, batch_id=batch_id)

    def _propose(self, seen: BulkPreview) -> ChangeRequest:
        """One request about all of them. The payload is what people read; ``before``
        keeps what is needed to do it later: the parameters and each athlete's values
        when it was asked."""
        return ChangeRequestService(self.session, self.ctx).propose(
            ENTITY,
            "update",
            {
                "batch_action": seen.action.key,
                "batch_target": seen.target,
                "athletes": [c.athlete.id for c in seen.changes],
            },
            before={
                "params": seen.params,
                "states": {c.athlete.id: [c.before, c.after] for c in seen.changes},
            },
        )


# ---- the request of a coach ----------------------------------------------------------------


class BulkChangeHandler(ChangeHandler):
    """A bulk action that waits for an administrator: approved or rejected as a whole."""

    entity_type = ENTITY
    label_key = "entity.athlete_batch"
    section = "/athletes"
    row_head_key = "athletes.bulk.athlete"

    @staticmethod
    def _action(session: Session, ctx: ClubContext, cr: ChangeRequest) -> BulkAction | None:
        key = cr.payload.get("batch_action")
        return next((a for a in _all_actions(session, ctx, everybody=True) if a.key == key), None)

    @staticmethod
    def _known(cr: ChangeRequest) -> BulkAction | None:
        """The action also when its module is off now: a decided request keeps its name."""
        key = cr.payload.get("batch_action")
        return next((a for _m, a in registry.extensions(BULK_ACTIONS) if a.key == key), None)

    @staticmethod
    def _ids(cr: ChangeRequest) -> list[str]:
        return [str(i) for i in cr.payload.get("athletes") or []]

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        action = self._known(cr)
        name = translator().gettext(action.label_key if action else self.label_key)
        return f"{name}: {cr.payload.get('batch_target') or '\u2014'}"

    def caption(self, cr: ChangeRequest, t: Translator) -> str | None:
        return t.ngettext("athletes.list.count", len(self._ids(cr)))

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return {}

    def field_label_key(self, field: str) -> str:
        return f"athletes.bulk.field.{field}"

    def rows(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest, t: Translator
    ) -> list[DiffRow]:
        """A row per athlete: before, now and what is proposed; while it waits, also what
        stands in the way. An athlete out of the viewer's reach is not named."""
        ids = self._ids(cr)
        states = cr.before.get("states") or {}
        pending = cr.status == ChangeStatus.PENDING.value
        action = self._known(cr)
        repo = AthleteRepository(session, ctx)
        people = {
            a.id: a
            for a in session.scalars(
                repo.query(include_deleted=True).where(Athlete.id.in_(ids))
            ).unique()
        }
        now: dict[str, tuple[Any, Any]] = {}
        problems: dict[str, str] = {}
        if pending:
            now, problems = self._now(session, ctx, cr, people)

        def show(value: Any) -> str:
            return action.show(session, ctx, value, t) if action else "\u2014"

        out = []
        for i in ids:
            before, after = (states.get(i) or [None, None])[:2]
            current, proposed = now.get(i, (before, after))
            person = people.get(i)
            out.append(
                DiffRow(
                    field=i,
                    label=person.full_name if person else t.gettext("athletes.bulk.no_athlete"),
                    before=show(before),
                    current=show(current),
                    proposed=show(proposed),
                    problem=t.gettext(problems[i]) if i in problems else "",
                )
            )
        return out

    def _now(
        self,
        session: Session,
        ctx: ClubContext,
        cr: ChangeRequest,
        people: Mapping[str, Athlete],
    ) -> tuple[dict[str, tuple[Any, Any]], dict[str, str]]:
        """(value now, value after the approval) and the obstacles, by athlete."""
        ids = self._ids(cr)
        problems = {
            i: "athletes.bulk.skip.deleted" for i in ids if i in people and people[i].deleted_at
        }
        problems.update({i: "athletes.bulk.skip.unavailable" for i in ids if i not in people})
        action = self._action(session, ctx, cr)
        if action is None:
            return {}, dict.fromkeys(ids, "athletes.bulk.error.action_off")
        alive = [people[i] for i in ids if i not in problems]
        try:
            params = action.clean(session, ctx, cr.before.get("params") or {})
            plan = action.plan(session, ctx, alive, params)
        except ValidationFailed as e:
            return {}, dict.fromkeys(ids, next(iter(e.errors.values())))
        states = cr.before.get("states") or {}
        now = {c.athlete.id: (c.before, c.after) for c in plan.changes}
        for skip in plan.skips:
            i = skip.athlete.id
            if skip.settled:  # somebody has done it already
                after = (states.get(i) or [None, None])[1]
                now[i] = (after, after)
            else:
                problems[i] = skip.reason_key
        return now, problems

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        """Every athlete of the request or none: a deleted athlete, a full group or a
        changed card refuses the whole of it, and the request goes on waiting."""
        action = self._action(session, ctx, cr)
        if action is None:
            raise ValidationFailed({"form": "athletes.bulk.error.action_off"})
        with savepoint(session):
            session.expire_all()
            if cr.status != ChangeStatus.PENDING.value:  # decided while we waited
                raise ValidationFailed({"form": "athletes.bulk.error.decided"})
            loaded = _load(session, ctx, self._ids(cr), lock=True)
            if loaded.missing:
                raise ValidationFailed({"form": "athletes.bulk.error.gone"})
            params = action.clean(session, ctx, cr.before.get("params") or {})
            plan = action.plan(session, ctx, loaded.athletes, params)
            obstacles = {s.reason_key: s.reason_key for s in plan.skips if not s.settled}
            if obstacles:
                raise ValidationFailed({"form": "athletes.bulk.error.not_all", **obstacles})
            if not plan.changes:
                raise ValidationFailed({"form": "athletes.bulk.error.nothing"})
            # The entry of the approval is the one about the whole action.
            _apply(session, ctx, action, plan, params, cr.id)
        return cr.id
