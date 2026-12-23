"""Permission vocabulary.

A permission string is ``<resource>.<action>``, e.g. ``athlete.core.update`` or
``result.create``. Resources are declared by modules; access is granted per user and
club as one of four levels: none / read / propose / write.

Decision rules (the only place where roles are interpreted):

* admin: everything is allowed.
* coach: read needs level >= read; create/update needs write (ALLOW) or propose
  (PROPOSE: the change becomes a change request for admin approval). Destructive and
  administrative actions (delete, restore, purge, approve) are always denied, whatever
  the matrix says. Export is denied too, except on resources declared ``exportable``
  (e.g. reports), where the admin can grant it with the write level.
* athlete (Phase 2): denied here; self-service access is granted by a dedicated
  ownership check on the athlete's own record, never by the coach matrix.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.core.models import Role


class Level(StrEnum):
    NONE = "none"
    READ = "read"
    PROPOSE = "propose"
    WRITE = "write"

    @property
    def rank(self) -> int:
        return _LEVEL_RANK[self]


_LEVEL_RANK = {Level.NONE: 0, Level.READ: 1, Level.PROPOSE: 2, Level.WRITE: 3}


class Action(StrEnum):
    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    RESTORE = "restore"
    PURGE = "purge"
    EXPORT = "export"
    APPROVE = "approve"


ADMIN_ONLY_ACTIONS = frozenset(
    {Action.DELETE, Action.RESTORE, Action.PURGE, Action.EXPORT, Action.APPROVE}
)
WRITE_ACTIONS = frozenset({Action.CREATE, Action.UPDATE})


class Decision(StrEnum):
    ALLOW = "allow"
    PROPOSE = "propose"
    DENY = "deny"


@dataclass(frozen=True)
class Resource:
    """A row in the permission matrix."""

    key: str
    label_key: str
    module: str
    admin_only: bool = False  # never grantable to coaches, not shown in the matrix
    supports_propose: bool = True
    # Nothing of the resource can be changed (a page to look at): the matrix offers only
    # "none" and "read", and a stored higher level reads as "read".
    read_only: bool = False
    # Something one may do or not, with nothing to look at (scan the visitors): the matrix
    # offers only "none" and "write", and "read" gives nothing.
    on_off: bool = False
    # An administrator's right (``rbac.admin_rights``) this needs: without it an
    # administrator neither does what the resource allows nor gives it to others. Empty:
    # open to every administrator.
    admin_right: str = ""
    # Export (e.g. CSV download) may be granted to coaches via the write level.
    exportable: bool = False
    # Optional per-level label overrides for the matrix, as (level, i18n key) pairs.
    level_labels: tuple[tuple[str, str], ...] = ()

    @property
    def levels(self) -> tuple[Level, ...]:
        """The levels the matrix offers and stores for this resource, lowest first."""
        if self.on_off:
            return (Level.NONE, Level.WRITE)
        if self.read_only:
            return (Level.NONE, Level.READ)
        if not self.supports_propose:
            return (Level.NONE, Level.READ, Level.WRITE)
        return tuple(Level)

    @property
    def level_values(self) -> list[str]:
        return [lvl.value for lvl in self.levels]

    def clamp(self, level: Level) -> Level:
        """The highest supported level not above ``level`` (a stored or preset level the
        resource does not support reads as the next one down)."""
        return max((lvl for lvl in self.levels if lvl.rank <= level.rank), key=lambda lvl: lvl.rank)


def parse_permission(perm: str) -> tuple[str, Action]:
    resource, _, action = perm.rpartition(".")
    if not resource:
        raise ValueError(f"Invalid permission string: {perm!r}")
    return resource, Action(action)


def decide(
    role: Role | None,
    level: Level,
    action: Action,
    *,
    admin_only: bool = False,
    exportable: bool = False,
) -> Decision:
    if role == Role.ADMIN:
        return Decision.ALLOW
    if role != Role.COACH or admin_only:
        return Decision.DENY
    if action == Action.EXPORT and exportable:
        return Decision.ALLOW if level == Level.WRITE else Decision.DENY
    if action in ADMIN_ONLY_ACTIONS:
        return Decision.DENY
    if action == Action.READ:
        return Decision.ALLOW if level.rank >= Level.READ.rank else Decision.DENY
    if action in WRITE_ACTIONS:
        if level == Level.WRITE:
            return Decision.ALLOW
        if level == Level.PROPOSE:
            return Decision.PROPOSE
    return Decision.DENY


class ResourceRegistry:
    def __init__(self) -> None:
        self._resources: dict[str, Resource] = {}

    def register(self, resource: Resource) -> None:
        existing = self._resources.get(resource.key)
        if existing and existing.module != resource.module:
            raise ValueError(f"Resource {resource.key} already registered by {existing.module}")
        self._resources[resource.key] = resource

    def get(self, key: str) -> Resource | None:
        return self._resources.get(key)

    def all(self) -> list[Resource]:
        return list(self._resources.values())

    def clear(self) -> None:
        self._resources.clear()


resources = ResourceRegistry()
