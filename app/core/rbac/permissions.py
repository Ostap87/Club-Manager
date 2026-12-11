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
    # Export (e.g. CSV download) may be granted to coaches via the write level.
    exportable: bool = False
    # Optional per-level label overrides for the matrix, as (level, i18n key) pairs.
    level_labels: tuple[tuple[str, str], ...] = ()

    def level_label(self, level: str) -> str:
        return dict(self.level_labels).get(level, f"level.{level}")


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
