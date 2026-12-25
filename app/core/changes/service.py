"""Propose / review / approve / reject workflow for change requests. Administrators
decide every request; a request that names a ``decide_permission`` may also be decided
by a coach who holds it, for the records the handler lets that coach decide."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, and_, false, func, or_, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.changes.handlers import ChangeHandler, DiffRow, handlers
from app.core.clock import club_timezone
from app.core.context import Actor, ClubContext
from app.core.db import begin_write, utcnow
from app.core.errors import NeedsConfirmation
from app.core.events.bus import DomainEvent, bus
from app.core.i18n import Translator
from app.core.models import STAFF_ROLES, ChangeRequest, ChangeStatus, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.search import matches, words
from app.core.tenancy import NotFound
from app.core.ui import blocked_request


@dataclass(frozen=True, kw_only=True)
class ChangeProposed(DomainEvent):
    change_id: str
    entity_type: str
    entity_id: str | None


@dataclass(frozen=True, kw_only=True)
class ChangeDecided(DomainEvent):
    change_id: str
    entity_type: str
    entity_id: str | None
    approved: bool
    requested_by: str | None


@dataclass
class ChangeView:
    cr: ChangeRequest
    kind: str
    title: str
    url: str | None
    rows: list[DiffRow] = field(default_factory=list)
    row_head_key: str = "admin.audit.field"
    caption: str | None = None  # instead of the number of fields
    # A pending request that will not be applied: why its author may not ask for it any
    # more, in words (``author_lost_right``). It can only be closed.
    lapsed: str | None = None
    # A mark by the author for whoever decides (a message key, ``change.author_notes``).
    author_note: str | None = None

    @property
    def has_conflict(self) -> bool:
        return any(r.conflict for r in self.rows)


@dataclass(frozen=True)
class ChangeBrief:
    """A request as a line of the list: its values are not put into words."""

    cr: ChangeRequest
    kind: str
    title: str
    caption: str | None
    fields: int
    has_conflict: bool
    lapsed: str | None
    author_note: str | None


class AlreadyDecided(NotFound):
    """The request is not pending any more: decided or withdrawn, say, in another tab.
    A 404 in the API, as before; the pages say what happened."""


# A module that files requests on behalf of accounts whose right to ask can end (a
# parent's cabinet) contributes ``(session, ctx, change requests) -> dict[id, reason]``
# here: why, in words for the staff, the author may not ask for this any more; a request
# whose author still may is left out. A list asks once for all.
AUTHOR_CHECK_EXTENSION_POINT = "change.author_check"


# ...and ``(session, ctx, change requests) -> dict[id, message key]`` here: a mark shown by
# the author to whoever decides (who sent it, when that matters). A list asks once for all.
AUTHOR_NOTES_EXTENSION_POINT = "change.author_notes"


class AuthorLostRight(AlreadyDecided):
    """The author of the request lost the right to ask for it after filing it. The
    request was closed (withdrawn) with ``note`` instead of being applied, and that is
    committed. Code that knows only :class:`AlreadyDecided` treats it as decided."""

    def __init__(self, change_id: str, note: str) -> None:
        super().__init__(f"ChangeRequest {change_id}: the author lost the right to ask")
        self.note = note


class ChangeRequestService:
    PAGE_SIZE = 30

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)

    # ---- proposing (the caller checks that the actor may propose this) ----------------

    def propose(
        self,
        entity_type: str,
        action: str,
        payload: dict[str, Any],
        *,
        before: dict[str, Any] | None = None,
        entity_id: str | None = None,
        summary: str | None = None,
        decide_permission: str | None = None,
    ) -> ChangeRequest:
        """``decide_permission``: a permission whose holders may decide the request
        besides the administrators (within what the handler's ``decidable`` allows)."""
        if handlers.get(entity_type) is None:
            raise ValueError(f"No change handler for {entity_type}")
        actor = self.ctx.actor
        cr = ChangeRequest(
            club_id=self.ctx.club_id,
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            payload=payload,
            before=before or {},
            summary=summary,
            decide_permission=decide_permission,
            status=ChangeStatus.PENDING.value,
            requested_by=actor.user_id,
            requested_by_name=actor.display_name,
            requested_at=utcnow(),
        )
        self.session.add(cr)
        self.session.flush()
        record(
            self.session,
            "propose",
            entity_type,
            entity_id,
            summary=f"change_request:{cr.id}",
            changes={k: [(before or {}).get(k), v] for k, v in payload.items()},
        )
        bus.publish(
            self.session,
            ChangeProposed(
                club_id=self.ctx.club_id,
                actor_id=actor.user_id,
                change_id=cr.id,
                entity_type=entity_type,
                entity_id=entity_id,
            ),
        )
        return cr

    # ---- queries ----------------------------------------------------------------------

    def _decidable(self) -> ColumnElement[bool]:
        """Requests of other people this non-admin actor may decide: those that name a
        permission the actor holds, among the records the handler lets them decide."""
        actor = self.ctx.actor
        if actor.role != Role.COACH or not actor.user_id:
            return false()
        named = self.session.scalars(
            select(ChangeRequest.decide_permission)
            .where(
                ChangeRequest.club_id == self.ctx.club_id,
                ChangeRequest.decide_permission.is_not(None),
            )
            .distinct()
        )
        held = [p for p in named if p and self.perms.can(p)]
        if not held:
            return false()
        # A module that is switched off for the coach, or whose pages the administrator
        # hid from the coach, gives nothing to decide: its records are closed to them.
        access = ModuleAccess(self.session, self.ctx.club_id)
        scopes = [
            and_(ChangeRequest.entity_type == h.entity_type, cond)
            for module, h in handlers.items()
            if access.is_enabled(module, actor.role)
            and not blocked_request(self.session, actor, module, h.section or "")
            for cond in (h.decidable(self.session, self.ctx),)
            if cond is not None
        ]
        if not scopes:
            return false()
        return and_(
            ChangeRequest.decide_permission.in_(held),
            ChangeRequest.requested_by != actor.user_id,
            or_(*scopes),
        )

    @staticmethod
    def _known() -> ColumnElement[bool]:
        return ChangeRequest.entity_type.in_([h.entity_type for h in handlers.all()])

    def _base(self) -> Any:
        # A request about something the program no longer knows cannot be shown or decided.
        stmt = select(ChangeRequest).where(ChangeRequest.club_id == self.ctx.club_id, self._known())
        if not self.ctx.actor.is_admin:
            stmt = stmt.where(
                or_(ChangeRequest.requested_by == self.ctx.actor.user_id, self._decidable())
            )
        return stmt

    def can_decide(self, cr: ChangeRequest) -> bool:
        """An administrator decides everything; a coach what ``_decidable`` selects.
        Nobody else decides, and never their own request."""
        if cr.club_id != self.ctx.club_id:
            return False
        if self.ctx.actor.is_admin:
            return True
        found = self.session.scalar(
            select(ChangeRequest.id).where(
                ChangeRequest.id == cr.id,
                ChangeRequest.club_id == self.ctx.club_id,
                self._decidable(),
            )
        )
        return found is not None

    def waiting(self) -> tuple[int, int]:
        """Pending requests: (waiting for this actor's decision, the actor's own)."""
        base = select(func.count(ChangeRequest.id)).where(
            ChangeRequest.club_id == self.ctx.club_id,
            ChangeRequest.status == ChangeStatus.PENDING.value,
            self._known(),
        )
        if self.ctx.actor.is_admin:
            return int(self.session.scalar(base) or 0), 0
        mine = base.where(ChangeRequest.requested_by == self.ctx.actor.user_id)
        to_decide = base.where(self._decidable())
        return int(self.session.scalar(to_decide) or 0), int(self.session.scalar(mine) or 0)

    def count_pending(self, *where: ColumnElement[bool]) -> int:
        """Pending requests this actor may see (``_base``) that match ``where``."""
        stmt = self._base().where(ChangeRequest.status == ChangeStatus.PENDING.value, *where)
        return int(self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

    def list(
        self, status: str | None = None, *, page: int = 1, entity_id: str | None = None
    ) -> tuple[Sequence[ChangeRequest], int]:
        stmt = self._base()
        if status:
            stmt = stmt.where(ChangeRequest.status == status)
        if entity_id:
            stmt = stmt.where(ChangeRequest.entity_id == entity_id)
        total = int(self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        rows = self.session.scalars(
            stmt.order_by(ChangeRequest.requested_at.desc())
            .limit(self.PAGE_SIZE)
            .offset((page - 1) * self.PAGE_SIZE)
        ).all()
        return rows, total

    def kinds(self) -> dict[str, str]:
        """Entity types of the requests the actor sees, with the message key of each."""
        found = self._base().with_only_columns(ChangeRequest.entity_type).distinct()
        labels = {h.entity_type: h.label_key for h in handlers.all()}
        return {k: labels[k] for k in sorted(self.session.scalars(found)) if k in labels}

    def found(self, status: str | None, kind: str = "", q: str = "") -> Sequence[str]:
        """Ids of the requests the actor sees, the latest first. ``q``: words of what the
        request is about, as the list names it for the actor, or of its author's name."""
        stmt = self._base().order_by(ChangeRequest.requested_at.desc(), ChangeRequest.id.desc())
        if status:
            stmt = stmt.where(ChangeRequest.status == status)
        if kind:
            stmt = stmt.where(ChangeRequest.entity_type == kind)
        if not q:
            return self.session.scalars(stmt.with_only_columns(ChangeRequest.id)).all()
        terms = words(q)
        rows = self.session.scalars(stmt).all() if terms else []
        titles = self._titles(rows)
        return [cr.id for cr in rows if matches(terms, titles[cr.id], cr.requested_by_name)]

    def _titles(self, rows: Sequence[ChangeRequest]) -> dict[str, str]:
        """What the requests are about, asked once for every kind of them."""
        kinds: dict[str, list[ChangeRequest]] = {}
        for cr in rows:
            kinds.setdefault(cr.entity_type, []).append(cr)
        out: dict[str, str] = {}
        for of_kind in kinds.values():
            out.update(self._handler(of_kind[0]).titles(self.session, self.ctx, of_kind))
        return out

    def briefs(self, ids: Sequence[str], t: Translator) -> Sequence[ChangeBrief]:
        """The lines of the list for these requests of the actor, in this order."""
        rows = [
            cr
            for i in range(0, len(ids), 500)
            for cr in self.session.scalars(
                self._base().where(ChangeRequest.id.in_(ids[i : i + 500]))
            )
        ]
        place = {change_id: n for n, change_id in enumerate(ids)}
        rows.sort(key=lambda cr: place[cr.id])
        titles, notes = self._titles(rows), self.author_notes(rows)
        lapsed, conflicts = self.lapsed_among(rows), self._conflicts(rows, t)
        return [
            ChangeBrief(
                cr=cr,
                kind=t.gettext(self._handler(cr).label_key),
                title=titles[cr.id],
                caption=self._handler(cr).caption(cr, t),
                fields=len(cr.payload),
                has_conflict=cr.id in conflicts,
                lapsed=lapsed.get(cr.id),
                author_note=notes.get(cr.id),
            )
            for cr in rows
        ]

    def _conflicts(self, rows: Sequence[ChangeRequest], t: Translator) -> set[str]:
        """The requests of which :attr:`ChangeView.has_conflict` is true: only those that
        wait are compared with the values of now, which are asked once for a kind, and only
        values that differ are put into words."""
        found: set[str] = set()
        kinds: dict[str, list[ChangeRequest]] = {}
        for cr in rows:
            if cr.status != ChangeStatus.PENDING.value:
                continue
            own = self._handler(cr).rows(self.session, self.ctx, cr, t)
            if own is not None:
                if any(row.conflict for row in own):
                    found.add(cr.id)
            elif cr.action == "update":
                kinds.setdefault(cr.entity_type, []).append(cr)
        for of_kind in kinds.values():
            h = self._handler(of_kind[0])
            now = h.currents(self.session, self.ctx, of_kind)
            found |= {cr.id for cr in of_kind if self._differs(h, cr, now[cr.id], t)}
        return found

    def _differs(
        self, h: ChangeHandler, cr: ChangeRequest, now: Mapping[str, Any], t: Translator
    ) -> bool:
        def words_of(f: str, value: Any) -> str:
            return h.format_value(self.session, self.ctx, f, value, t)

        def differs(f: str) -> bool:
            was, is_now = cr.before.get(f), now.get(f)
            if was == is_now:
                return False
            if f.endswith("_id") or f in h.links:
                if isinstance(was, list) and isinstance(is_now, list):
                    return sorted(map(str, was)) != sorted(map(str, is_now))
                return bool(was or is_now)  # nothing is nothing, however it is written
            return words_of(f, was) != words_of(f, is_now)

        return any(differs(f) for f in cr.payload)

    def get(self, change_id: str) -> ChangeRequest:
        cr = self.session.scalar(self._base().where(ChangeRequest.id == change_id))
        if cr is None:
            raise NotFound(f"ChangeRequest {change_id}")
        return cr  # type: ignore[no-any-return]

    def _handler(self, cr: ChangeRequest) -> ChangeHandler:
        h = handlers.get(cr.entity_type)
        if h is None:
            raise NotFound(f"No handler for {cr.entity_type}")
        return h

    def view(self, cr: ChangeRequest, t: Translator) -> ChangeView:
        return self.views([cr], t)[0]

    def views(self, rows: Sequence[ChangeRequest], t: Translator) -> Sequence[ChangeView]:
        notes, lapsed = self.author_notes(rows), self.lapsed_among(rows)
        return [self._view(cr, t, notes.get(cr.id), lapsed.get(cr.id)) for cr in rows]

    def _view(
        self, cr: ChangeRequest, t: Translator, note: str | None, lapsed: str | None
    ) -> ChangeView:
        h = self._handler(cr)
        own: Sequence[DiffRow] | None = h.rows(self.session, self.ctx, cr, t)
        if own is None:
            own = self._field_rows(h, cr, t)
        return ChangeView(
            cr=cr,
            kind=t.gettext(h.label_key),
            title=h.title(self.session, self.ctx, cr),
            url=h.url(cr),
            rows=list(own),
            row_head_key=h.row_head_key,
            caption=h.caption(cr, t),
            lapsed=lapsed,
            author_note=note,
        )

    def lapsed(self, cr: ChangeRequest) -> str | None:
        """Why a pending request will be closed instead of applied, or None."""
        return self.lapsed_among([cr]).get(cr.id)

    def lapsed_among(self, rows: Sequence[ChangeRequest]) -> dict[str, str]:
        """:meth:`lapsed` of many requests, by the id of the request: asked once for all."""
        return self._authors_lost([cr for cr in rows if cr.status == ChangeStatus.PENDING.value])

    def author_notes(self, rows: Sequence[ChangeRequest]) -> dict[str, str]:
        """The marks by the authors of these requests, by the id of the request: asked
        once for all of them."""
        found: dict[str, str] = {}
        for _module, notes in registry.extensions(AUTHOR_NOTES_EXTENSION_POINT):
            found = {**notes(self.session, self.ctx, rows), **found}
        return found

    def close_lapsed(self, change_id: str) -> ChangeRequest | None:
        """Close a pending request whose author lost the right to ask, with the reason as
        its note; None (and nothing done) when the author still has it. For whoever may
        decide the request. Commits."""
        cr = self._pending(change_id)
        self._require_decider(cr, "close")
        lost = self.author_lost_right(cr)
        if not lost:
            return None
        self.void(cr, lost)
        self.session.commit()
        return cr

    def _field_rows(self, h: ChangeHandler, cr: ChangeRequest, t: Translator) -> Sequence[DiffRow]:
        current = (
            h.current(self.session, self.ctx, cr)
            if cr.action == "update" and cr.status == ChangeStatus.PENDING.value
            else dict(cr.before)
        )

        def fmt(f: str, v: Any) -> str:
            return h.format_value(self.session, self.ctx, f, v, t)

        return [
            DiffRow(
                field=f,
                label=t.gettext(h.field_label_key(f)),
                before=fmt(f, cr.before.get(f)),
                current=fmt(f, current.get(f)),
                proposed=fmt(f, v),
            )
            for f, v in cr.payload.items()
        ]

    # ---- decisions --------------------------------------------------------------------

    def _require_decider(self, cr: ChangeRequest, what: str) -> None:
        if not self.can_decide(cr):
            raise PermissionDenied(f"change.{what}")

    def _pending(self, change_id: str) -> ChangeRequest:
        """The request, for a decision about it: approved, rejected and withdrawn at the
        same moment, the first one counts and the others learn that it is decided."""
        begin_write(self.session)
        cr = self.get(change_id)
        self.session.refresh(cr, with_for_update=True)
        if cr.status != ChangeStatus.PENDING.value:
            raise AlreadyDecided(f"ChangeRequest {change_id} is not pending")
        return cr

    def _decide(self, cr: ChangeRequest, status: ChangeStatus, note: str | None) -> None:
        actor = self.ctx.actor
        cr.status = status.value
        cr.decided_by = actor.user_id
        cr.decided_by_name = actor.display_name
        cr.decided_at = utcnow()
        cr.decision_note = (note or "").strip()[:2000] or None
        approved = status == ChangeStatus.APPROVED
        record(
            self.session,
            "approve" if approved else "reject",
            cr.entity_type,
            cr.entity_id,
            summary=f"change_request:{cr.id}",
            changes={k: [cr.before.get(k), v] for k, v in cr.payload.items()},
        )
        bus.publish(
            self.session,
            ChangeDecided(
                club_id=self.ctx.club_id,
                actor_id=actor.user_id,
                change_id=cr.id,
                entity_type=cr.entity_type,
                entity_id=cr.entity_id,
                approved=approved,
                requested_by=cr.requested_by,
            ),
        )

    def confirmation(self, cr: ChangeRequest) -> NeedsConfirmation | None:
        """What the decider must confirm to approve the request (None: nothing, or the
        actor does not decide it: then it is not theirs to see)."""
        if cr.status != ChangeStatus.PENDING.value or not self.can_decide(cr):
            return None
        return self._handler(cr).confirmation(self.session, self.ctx, cr)

    def approve(
        self, change_id: str, note: str | None = None, *, confirm: bool | str = False
    ) -> ChangeRequest:
        """Apply the change. Raises ValidationFailed if it no longer validates, and its
        subclass NeedsConfirmation while something is not confirmed (``confirm``: True, or
        the token of what the person was shown); the caller must roll back in both cases.
        Raises AuthorLostRight when the author may not ask for this any more: the request
        is closed with the reason, nothing is applied, and there is nothing to roll back."""
        cr = self._pending(change_id)
        self._require_decider(cr, "approve")
        lost = self.author_lost_right(cr)
        if lost:
            self.void(cr, lost)
            self.session.commit()
            raise AuthorLostRight(cr.id, lost)
        needs = self.confirmation(cr)
        if needs is not None and not needs.accepts(confirm):
            raise needs
        cr.entity_id = self._handler(cr).apply(self.session, self.ctx, cr)
        self._decide(cr, ChangeStatus.APPROVED, note)
        self.session.commit()
        return cr

    def author_lost_right(self, cr: ChangeRequest) -> str | None:
        """Why the author of a pending request may not ask for it any more (the first
        reason a module gives, in words), or None. Asked whatever is switched on now: a
        right that ended does not come back when a module is switched off."""
        return self._authors_lost([cr]).get(cr.id)

    def _authors_lost(self, rows: Sequence[ChangeRequest]) -> dict[str, str]:
        found: dict[str, str] = {}
        for _module, check in registry.extensions(AUTHOR_CHECK_EXTENSION_POINT):
            lost = check(self.session, self.ctx, rows) if rows else {}
            found = {**{i: str(reason) for i, reason in lost.items() if reason}, **found}
        return found

    def reject(self, change_id: str, note: str | None = None) -> ChangeRequest:
        cr = self._pending(change_id)
        self._require_decider(cr, "reject")
        self._handler(cr).discard(self.session, self.ctx, cr)
        self._decide(cr, ChangeStatus.REJECTED, note)
        self.session.commit()
        return cr

    def withdraw(self, change_id: str) -> ChangeRequest:
        """The person who asked takes a pending request back. Does not commit."""
        cr = self._pending(change_id)
        actor = self.ctx.actor
        if not actor.user_id or cr.requested_by != actor.user_id:
            raise PermissionDenied("change.withdraw")
        return self.void(cr)

    def void(self, cr: ChangeRequest, note: str | None = None) -> ChangeRequest:
        """Close a pending request without a decision, in the actor's name. For the
        module that filed it on somebody's behalf: the author took it back, or lost
        the right to ask (``note`` says why). Does not commit."""
        if cr.club_id != self.ctx.club_id or cr.status != ChangeStatus.PENDING.value:
            raise NotFound(f"ChangeRequest {cr.id} is not pending")
        actor = self.ctx.actor
        self._handler(cr).discard(self.session, self.ctx, cr)
        cr.status = ChangeStatus.WITHDRAWN.value
        cr.decided_by = actor.user_id
        cr.decided_by_name = actor.display_name
        cr.decided_at = utcnow()
        cr.decision_note = (note or "").strip()[:2000] or None
        record(
            self.session,
            "withdraw",
            cr.entity_type,
            cr.entity_id,
            summary=f"change_request:{cr.id}",
            changes={k: [cr.before.get(k), v] for k, v in cr.payload.items()},
        )
        return cr


def deciders(session: Session, cr: ChangeRequest) -> list[str]:
    """Ids of the active staff who may decide the request (never its author): whom to
    tell that a request waits."""
    rows = session.execute(
        select(User.id, User.display_name, UserClub.role)
        .join(UserClub, UserClub.user_id == User.id)
        .where(
            UserClub.club_id == cr.club_id,
            UserClub.role.in_(STAFF_ROLES),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            User.id != (cr.requested_by or ""),
        )
        .order_by(User.id)
    ).all()
    zone = club_timezone(session, cr.club_id)
    found = []
    for user_id, name, role in rows:
        actor = Actor(user_id, name, cr.club_id, Role(role))
        ctx = ClubContext(cr.club_id, actor, zone=zone)
        if ChangeRequestService(session, ctx).can_decide(cr):
            found.append(user_id)
    return found
