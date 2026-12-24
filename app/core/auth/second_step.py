"""Who must use two-step sign-in, and since when.

* Administrators and the super-administrator: always. After the upgrade that brought the
  rule (``installation_mark`` "second_step", written by core_0023) they have
  ``GRACE_DAYS`` days: they sign in as before and a reminder stands on every page.
  ``SCM_REQUIRE_2FA_FOR_ADMINS=true`` asks at once, without these days.
* The other staff: when the club switched ``core.staff_second_step`` on, ``GRACE_DAYS``
  days after it did. Off (the default): they are invited to do it for themselves.
* Accounts of the cabinet: never asked.

When the days are over nobody is shut out: after the right password (or at the next page
of a session that is open) the person is led to set it up and gets no further until it is
done. One who lost the phone and the recovery codes: another administrator, or
``python -m app.cli reset-2fa`` on the computer itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import ClubOptionValue, InstallationMark, Role, User, UserSession
from app.core.prefs import get_pref, set_pref

GRACE_DAYS = 14
# In the last days the reminder cannot be put off any more.
LAST_DAYS = 3
MARK = "second_step"
SETUP_PATH = "/account/2fa"
PREF = "account.second_step"
# The invitation comes back this long after it was put off.
INVITE_AGAIN = timedelta(days=28)
_INVITED = "invite:"

# What still opens while two-step sign-in must be set up first: the person's own setup,
# password and way out, each by its exact path. Nothing under them is let through, so
# what an administrator does for other people there (``/api/v1/auth/2fa/users``) waits
# like everything else.
_ALLOWED = frozenset(
    {
        SETUP_PATH,
        f"{SETUP_PATH}/setup",
        f"{SETUP_PATH}/confirm",
        "/logout",
        "/account/confirm",  # setting it up in an open session asks who is there
        "/account/password",
        "/api/v1/auth/2fa",
        "/api/v1/auth/2fa/setup",
        "/api/v1/auth/2fa/confirm",
        "/api/v1/auth/confirm",
        "/api/v1/auth/logout",
        "/api/v1/auth/password",
        "/api/v1/auth/me",
    }
)


class SecondStepRequired(Exception):
    """The days are over: two-step sign-in must be set up before anything else."""


@dataclass(frozen=True)
class Duty:
    required: bool
    # From when nothing else opens; None with ``required``: at once.
    due_at: datetime | None = None

    @property
    def overdue(self) -> bool:
        return self.required and (self.due_at is None or self.due_at <= utcnow())

    @property
    def days_left(self) -> int:
        if self.due_at is None:
            return 0
        return max(0, -((utcnow() - self.due_at) // timedelta(days=1)))


FREE = Duty(False)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _start(db: Session) -> datetime:
    """The moment of the upgrade. Without the row (removed by hand) the days begin now:
    a lost mark must never ask anybody sooner."""
    mark = db.get(InstallationMark, MARK)
    return _aware(mark.at) if mark is not None else utcnow()


def duty(db: Session, settings: Settings, user: User, club_id: str) -> Duty:
    role = Role.ADMIN if user.is_superadmin else user.role_in(club_id)
    if role == Role.ADMIN:
        if settings.require_2fa_for_admins:
            return Duty(True)
        return Duty(True, _start(db) + timedelta(days=GRACE_DAYS))
    if role != Role.COACH:
        return FREE
    from app.core.options import STAFF_SECOND_STEP, ClubOptions  # reads the modules

    if not ClubOptions(db, club_id).get(STAFF_SECOND_STEP):
        return FREE
    since = db.scalar(
        select(ClubOptionValue.updated_at).where(
            ClubOptionValue.club_id == club_id, ClubOptionValue.key == STAFF_SECOND_STEP
        )
    )
    return Duty(True, _aware(since or utcnow()) + timedelta(days=GRACE_DAYS))


def path_allowed(path: str) -> bool:
    return path in _ALLOWED


def blocks(db: Session, settings: Settings, user: User, session: UserSession) -> bool:
    """Whether this account must set two-step sign-in up before it goes on."""
    return not user.totp_enabled and duty(db, settings, user, session.club_id).overdue


# ---- the reminder on the pages -------------------------------------------------------------


def reminder(
    db: Session, settings: Settings, user: User, club_id: str, today: date, *, start_page: bool
) -> dict[str, Any] | None:
    """What the page says about two-step sign-in, or None: ``{"kind": "due", "due_at",
    "days", "later"}`` while the days run, ``{"kind": "invite"}`` on the start page of a
    member of staff nobody asks."""
    if user.totp_enabled:
        return None
    role = Role.ADMIN if user.is_superadmin else user.role_in(club_id)
    if role not in (Role.ADMIN, Role.COACH):
        return None
    found = duty(db, settings, user, club_id)
    if not found.required:
        if not start_page or _declined(get_pref(db, user.id, club_id, PREF), today):
            return None
        return {"kind": "invite"}
    if found.overdue:
        return None  # the setup page itself says it
    later = found.days_left > LAST_DAYS
    if later and get_pref(db, user.id, club_id, PREF) == today.isoformat():
        return None
    return {"kind": "due", "due_at": found.due_at, "days": found.days_left, "later": later}


def _declined(value: Any, today: date) -> bool:
    """The invitation was put off in the last weeks."""
    if not isinstance(value, str) or not value.startswith(_INVITED):
        return False
    try:
        since = date.fromisoformat(value.removeprefix(_INVITED))
    except ValueError:
        return False
    return today < since + INVITE_AGAIN


def put_off(db: Session, settings: Settings, user: User, club_id: str, today: date) -> None:
    """The reminder is hidden until tomorrow; the invitation for some weeks
    (``INVITE_AGAIN``). Not committed."""
    asked = duty(db, settings, user, club_id).required
    set_pref(db, user.id, club_id, PREF, ("" if asked else _INVITED) + today.isoformat())
