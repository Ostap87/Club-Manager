"""Permission checks bound to the current actor and club."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.models import Role
from app.core.rbac.permissions import (
    Action,
    Decision,
    Level,
    decide,
    parse_permission,
    resources,
)


class PermissionDenied(Exception):
    """403. ``message_key``: an i18n key saying why, when the generic one says too little."""

    def __init__(self, permission: str, message_key: str | None = None) -> None:
        super().__init__(permission)
        self.permission = permission
        self.message_key = message_key


class SuperadminRequired(PermissionDenied):
    """Only the super-administrator makes administrators, gives them their powers and
    takes them away (owner's requirement): creating, inviting or promoting one, and
    demoting, deactivating, deleting or restoring one."""

    def __init__(self) -> None:
        super().__init__("admin.superadmin", "admin.users.error.superadmin_only")


class PermissionService:
    def __init__(self, session: Session, actor: Actor) -> None:
        self.session = session
        self.actor = actor
        self._levels: dict[str, Level] | None = None

    def _load(self) -> dict[str, Level]:
        if self._levels is None:
            self._levels = {}
            if self.actor.user_id and self.actor.club_id and self.actor.role == Role.COACH:
                from app.core.rbac.defaults import load_rights  # it imports this module

                rights = load_rights(self.session, self.actor.club_id, self.actor.user_id)
                if rights is not None:
                    self._levels = {r.key: rights.level(r.key) for r in resources.all()}
        return self._levels

    def level(self, resource: str) -> Level:
        if self.actor.role == Role.ADMIN:
            return Level.WRITE
        return self._load().get(resource, Level.NONE)

    def decision(self, permission: str) -> Decision:
        resource_key, action = parse_permission(permission)
        res = resources.get(resource_key)
        admin_only = res.admin_only if res else True  # unknown resources: admin only
        return decide(
            self.actor.role,
            self.level(resource_key),
            action,
            admin_only=admin_only,
            exportable=res.exportable if res else False,
        )

    def can(self, permission: str) -> bool:
        return self.decision(permission) == Decision.ALLOW

    def can_read(self, resource: str) -> bool:
        return self.can(f"{resource}.{Action.READ}")

    def require(self, permission: str, *, allow_propose: bool = False) -> Decision:
        d = self.decision(permission)
        if d == Decision.ALLOW or (allow_propose and d == Decision.PROPOSE):
            return d
        raise PermissionDenied(permission)

    def require_admin(self) -> None:
        if not self.actor.is_admin:
            raise PermissionDenied("admin")
