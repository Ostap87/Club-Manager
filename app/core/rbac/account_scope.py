"""Who may change the sign-in data of an account: its password, reset link, address,
two-step sign-in, sessions, and whether it is active or deleted.

An account is one for the whole installation, while an administrator acts in one club. So
the account of a person with the administrator's powers is protected wherever they hold
them: only the super-administrator changes it, and the owner of the account their own.
The administration of accounts asks here before it changes such data; the role and the
rights a person has in a club are that club's business and are not asked about here.

The refusal names no reason, except for an administrator of the actor's own club, who is
shown as one there anyway.
"""

from __future__ import annotations

from app.core.context import Actor
from app.core.models import Role, User
from app.core.rbac.service import PermissionDenied, SuperadminRequired

MESSAGE = "admin.users.error.protected"


class AccountProtected(PermissionDenied):
    def __init__(self) -> None:
        super().__init__("admin.users", MESSAGE)


def is_protected(user: User) -> bool:
    """The super-administrator, or an administrator (also a coach with the
    administrator's powers) of any club."""
    return user.is_superadmin or any(m.tier == Role.ADMIN for m in user.memberships)


def letter_clubs(user: User) -> list[str]:
    """The clubs whose own mail may carry a reset link of the account: for a protected
    person only those where they are an administrator themselves."""
    protected = is_protected(user)
    return [m.club_id for m in user.memberships if not protected or m.tier == Role.ADMIN]


def may_change_account(actor: Actor, user: User, *, own: bool = False) -> bool:
    """``own``: the action is also open to a protected person for their own account."""
    if actor.is_superadmin or not is_protected(user):
        return True
    return own and user.id == actor.user_id


def require_account_power(actor: Actor, user: User, *, own: bool = False) -> None:
    if may_change_account(actor, user, own=own):
        return
    if actor.club_id is not None and user.role_in(actor.club_id) == Role.ADMIN:
        raise SuperadminRequired()
    raise AccountProtected()
