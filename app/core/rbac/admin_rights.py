"""What an administrator may do in the admin area (owner's decision Q8).

The super-administrator has every right and is the only one who gives them: he makes
administrators, assigns them to clubs (their ``user_club`` rows) and sets their rights
here. An administrator acts only in the clubs he is a member of; in those, the business
data of the club (athletes, attendance, payments, reports, export...) stays open to him as
before, and the admin area opens section by section:

1. the person's own level (a ``permission_grant`` row whose resource is a key below), else
2. the built-in default of the right (``ADMIN_RIGHTS``; the owner's decision of 18.12.2026).

The super-administrator always has "write". Installation-wide actions (backups and where
the files are kept, the rights of administrators, making or removing administrators) stay
his alone and are not rights here. A coach-tier person the super-administrator gave the
administrator's powers in a club (``UserClub.admin_rights``) has the same rights there, and
only there.

The keys start with ``admin.``: no module resource does (see the test), and the coaches'
rights code leaves these rows alone (``rbac.defaults``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import ColumnElement, select, true
from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.models import PermissionGrant, User
from app.core.rbac.permissions import Level

ADMIN_PREFIX = "admin."
SUPERADMIN_ONLY_MESSAGE = "admin.rights.error.superadmin_only"
DENIED_MESSAGE = "admin.rights.error.denied"
# The refusal of a page only the super-administrator opens: neutral, never naming who may.
HEAD_ONLY_MESSAGE = "admin.head_only.denied"

_NRW = (Level.NONE, Level.READ, Level.WRITE)


@dataclass(frozen=True)
class AdminRight:
    key: str
    default: Level
    levels: tuple[Level, ...] = _NRW

    @property
    def label_key(self) -> str:
        return f"{self.key}.right"

    @property
    def hint_key(self) -> str:
        return f"{self.key}.right_hint"


# "read" opens the page, "write" changes what is on it.
ADMIN_RIGHTS: tuple[AdminRight, ...] = (
    # Staff accounts of the club, invitations, resetting their two-step sign-in. Never
    # administrators: only the super-administrator touches those.
    AdminRight("admin.users", Level.WRITE),
    # The coaches' rights: the roles' defaults and people's own levels.
    AdminRight("admin.permissions", Level.READ),
    # Pages and blocks hidden from coaches ("what coaches see").
    AdminRight("admin.interface", Level.NONE),
    # Sections of the program switched on or off for the club.
    AdminRight("admin.modules", Level.NONE),
    # The club's settings (time zone, look, logo, how long deleted records are kept).
    AdminRight("admin.options", Level.NONE),
    # Deleted records: see them and bring them back.
    AdminRight("admin.trash", Level.WRITE),
    # Delete records for good, one by one or all at once.
    AdminRight("admin.purge", Level.NONE, (Level.NONE, Level.WRITE)),
    # Where the parents send the money: whoever was given the power (the owner,
    # 23.12.2026). A coach has it by the resource "membership.details" instead, which an
    # administrator without this right cannot give (``Resource.admin_right``).
    AdminRight("admin.payment_details", Level.NONE, (Level.NONE, Level.WRITE)),
    # The change log is not a right: only the super-administrator opens it (settings
    # specification 4.5); its short histories are every administrator's.
)
BY_KEY: dict[str, AdminRight] = {r.key: r for r in ADMIN_RIGHTS}


def is_admin_right(resource_key: str) -> bool:
    return resource_key.startswith(ADMIN_PREFIX)


def own_levels(db: Session, club_id: str, user_id: str) -> dict[str, Level]:
    """The person's own levels of the admin rights in the club."""
    rows = db.scalars(
        select(PermissionGrant).where(
            PermissionGrant.club_id == club_id,
            PermissionGrant.user_id == user_id,
            PermissionGrant.resource.in_(BY_KEY),
        )
    )
    return {g.resource: Level(g.level) for g in rows}


