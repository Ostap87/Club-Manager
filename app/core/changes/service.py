"""Propose / review / approve / reject workflow for change requests."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.changes.handlers import ChangeHandler, DiffRow, handlers
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.events.bus import DomainEvent, bus
from app.core.i18n import Translator
from app.core.models import ChangeRequest, ChangeStatus
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound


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

    @property
    def has_conflict(self) -> bool:
        return any(r.conflict for r in self.rows)


class ChangeRequestService:
    PAGE_SIZE = 30

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx

    # ---- proposing (any role with a PROPOSE decision; checked by the caller) ----------

    def propose(
        self,
        entity_type: str,
        action: str,
        payload: dict[str, Any],
        *,
        before: dict[str, Any] | None = None,
        entity_id: str | None = None,
        summary: str | None = None,
    ) -> ChangeRequest:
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

    def _base(self) -> Any:
        stmt = select(ChangeRequest).where(ChangeRequest.club_id == self.ctx.club_id)
        if not self.ctx.actor.is_admin:
            stmt = stmt.where(ChangeRequest.requested_by == self.ctx.actor.user_id)
        return stmt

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

    def pending_count(self) -> int:
        stmt = self._base().where(ChangeRequest.status == ChangeStatus.PENDING.value)
        return int(self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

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
        h = self._handler(cr)
        current = (
            h.current(self.session, self.ctx, cr)
            if cr.action == "update" and cr.status == ChangeStatus.PENDING.value
            else dict(cr.before)
        )

        def fmt(f: str, v: Any) -> str:
            return h.format_value(self.session, self.ctx, f, v, t)

        rows = [
            DiffRow(
                field=f,
                label=t.gettext(h.field_label_key(f)),
                before=fmt(f, cr.before.get(f)),
                current=fmt(f, current.get(f)),
                proposed=fmt(f, v),
            )
            for f, v in cr.payload.items()
        ]
        return ChangeView(
            cr=cr,
            kind=t.gettext(h.label_key),
            title=h.title(self.session, self.ctx, cr),
            url=h.url(cr),
            rows=rows,
        )

    # ---- decisions (admin only) -------------------------------------------------------

    def _require_admin(self, what: str) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied(f"change.{what}")

    def _pending(self, change_id: str) -> ChangeRequest:
        cr = self.get(change_id)
        if cr.status != ChangeStatus.PENDING.value:
            raise NotFound(f"ChangeRequest {change_id} is not pending")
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

    def approve(self, change_id: str, note: str | None = None) -> ChangeRequest:
        """Apply the change. Raises ValidationFailed if it no longer validates; the
        caller must roll back in that case."""
        self._require_admin("approve")
        cr = self._pending(change_id)
        cr.entity_id = self._handler(cr).apply(self.session, self.ctx, cr)
        self._decide(cr, ChangeStatus.APPROVED, note)
        self.session.commit()
        return cr

    def reject(self, change_id: str, note: str | None = None) -> ChangeRequest:
        self._require_admin("reject")
        cr = self._pending(change_id)
        self._handler(cr).discard(self.session, self.ctx, cr)
        self._decide(cr, ChangeStatus.REJECTED, note)
        self.session.commit()
        return cr
