"""Tenant-scoped repository base. All business data access goes through this layer."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import BusinessModel, utcnow
from app.core.rbac.service import PermissionDenied


class NotFound(Exception):
    message_key = "error.not_found"  # what the page says


class TenantRepository[M: BusinessModel]:
    model: type[M]

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[M]]:
        stmt = cast("Select[tuple[M]]", select(self.model)).where(
            self.model.club_id == self.ctx.club_id
        )
        show_deleted = self.ctx.include_deleted if include_deleted is None else include_deleted
        if not (show_deleted and self.ctx.actor.is_admin):
            stmt = stmt.where(self.model.deleted_at.is_(None))
        return stmt

    def get(self, id_: str, *, include_deleted: bool = False) -> M:
        obj = self.session.scalar(
            self.query(include_deleted=include_deleted).where(self.model.id == id_)
        )
        if obj is None:
            raise NotFound(f"{self.model.__name__} {id_}")
        return cast(M, obj)

    def list(self, stmt: Select[tuple[M]] | None = None) -> Sequence[M]:
        return cast(
            "Sequence[M]", self.session.scalars(stmt if stmt is not None else self.query()).all()
        )

    def count(self, stmt: Select[tuple[M]] | None = None) -> int:
        base = stmt if stmt is not None else self.query()
        return int(self.session.scalar(select(func.count()).select_from(base.subquery())) or 0)

    def add(self, obj: M) -> M:
        obj.club_id = self.ctx.club_id
        self.session.add(obj)
        return obj

    def update(self, obj: M, values: dict[str, Any]) -> M:
        for k, v in values.items():
            setattr(obj, k, v)
        return obj

    # Destructive operations are admin-only regardless of any permission grant.
    def soft_delete(self, obj: M) -> None:
        self._require_admin("delete")
        obj.deleted_at = utcnow()

    def restore(self, obj: M) -> None:
        self._require_admin("restore")
        obj.deleted_at = None

    def purge(self, obj: M) -> None:
        self._require_admin("purge")
        self.session.delete(obj)

    def _require_admin(self, what: str) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied(f"{self.model.__name__.lower()}.{what}")
