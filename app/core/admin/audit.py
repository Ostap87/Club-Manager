"""Settings page of the change log (``/admin/audit``): the entries of the club, filtered
and paged (web + API) and the query behind them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core import clock, timezones
from app.core.admin.audit_view import AuditView
from app.core.audit import export as audit_export
from app.core.audit.privacy import AuditEntry, Gettext, default_gettext, visible_entry
from app.core.audit.visibility import visible_to
from app.core.auth.deps import AdminActor, DbSession
from app.core.context import Actor
from app.core.models import AuditLog
from app.core.rbac.service import PermissionDenied
from app.core.web.templating import PageDep

# Mounted under the admin routers (``app/core/admin/router.py``), which add the admin
# area's guard: /admin{path} and /api/v1/admin{path}.
web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["admin"])


# ---- service ------------------------------------------------------------------------------


@dataclass
class AuditFilter:
    entity_type: str | None = None
    entity_id: str | None = None
    action: str | None = None
    actor_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None


class AuditQueryService:
    PAGE_SIZE = 50

    def __init__(self, db: Session, actor: Actor, gettext: Gettext | None = None) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.audit")
        self.db = db
        self.actor = actor
        self.club_id = actor.club_id
        self.gettext = gettext or default_gettext()

    def query(self, f: AuditFilter, page: int = 1) -> tuple[list[AuditEntry], int]:
        """One page of entries, newest first, with the private fields masked (also in
        old rows that still hold their values; see ``app/core/audit/privacy.py``)."""
        stmt = self.statement(f)
        total = int(self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        rows = self.db.scalars(
            stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(self.PAGE_SIZE)
            .offset((max(page, 1) - 1) * self.PAGE_SIZE)
        ).all()
        superadmin = self.actor.is_superadmin
        return [visible_entry(r, self.gettext, superadmin=superadmin) for r in rows], total

    def statement(self, f: AuditFilter) -> Select[AuditLog]:
        """The entries of the club the viewer may see that match ``f``, unordered: the
        page and the CSV export (``app/core/audit/export.py``) read the same rows."""
        stmt = select(AuditLog).where(
            (AuditLog.club_id == self.club_id) | AuditLog.club_id.is_(None),
            # Nothing about the super-administrator for anyone else (visibility.py).
            visible_to(self.db, self.actor),
        )
        if f.entity_type:
            stmt = stmt.where(AuditLog.entity_type == f.entity_type)
        if f.entity_id:
            stmt = stmt.where(AuditLog.entity_id == f.entity_id)
        if f.action:
            stmt = stmt.where(AuditLog.action == f.action)
        if f.actor_id:
            stmt = stmt.where(AuditLog.actor_id == f.actor_id)
        if f.date_from:
            stmt = stmt.where(AuditLog.created_at >= self._day_start(f.date_from))
        if f.date_to:
            stmt = stmt.where(AuditLog.created_at < self._day_start(f.date_to + timedelta(days=1)))
        return stmt

    def _day_start(self, day: date) -> datetime:
        """The moment the day begins in the club. The dates of the filter are the club's
        days, as the page prints them; the rows hold moments in UTC."""
        zone = (
            clock.club_timezone(self.db, self.club_id)
            if self.club_id
            else timezones.installation_zone()
        )
        return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)

    def entity_types(self) -> list[str]:
        return list(
            self.db.scalars(select(AuditLog.entity_type).distinct().order_by(AuditLog.entity_type))
        )


# ---- web ----------------------------------------------------------------------------------


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@web.get("/audit")
def audit_page(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    p: int = Query(1, ge=1),
) -> Response:
    svc = AuditQueryService(db, actor, page.t.gettext)
    f = AuditFilter(
        entity_type=entity_type or None,
        entity_id=entity_id or None,
        action=action or None,
        date_from=_parse_date(date_from),
        date_to=_parse_date(date_to),
    )
    rows, total = svc.query(f, p)
    pages = max(1, -(-total // svc.PAGE_SIZE))
    return page.render(
        "core/admin/audit.html",
        rows=rows,
        total=total,
        page_no=p,
        pages=pages,
        f=f,
        entity_types=svc.entity_types(),
        view=AuditView(page.t, page.fmt_dt, page.fmt_date),
        actions=[
            "create",
            "update",
            "delete",
            "restore",
            "purge",
            "redact",
            "login",
            "login_failed",
            "login_locked",
            "logout",
            "password_change",
            "password_reset",
            "session_revoked",
            "permission_preset",
            "permission_reset",
            "approve",
            "reject",
            "propose",
            "withdraw",
            "export",
            "backup",
        ],
        tab="audit",
    )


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


@api.get("/audit", response_model=list[AuditOut])
def api_audit(
    db: DbSession,
    actor: AdminActor,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(1, ge=1),
) -> list[AuditOut]:
    rows, _ = AuditQueryService(db, actor).query(
        AuditFilter(entity_type, entity_id, action, None, date_from, date_to), page
    )
    return [AuditOut.model_validate(r, from_attributes=True) for r in rows]


@api.get(
    "/audit/export",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/csv": {}}, "description": "CSV, UTF-8 with BOM, ';' between cells"}
    },
)
def api_audit_export(
    db: DbSession,
    actor: AdminActor,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> StreamingResponse:
    """The change log as CSV (UTF-8 with BOM, ``;``): every entry the page shows for the
    same filters, newest first, at most 50 000 (header ``X-Audit-Export-Truncated``)."""
    f = AuditFilter(
        entity_type or None, entity_id or None, action or None, None, date_from, date_to
    )
    t = audit_export.export_translator()
    return audit_export.csv_response(AuditQueryService(db, actor, t.gettext), f, t)
