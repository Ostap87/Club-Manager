"""Removal for good of one deleted record that other rows may point at.

A module's ``purge`` for the administrator's trash (``app.core.trash``, ``TrashKind.purge``)
uses :func:`purge_checked` when the plain ``purge_row`` is not enough. The foreign keys of
the schema already say what each pointing row expects, and this helper follows them:

* ``SET NULL``: the row keeps living without the link (a result keeps its place without
  the tournament); nothing to check;
* ``CASCADE``: the row goes with the record. That is right for rows that belong to the
  record (``goes_with``: the marks of a training, the payments of a membership) and for
  rows that were deleted themselves; a row that is still in use elsewhere would vanish
  with it, so a live one refuses the purge (a member club with trainings on the sheet);
* anything else (``RESTRICT``, no action): the database refuses while any row points at
  the record, deleted or not; refused here first with a message instead of an error.

A refusal is ``ValidationFailed({"_": "trash.error.purge"})``: the trash shows the record
is still referenced, and the daily job counts it as not removed and tries again the next
day. Files go only after the outer commit (``delete_after_commit``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import Table, func, inspect, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import BusinessModel
from app.core.errors import ValidationFailed
from app.core.rbac.service import PermissionDenied
from app.core.storage import current_storage, delete_after_commit
from app.core.tenancy import TenantRepository

IN_USE = "trash.error.purge"


class PurgeKept(ValidationFailed):
    """The record is kept on purpose until somebody settles what it holds (an athlete
    with a thing of the club). By hand it is a refusal with its reason; the daily job
    leaves the record without an error and looks again the next day."""


def _referencing(table: Table) -> Iterable[tuple[Table, Any, str]]:
    """``(table, column, ondelete)`` for every foreign key that points at ``table``."""
    for other in table.metadata.sorted_tables:
        for fk in other.foreign_keys:
            if fk.column.table is table:
                yield other, fk.parent, (fk.ondelete or "NO ACTION").upper()


def references(session: Session, row: BusinessModel, *, goes_with: Iterable[str] = ()) -> int:
    """How many rows keep ``row`` from going for good (see the module's docstring).
    ``goes_with`` names the tables whose rows belong to ``row`` and go with it."""
    table = row.__table__  # type: ignore[attr-defined]
    own = set(goes_with)
    existing = set(inspect(session.get_bind()).get_table_names())
    total = 0
    for other, column, ondelete in _referencing(table):
        if other.name not in existing or other.name in own or ondelete == "SET NULL":
            continue
        stmt = select(func.count()).select_from(other).where(column == row.id)
        if ondelete == "CASCADE" and "deleted_at" in other.c:
            stmt = stmt.where(other.c.deleted_at.is_(None))
        total += session.scalar(stmt) or 0
    return total


def purge_checked(
    session: Session,
    ctx: ClubContext,
    row: BusinessModel,
    *,
    goes_with: Iterable[str] = (),
    children: Iterable[BusinessModel] = (),
    files: Iterable[str | None] = (),
) -> None:
    """Remove ``row`` for good (administrators only), audited as ``purge``.

    Refused while another record still needs it. ``children`` are rows of its own that
    the ORM must remove first (a relationship without a cascade would try to empty their
    link instead); ``files`` leave the disk after the commit."""
    if not ctx.actor.is_admin:
        raise PermissionDenied(f"{type(row).__name__.lower()}.purge")
    if references(session, row, goes_with=goes_with):
        raise ValidationFailed({"_": IN_USE})
    repo: TenantRepository[Any] = TenantRepository(session, ctx)
    repo.model = type(row)
    own = list(children)
    for child in own:
        session.delete(child)
    if own:
        session.flush()
    repo.purge(row)
    keys = [k for k in files if k]
    if keys:
        delete_after_commit(session, current_storage(), keys)


def purge_kind(
    *goes_with: str,
    files: Callable[[Any], Iterable[str | None]] | None = None,
    children: Callable[[Session, Any], Iterable[BusinessModel]] | None = None,
) -> Callable[[Session, ClubContext, Any], None]:
    """A ``TrashKind.purge`` made of :func:`purge_checked`: ``goes_with`` are the tables
    of the record's own rows, ``files(row)`` its file keys, ``children(session, row)`` the
    rows the ORM removes first."""

    def purge(session: Session, ctx: ClubContext, row: Any) -> None:
        purge_checked(
            session,
            ctx,
            row,
            goes_with=goes_with,
            children=children(session, row) if children is not None else (),
            files=files(row) if files is not None else (),
        )

    return purge
