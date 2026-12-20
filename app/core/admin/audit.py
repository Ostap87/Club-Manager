"""Settings page of the change log (``/admin/audit``): the entries of the club, filtered
and paged (web + API) and the query behind them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Query
from fastapi.responses import Response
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
from app.core.web.templating import FLASH_COOKIE, PageDep, redirect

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


TOO_MANY = "admin.audit.export.too_many"


def _query(f: AuditFilter) -> str:
    """The filters of ``f`` as a query string, the empty ones left out."""
    params = {
        "action": f.action,
        "entity_type": f.entity_type,
        "entity_id": f.entity_id,
        "date_from": f.date_from.isoformat() if f.date_from else None,
        "date_to": f.date_to.isoformat() if f.date_to else None,
    }
    return urlencode({k: v for k, v in params.items() if v})


def _export_href(f: AuditFilter) -> str:
    query = _query(f)
    return f"/admin/audit/export?{query}" if query else "/admin/audit/export"


def _filter(
    entity_type: str | None,
    entity_id: str | None,
    action: str | None,
    date_from: str | None,
    date_to: str | None,
) -> AuditFilter:
    return AuditFilter(
        entity_type=entity_type or None,
        entity_id=entity_id or None,
        action=action or None,
        date_from=_parse_date(date_from),
        date_to=_parse_date(date_to),
    )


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
    f = _filter(entity_type, entity_id, action, date_from, date_to)
    rows, total = svc.query(f, p)
    pages = max(1, -(-total // svc.PAGE_SIZE))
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
        rows=rows,
        total=total,
        # The head administrator's alone (settings specification 2.8); no file of nothing.
        export_href=_export_href(f) if actor.is_superadmin and total else None,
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
        **extra,
    )


@web.get("/audit/export")
def audit_export_csv(
    db: DbSession,
    actor: AdminActor,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> Response:
    """The change log as CSV for the page's filters (settings specification 4.5): the
    head administrator's alone (2.8). More than ``MAX_ROWS`` entries: nothing is
    downloaded; back to the page with the message."""
    if not actor.is_superadmin:
        raise PermissionDenied("admin.audit")
    f = _filter(entity_type, entity_id, action, date_from, date_to)
    t = audit_export.export_translator()
    svc = AuditQueryService(db, actor, t.gettext)
    if audit_export.count(svc, f) > audit_export.MAX_ROWS:
        query = _query(f)
        back = f"/admin/audit?{query}" if query else "/admin/audit"
        return redirect(back, flash=("error", TOO_MANY))
    return audit_export.csv_response(svc, f, t)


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