def admin_levels(db: Session, actor: Actor) -> dict[str, Level]:
    """Every admin right of the actor in the current club."""
    if actor.is_superadmin:
        return {r.key: Level.WRITE for r in ADMIN_RIGHTS}
    if not actor.is_admin or actor.user_id is None or actor.club_id is None:
        return {r.key: Level.NONE for r in ADMIN_RIGHTS}
    own = own_levels(db, actor.club_id, actor.user_id)
    return {r.key: own.get(r.key, r.default) for r in ADMIN_RIGHTS}


def has_admin_right(db: Session, actor: Actor, key: str, level: Level = Level.READ) -> bool:
    if actor.is_superadmin:
        return True
    return admin_levels(db, actor)[key].rank >= level.rank


# The admin area, by path: which right a request needs. GET and HEAD read, anything
# else writes. Paths with ``None`` check the actor themselves (super-administrator only,
# or no right at all for the settings home page ``/admin`` and its ``/admin/go``).
_AREAS: tuple[tuple[str, str | None], ...] = (
    ("/admin/users", "admin.users"),
    ("/api/v1/admin/users", "admin.users"),
    ("/admin/invitations", "admin.users"),
    ("/api/v1/admin/invitations", "admin.users"),
    ("/admin/2fa", "admin.users"),
    ("/api/v1/auth/2fa/users", "admin.users"),
    ("/admin/permissions", "admin.permissions"),
    ("/api/v1/admin/permissions", "admin.permissions"),
    ("/api/v1/admin/roles", "admin.permissions"),
    ("/admin/interface", "admin.interface"),
    ("/api/v1/admin/interface", "admin.interface"),
    ("/admin/modules", "admin.modules"),
    ("/api/v1/admin/modules", "admin.modules"),
    ("/admin/options", "admin.options"),
    ("/api/v1/admin/options", "admin.options"),
    ("/admin/branding", "admin.options"),
    ("/admin/trash", "admin.trash"),
    ("/api/v1/admin/trash", "admin.trash"),
    ("/admin/audit", None),
    ("/api/v1/admin/audit", None),
    ("/admin/backups", None),
    ("/api/v1/admin/backups", None),
    ("/admin/personal-data", None),
    ("/api/v1/admin/personal-data", None),
    ("/admin/admin-rights", None),
    ("/api/v1/admin/admin-rights", None),
)
_READING = frozenset({"GET", "HEAD", "OPTIONS"})


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _is_purge(method: str, path: str) -> bool:
    for prefix in ("/admin/trash", "/api/v1/admin/trash"):
        if not _under(path, prefix):
            continue
        rest = path[len(prefix) :]
        if rest == "/purge-all" or rest.endswith("/purge"):
            return True
        # DELETE /api/v1/admin/trash/{kind}/{id} purges one record.
        return method == "DELETE" and prefix.startswith("/api/")
    return False


class UnknownAdminPath(LookupError):
    """A path of the admin area nobody named a right for: super-administrator only."""


def route_right(method: str, path: str) -> tuple[str, Level] | None:
    """(right, level) the request needs; None when the route checks the actor itself."""
    if path in ("/admin", "/admin/", "/admin/go"):
        return None
    if _is_purge(method, path):
        return "admin.purge", Level.WRITE
    level = Level.READ if method.upper() in _READING else Level.WRITE
    for prefix, key in sorted(_AREAS, key=lambda a: -len(a[0])):
        if _under(path, prefix):
            return (key, level) if key else None
    raise UnknownAdminPath(path)


def may_open(levels: dict[str, Level], href: str, superadmin: bool = False) -> bool:
    """Whether a page of the admin area opens with these levels (``admin_levels``); a
    page outside the named areas checks the actor itself and stays listed."""
    if module_superadmin_only(href):
        return superadmin
    try:
        needed = route_right("GET", href)
    except UnknownAdminPath:
        needed = module_area_right("GET", href)
    return needed is None or levels[needed[0]].rank >= needed[1].rank


