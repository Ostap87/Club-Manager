"""The kinds of actions in the change log (settings specification 4.5): the groups of
the «Вид дії» filter (``action=g:<group>``) and the tone of an action's badge.

An action belongs to a group by name or by prefix (``cloud_``, ``mail_``...), so the
actions a module adds later fall into their group without a change here. The unit test
of the labels keeps every recorded action in a group and with a label.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, false, or_

from app.core.models import AuditLog

GROUP_PREFIX = "g:"


@dataclass(frozen=True)
class ActionGroup:
    key: str  # ``admin.audit.f.group.<key>``
    actions: tuple[str, ...]
    prefixes: tuple[str, ...] = ()

    @property
    def label_key(self) -> str:
        return f"admin.audit.f.group.{self.key}"

    def has(self, action: str) -> bool:
        return action in self.actions or any(action.startswith(p) for p in self.prefixes)


GROUPS: tuple[ActionGroup, ...] = (
    ActionGroup(
        "data",
        (
            "create",
            "update",
            "bulk_update",
            "delete",
            "restore",
            "purge",
            "redact",
            "notice",
            "retention",
            "duplicate_confirmed",
            "waitlist_promoted",
            "waitlist_return_queued",
            "group_over_limit",
            "new_link",
            "renew",
            "scan",
        ),
    ),
    ActionGroup(
        "security",
        (
            "login",
            "login_failed",
            "login_locked",
            "login_2fa_pending",
            "login_new_device",
            "login_not_mine",
            "sign_in_restored",
            "confirm_failed",
            "logout",
            "password_change",
            "password_reset",
            "password_reset_requested",
            "password_reset_link",
            "password_reset_link_failed",
            "password_reset_by_link",
            "password_reset_by_email",
            "session_revoked",
            "sign_in_renewed",
            "invitation_accepted",
            "club_switch",
        ),
        ("2fa_",),
    ),
    ActionGroup(
        "access",
        (
            "permission_preset",
            "permission_reset",
            "appointees_released",
            "staff_removed",
            "setup",
            "storage_location",
        ),
    ),
    ActionGroup("requests", ("propose", "approve", "reject", "withdraw")),
    ActionGroup("transfer", ("export", "download", "view", "import", "print")),
    ActionGroup("copies", ("backup",), ("cloud_",)),
    ActionGroup("comms", ("session_notice",), ("mail_", "telegram_", "summary_", "broadcast_")),
)
BY_KEY = {g.key: g for g in GROUPS}

# ---- how long an entry is kept -------------------------------------------------------------
#
# Two terms (``app/core/audit/retention.py``): an important entry is kept longer. The
# class is decided here, when the entry is written, and stays with it.

# Important whatever the entry is about: sign-in and passwords, rights, exports, backups
# and cloud copies, removal for good, a change of a retention, access by a link.
# A person's own arrangement of their pages is ordinary, whatever is done to it.
ORDINARY_ENTITIES = frozenset({"user_pref"})
IMPORTANT_GROUPS = frozenset({"security", "access", "copies"})
IMPORTANT_ACTIONS = frozenset(
    {
        "purge",
        "redact",
        "retention",
        "export",
        "download",
        "view",
        "print",
        "new_link",
        "mail_shared",
        "mail_share_revoked",
    }
)


def is_important(entity_type: str, action: str, changes: Mapping[str, Any] | None = None) -> bool:
    """The class of an entry: by its action, else by what it is about (``important`` and
    ``important_fields`` of its ``AuditEntity``)."""
    if entity_type in ORDINARY_ENTITIES:
        return False
    if action in IMPORTANT_ACTIONS:
        return True
    group = group_of(action)
    if group is not None and group.key in IMPORTANT_GROUPS:
        return True
    entity = _entity(entity_type)
    if entity is None:
        return False
    if entity.important:
        return True
    if not entity.important_fields or not changes:
        return False
    touched = {*changes, *(changes.get("_private") or ())}
    if action == "create":  # a new record names every column: only the filled ones count
        touched = {k for k in touched if _filled(changes.get(k))}
    return not entity.important_fields.isdisjoint(touched)


def _filled(change: Any) -> bool:
    after = change[1] if isinstance(change, list | tuple) and len(change) == 2 else change
    return after not in (None, "", False, [], {})


# The entities are read on every write: kept until the modules are loaded again.
_entities: tuple[int, dict[str, Any]] | None = None


def _entity(entity_type: str) -> Any:
    from app.core.audit.labels import entities
    from app.core.modules.registry import registry

    global _entities
    if _entities is None or _entities[0] != registry.generation:
        _entities = (registry.generation, dict(entities()))
    return _entities[1].get(entity_type)


_SUCCESS = frozenset({"create", "restore"})
_ACCENT = frozenset({"update", "bulk_update", "approve", "propose"})
_DANGER = frozenset({"delete", "purge", "reject"})
_WARNING = frozenset(
    {"session_revoked", "permission_preset", "permission_reset", "appointees_released"}
)
_WARNING_PREFIXES = ("login", "logout", "password_", "2fa_", "confirm_")


def group_of(action: str) -> ActionGroup | None:
    return next((g for g in GROUPS if g.has(action)), None)


def tone(action: str) -> str:
    """The badge's class: create and restore green, changes blue, removals red, sign-in,
    passwords, two-factor, sessions and rights amber, the rest grey."""
    if action in _SUCCESS:
        return "badge-success"
    if action in _ACCENT:
        return "badge-accent"
    if action in _DANGER:
        return "badge-danger"
    if action in _WARNING or action.startswith(_WARNING_PREFIXES):
        return "badge-warning"
    return "badge-muted"


def condition(value: str) -> ColumnElement[bool] | None:
    """The ``action`` filter: one action, or ``g:<group>`` for all of a group's;
    None for an unknown group (the filter then matches nothing)."""
    if not value.startswith(GROUP_PREFIX):
        return AuditLog.action == value
    group = BY_KEY.get(value.removeprefix(GROUP_PREFIX))
    if group is None:
        return None
    parts: list[ColumnElement[bool]] = []
    if group.actions:
        parts.append(AuditLog.action.in_(group.actions))
    parts.extend(AuditLog.action.startswith(p, autoescape=True) for p in group.prefixes)
    return or_(*parts) if parts else false()
