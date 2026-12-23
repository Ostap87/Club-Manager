"""The kinds of actions in the change log (settings specification 4.5): the groups of
the «Вид дії» filter (``action=g:<group>``) and the tone of an action's badge.

An action belongs to a group by name or by prefix (``cloud_``, ``mail_``...), so the
actions a module adds later fall into their group without a change here. The unit test
of the labels keeps every recorded action in a group and with a label.
"""

from __future__ import annotations

from dataclasses import dataclass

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
    ActionGroup("transfer", ("export", "import", "print")),
    ActionGroup("copies", ("backup",), ("cloud_",)),
    ActionGroup("comms", ("session_notice",), ("mail_", "telegram_", "summary_", "broadcast_")),
)
BY_KEY = {g.key: g for g in GROUPS}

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
