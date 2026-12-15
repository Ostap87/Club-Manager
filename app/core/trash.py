"""The administrator's trash: deleted records of the modules in one place, with a restore.

Every delete in the application is a soft delete, so a record deleted by mistake is still
in the database. A module names the kinds of records it wants shown here through the
``trash.kind`` extension point; core lists what is deleted and puts it back. It is opt-in
on purpose: some tables are private to one user (helpers, mailboxes) or hold secrets, and
those have no business in a list the whole club's administrators read.

Nothing is removed for good from here: a hard delete stays an explicit action of the
record's own page.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import BusinessModel, savepoint
from app.core.errors import ValidationFailed
from app.core.models import User
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound, TenantRepository

log = logging.getLogger(__name__)

TRASH_EXTENSION_POINT = "trash.kind"

# Rows of one kind shown on the page; the newest deletions come first.
PAGE_SIZE = 200


@dataclass(frozen=True)
class TrashKind:
    """One kind of record the trash shows, contributed through
    ``extensions={TRASH_EXTENSION_POINT: [...]}``.

    ``title`` tells a person which record it is ("Shevchenko Taras · Kyiv Cup"); it gets
    rows that are deleted and whose relatives may be deleted too, so it must not rely on
    scoped queries. ``parents`` are (foreign key attribute, model) pairs of the records the
    row belongs to: while one of them is deleted itself the row cannot be restored, since
    it would stay invisible. ``restore`` replaces the plain restore when the module has to
    do more (publish an event, recount something) or to refuse: the database stops a second
    copy only where it has a unique index, so a module that keeps "one live record" by a
    check of its own repeats that check here and raises ``TrashError`` (or its usual
    ``ValidationFailed``).
    """

    key: str
    model: type[BusinessModel]
    label_key: str
    title: Callable[[Session, Any], str]
    parents: tuple[tuple[str, type[BusinessModel]], ...] = ()
    restore: Callable[[Session, ClubContext, Any], None] | None = None
    order: int = 100


@dataclass(frozen=True)
class TrashItem:
    kind: TrashKind
    id: str
    title: str
    deleted_at: datetime
    deleted_by: str | None
    # Label of the deleted record this one belongs to; None when it can be restored.
    blocked_by: str | None = None


class TrashError(Exception):
    """A restore the trash refuses; ``key`` is an i18n key of the reason."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def restore_row(session: Session, ctx: ClubContext, row: BusinessModel) -> None:
    """The plain restore (administrators only), for a module's own ``restore``."""
    repo: TenantRepository[Any] = TenantRepository(session, ctx)
    repo.model = type(row)
    repo.restore(row)


def join(*parts: object) -> str:
    """A title out of the parts that are not empty: ``join(name, day)``."""
    return " · ".join(str(p) for p in parts if p not in (None, ""))


def day(value: Any) -> str:
    return value.strftime("%d.%m.%Y") if value else ""


class TrashService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        if not ctx.actor.is_admin:
            raise PermissionDenied("trash")
        self.session = session
        self.ctx = ctx

    def kinds(self) -> list[TrashKind]:
        """Kinds of the modules that are switched on for the administrator."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        found = [
            kind
            for name, kind in registry.extensions(TRASH_EXTENSION_POINT)
            if access.is_enabled(name, self.ctx.actor.role)
        ]
        return sorted(found, key=lambda k: (k.order, k.key))

    def kind(self, key: str) -> TrashKind:
        for kind in self.kinds():
            if kind.key == key:
                return kind
        raise NotFound(f"trash kind {key}")

    def counts(self) -> dict[str, int]:
        return {
            kind.key: int(
                self.session.scalar(
                    select(func.count())
                    .select_from(kind.model)
                    .where(
                        kind.model.club_id == self.ctx.club_id,
                        kind.model.deleted_at.is_not(None),
                    )
                )
                or 0
            )
            for kind in self.kinds()
        }

    def items(self, key: str | None = None, limit: int = PAGE_SIZE) -> list[TrashItem]:
        """Deleted records, the latest first; of one kind when ``key`` is given."""
        kinds = [self.kind(key)] if key else self.kinds()
        found: list[tuple[TrashKind, Any]] = []
        for kind in kinds:
            rows = self.session.scalars(
                select(kind.model)
                .where(
                    kind.model.club_id == self.ctx.club_id,
                    kind.model.deleted_at.is_not(None),
                )
                .order_by(kind.model.deleted_at.desc())
                .limit(limit)
            )
            found.extend((kind, row) for row in rows)
        found.sort(key=lambda pair: pair[1].deleted_at, reverse=True)
        found = found[:limit]
        names = self._names({row.deleted_by for _kind, row in found if row.deleted_by})
        return [
            TrashItem(
                kind=kind,
                id=row.id,
                title=self._title(kind, row),
                deleted_at=row.deleted_at,
                deleted_by=names.get(row.deleted_by) if row.deleted_by else None,
                blocked_by=self._blocked_by(kind, row),
            )
            for kind, row in found
        ]

    def restore(self, key: str, id_: str) -> TrashItem:
        kind = self.kind(key)
        row = self.session.scalar(
            select(kind.model).where(
                kind.model.id == id_,
                kind.model.club_id == self.ctx.club_id,
                kind.model.deleted_at.is_not(None),
            )
        )
        if row is None:
            raise NotFound(f"{key} {id_}")
        if self._blocked_by(kind, row) is not None:
            raise TrashError("trash.error.parent")
        deleted_at = row.deleted_at
        assert deleted_at is not None
        item = TrashItem(kind, row.id, self._title(kind, row), deleted_at, None)
        try:
            # A savepoint: a refused restore must not take the caller's transaction along.
            with savepoint(self.session):
                if kind.restore is not None:
                    kind.restore(self.session, self.ctx, row)
                else:
                    restore_row(self.session, self.ctx, row)
                self.session.flush()
        except ValidationFailed as e:
            # The module's own rule, in the module's own words.
            raise TrashError(next(iter(e.errors.values()), "trash.error.conflict")) from e
        except IntegrityError as e:
            # A record like this one was made again after the delete (same athlete in the
            # same team, for example): the database refuses the second one.
            raise TrashError("trash.error.conflict") from e
        return item

    # ---- helpers ------------------------------------------------------------------------

    def _title(self, kind: TrashKind, row: Any) -> str:
        try:
            return kind.title(self.session, row) or str(row.id)
        except Exception:
            # One record that cannot name itself must not close the whole page.
            log.exception("Trash: no title for %s %s", kind.key, row.id)
            return str(row.id)

    def _blocked_by(self, kind: TrashKind, row: Any) -> str | None:
        """Label key of the deleted (or lost) record ``row`` belongs to, if any."""
        for attr, model in kind.parents:
            parent_id = getattr(row, attr, None)
            if not parent_id:
                continue
            parent = self.session.get(model, parent_id)
            if parent is None or parent.deleted_at is not None:
                return self._label_of(model)
        return None

    def _label_of(self, model: type[BusinessModel]) -> str:
        for _name, kind in registry.extensions(TRASH_EXTENSION_POINT):
            if kind.model is model:
                return str(kind.label_key)
        return "trash.parent.other"

    def _names(self, ids: set[str]) -> dict[str, str]:
        if not ids:
            return {}
        rows = self.session.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
        return {user_id: name for user_id, name in rows}
