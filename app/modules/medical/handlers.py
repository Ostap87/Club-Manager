"""Change-request handler for proposed medical certificates."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.changes.handlers import ChangeHandler
from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.rbac.service import PermissionService
from app.core.storage import current_storage, delete_after_commit
from app.core.tenancy import NotFound
from app.modules.athletes.handlers import found_by_id, names_of
from app.modules.athletes.models import Athlete
from app.modules.medical.models import MedicalCertificate
from app.modules.medical.service import ENTITY, MedicalService, snapshot


def _service(session: Session, ctx: ClubContext) -> MedicalService:
    return MedicalService(session, ctx, PermissionService(session, ctx.actor), current_storage())


class MedicalChangeHandler(ChangeHandler):
    entity_type = ENTITY
    label_key = "medical.entity"

    def _cert(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest
    ) -> MedicalCertificate | None:
        if not cr.entity_id:
            return None
        try:
            return _service(session, ctx).get(cr.entity_id, include_deleted=True)
        except NotFound:
            return None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        repo = _service(session, ctx).repo
        of = {r.id: r.athlete_id for r in found_by_id(repo, (cr.entity_id for cr in crs))}
        about = {
            cr.id: of.get(cr.entity_id or "") or str(cr.payload.get("athlete_id") or "")
            for cr in crs
        }
        names = names_of(session, ctx, about.values())
        return {cr_id: names.get(athlete_id, "—") for cr_id, athlete_id in about.items()}

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return self.currents(session, ctx, [cr])[cr.id]

    def currents(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, dict[str, Any]]:
        repo = _service(session, ctx).repo
        found = {c.id: c for c in found_by_id(repo, (cr.entity_id for cr in crs))}
        return {cr.id: snapshot(found.get(cr.entity_id or "")) for cr in crs}

    def field_label_key(self, field: str) -> str:
        return f"medical.field.{field}"

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, ""):
            return "—"
        if field in ("issued_on", "valid_until"):
            try:
                return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
            except ValueError:
                return str(value)
        if field == "athlete_id":
            a = session.get(Athlete, str(value))
            return a.full_name if a else "?"
        if field == "file_key":
            return t.gettext("medical.file.attached")
        return super().format_value(session, ctx, field, value, t)

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = _service(session, ctx)
        existing = None
        if cr.action == "update":
            existing = self._cert(session, ctx, cr)
            if existing is None or existing.deleted_at is not None:
                raise NotFound(f"Medical certificate {cr.entity_id}")
        payload = dict(cr.payload)
        data = svc.clean(payload, existing, ctx.today())
        if "file_key" in payload:
            data["file_key"] = payload["file_key"]
        elif existing is not None:
            data["file_key"] = existing.file_key
        return svc.apply(data, existing).id

    def url(self, cr: ChangeRequest) -> str | None:
        return f"/medical/{cr.entity_id}" if cr.entity_id else None

    def discard(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> None:
        """A rejected proposal's uploaded scan is not referenced anywhere: remove it."""
        key = cr.payload.get("file_key")
        if not key:
            return
        used = session.scalar(
            select(MedicalCertificate.id).where(MedicalCertificate.file_key == key).limit(1)
        )
        if used is None:
            delete_after_commit(session, current_storage(), [str(key)])