# Settings pages of modules that reach outside the club's own data: the club's cloud
# storage, Telegram bot, club mail, where notifications are delivered, the attendance
# scanners, the data exchange page. They need ``admin.options`` (the payment details a
# right of their own) on top of the module's own "administrator" check
# (applied from the core where the module routers are mounted: ``require_module_area``).
# (prefix, right, only the methods that write). Reference data (disciplines, ranks,
# federations, membership plans, coaches...) stays the club's business data.
MODULE_AREAS: tuple[tuple[str, str, bool], ...] = (
    ("/admin/cloud", "admin.options", False),
    ("/api/v1/cloud/settings", "admin.options", False),
    ("/api/v1/cloud/connect", "admin.options", False),
    ("/api/v1/cloud/disconnect", "admin.options", False),
    ("/api/v1/cloud/areas", "admin.options", False),
    ("/api/v1/cloud/retry", "admin.options", False),
    # GET is any staff member's status of a file; POST .../restore is the administrator's.
    ("/api/v1/cloud/objects", "admin.options", True),
    ("/admin/telegram", "admin.options", False),
    ("/api/v1/telegram/status", "admin.options", False),
    ("/admin/club-mail", "admin.options", False),
    ("/api/v1/notifications/club-mail", "admin.options", False),
    ("/admin/notifications", "admin.options", False),
    ("/api/v1/notifications/destinations", "admin.options", False),
    ("/api/v1/notifications/deliveries", "admin.options", False),
    # The delivery status (Telegram, mail, dry run): the API twin of /admin/notifications.
    ("/api/v1/notifications/status", "admin.options", False),
    ("/admin/attendance-devices", "admin.options", False),
    ("/api/v1/attendance/devices", "admin.options", False),
    # The data exchange page: the installation's id and the club's import history.
    ("/admin/exchange", "admin.options", False),
    ("/api/v1/exchange/imports", "admin.options", False),
    ("/admin/payment-details", "admin.payment_details", False),
    ("/membership/payment-details", "admin.payment_details", False),
    ("/api/v1/membership/payment-details", "admin.payment_details", False),
)

# Module pages about the whole installation (the disk, the sizes of the backups): the
# super-administrator's alone, whatever rights an administrator holds.
MODULE_SUPERADMIN_AREAS: tuple[str, ...] = ("/admin/storage", "/api/v1/storage")


def module_superadmin_only(path: str) -> bool:
    return any(_under(path, prefix) for prefix in MODULE_SUPERADMIN_AREAS)


def module_area_right(method: str, path: str) -> tuple[str, Level] | None:
    """(right, level) a module's settings request needs from an administrator; None for
    every other path of a module."""
    reading = method.upper() in _READING
    for prefix, key, writes_only in MODULE_AREAS:
        if _under(path, prefix) and not (writes_only and reading):
            return key, Level.READ if reading else Level.WRITE
    return None


# Bringing back a file kept in the cloud (``admin.options`` above), not a deleted record.
_NOT_RECORD_RESTORE: tuple[str, ...] = ("/admin/cloud", "/api/v1/cloud")


def module_restore_right(method: str, path: str) -> tuple[str, Level] | None:
    """A deleted record restored from a module's own page (``.../restore``) needs what
    the trash needs to restore it: ``admin.trash`` "write" (owner's decision Q8, §10.7)."""
    if method.upper() in _READING or not path.endswith("/restore"):
        return None
    if any(_under(path, prefix) for prefix in _NOT_RECORD_RESTORE):
        return None
    return "admin.trash", Level.WRITE


def visible_users(actor: Actor) -> ColumnElement[bool]:
    """A filter on ``User`` for lists and pickers of people: the super-administrator is
    nobody else's to see (roles.md §10.7.3); he sees himself."""
    return true() if actor.is_superadmin else User.is_superadmin.is_(False)


def kept_hidden(db: Session, actor: Actor, before: Iterable[str | None]) -> list[str]:
    """The ids in ``before`` the actor cannot see (``visible_users``): his form never
    offered them, so saving it keeps them rather than dropping them."""
    ids = [i for i in before if i]
    if actor.is_superadmin or not ids:
        return []
    hidden = set(db.scalars(select(User.id).where(User.id.in_(ids), User.is_superadmin)))
    return [i for i in ids if i in hidden]
