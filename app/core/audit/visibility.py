"""What of the change log nobody but the super-administrator sees (owner's decision Q8-9,
``docs/development/design/roles.md`` 10.7 item 8).

The super-administrator's role is never shown in the interface. For any other viewer
(an administrator with the audit right, a coach with the administrator's powers):

* the entries about a super-administrator's account (``user`` with their id) and their
  place in a club (``user_club`` whose id starts with ``<their id>:``) are left out;
* the field ``is_superadmin`` is taken out of the details of a ``user`` entry, and an
  entry where it was the only changed field is left out.

Entries are left out in SQL (``visible_to``), so the count and the paging of the log stay
right; the field is taken out of what is shown by ``without_flag``, which
``privacy.visible_changes`` calls. Writing is not changed: the flag stays in the stored
row, a change of it is a security event the super-administrator sees.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import ColumnElement, String, false, func, or_, select, true
from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.models import AuditLog, User

FLAG = "is_superadmin"
USER = "user"
MEMBERSHIP = "user_club"


def superadmin_ids(db: Session) -> list[str]:
    """Every account with the flag (there may be more than one)."""
    return list(db.scalars(select(User.id).where(User.is_superadmin.is_(True))))


def visible_to(db: Session, actor: Actor) -> ColumnElement[bool]:
    """The condition on ``audit_log`` rows the viewer may see: everything for the
    super-administrator; for anybody else, not the rows about a super-administrator's
    account or membership and not a ``user`` row whose only change is the flag. Every
    query of the change log adds it."""
    if actor.is_superadmin:
        return true()
    entity_id = func.coalesce(AuditLog.entity_id, "")
    hidden: list[ColumnElement[bool]] = []
    ids = superadmin_ids(db)
    if ids:
        hidden.append((AuditLog.entity_type == USER) & entity_id.in_(ids))
        hidden.extend(
            (AuditLog.entity_type == MEMBERSHIP) & entity_id.startswith(f"{uid}:", autoescape=True)
            for uid in ids
        )
    # A row that changed nothing but the flag (SQLite's JSON functions; a row without
    # the key or without details never matches).
    path = f"$.{FLAG}"
    hidden.append(
        (AuditLog.entity_type == USER)
        & func.json_type(AuditLog.changes, path).is_not(None)
        & (func.coalesce(func.json_remove(AuditLog.changes, path, type_=String), "") == "{}")
    )
    return ~or_(false(), *hidden)


def without_flag(
    entity_type: str | None, changes: Mapping[str, Any], superadmin: bool
) -> Mapping[str, Any]:
    """``changes`` of a ``user`` entry without the flag, for a viewer who is not the
    super-administrator (a new dict; the row's own is never changed)."""
    if superadmin or entity_type != USER or FLAG not in changes:
        return changes
    return {k: v for k, v in changes.items() if k != FLAG}
