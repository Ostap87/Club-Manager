"""What was changed in the sign-in data of an account and from which device, so that
«Це не я» can put it back (:mod:`app.core.auth.devices`).

``note`` is called where a person changes their own address, two-step sign-in, recovery
codes or another way that reaches the account (a reset channel, by its key: Telegram). It
keeps the value before and after: the address, the chat, or the encrypted key of the
authenticator, never a key or a code in the clear. None of it goes to a log or to the
change log. The rows are dropped after ``KEEP_DAYS``.

``undo`` goes back from the newest change while each one was made from a device in
question and nothing was changed since. So what the person did from a device of their own
stays: an old link can end sessions, but not undo a later protection.

* The address and the channels decide where the link for a new password goes. They go back
  also when the change came from a later device nobody has vouched for: a stranger who
  signs in twice is two devices.
* Two-step sign-in and the recovery codes go back only for the very device the person
  answers about, and for a later one that never had a message of its own. A later device
  with its own message has its own button.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import actor_for, record
from app.core.auth import totp
from app.core.auth.reset_channels import linked_channels
from app.core.db import utcnow
from app.core.models import KnownDevice, RecoveryCode, SignInChange, User

EMAIL = "email"
SECOND_STEP = "second_step"
CODES = "codes"

KEEP_DAYS = 30  # as long as a notice in the program stands
# A sign-in that must set two-step sign-in up does it before its device is known.
_ADOPT = timedelta(minutes=10)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def key_of(user: User) -> str | None:
    """The key two-step sign-in works with (encrypted), None: it is off."""
    return user.totp_secret if user.totp_enabled else None


def note(
    db: Session, user: User, kind: str, before: str | None = None, after: str | None = None
) -> None:
    """Remember a change the signed-in person made to their own account. What others change
    (an administrator, the command on the computer) is not noted. Not committed."""
    actor = actor_for(db)
    if actor.user_id != user.id:
        return
    now = utcnow()
    db.execute(
        delete(SignInChange)
        .where(SignInChange.created_at < now - timedelta(days=KEEP_DAYS))
        .execution_options(synchronize_session=False)
    )
    db.add(
        SignInChange(
            user_id=user.id,
            device_id=actor.device_id,
            kind=kind,
            before=before,
            after=after,
            created_at=now,
        )
    )


def link_made(db: Session, user_id: str, kind: str, before: str | None, after: str | None) -> None:
    """A code was used somewhere without a session (the chat with the bot): the note of the
    request that made the code gets what was linked before and after. Not committed."""
    row = db.scalar(
        select(SignInChange)
        .where(SignInChange.user_id == user_id, SignInChange.kind == kind)
        .order_by(SignInChange.created_at.desc(), SignInChange.id.desc())
        .limit(1)
    )
    if row is not None and row.before is None and row.after is None:
        row.before, row.after = before, after


def adopt(db: Session, user_id: str, device_id: str) -> None:
    """The setup just finished was made from this device. Not committed."""
    db.execute(
        update(SignInChange)
        .where(
            SignInChange.user_id == user_id,
            SignInChange.device_id.is_(None),
            SignInChange.kind == SECOND_STEP,
            SignInChange.created_at >= utcnow() - _ADOPT,
        )
        .values(device_id=device_id)
        .execution_options(synchronize_session=False)
    )


def _back(
    rows: list[SignInChange], value: str | None, doubted: Callable[[SignInChange], bool]
) -> str | None:
    """The value before the newest unbroken run of doubted changes."""
    for row in rows:
        if row.after != value or not doubted(row):
            break
        value = row.before
    return value


@dataclass(frozen=True)
class Undone:
    kinds: tuple[str, ...] = ()
    # Channels linked before that could not be linked again (their keys).
    lost: tuple[str, ...] = ()


def undo(db: Session, user: User, device: KnownDevice) -> Undone:
    """Put back what was changed from ``device`` (see above); returns what was. The caller
    holds the account and ends the sessions. Not committed."""
    came = _aware(device.created_at)
    devices = {
        d.id: d for d in db.scalars(select(KnownDevice).where(KnownDevice.user_id == user.id))
    }
    rows = list(
        db.scalars(
            select(SignInChange)
            .where(SignInChange.user_id == user.id)
            .order_by(SignInChange.created_at.desc(), SignInChange.id.desc())
        )
    )

    def of(*kinds: str) -> list[SignInChange]:
        return [r for r in rows if r.kind in kinds]

    def wide(row: SignInChange) -> bool:
        if row.device_id == device.id:
            return True
        if row.device_id is None:
            return False  # a session from before the devices were remembered
        other = devices.get(row.device_id)
        if other is None:
            return _aware(row.created_at) >= came
        return other.answered_at is None and _aware(other.created_at) > came

    def narrow(row: SignInChange) -> bool:
        if not wide(row):
            return False
        other = devices.get(row.device_id or "")
        return row.device_id == device.id or other is None or other.alarm_hash is None

    done: list[str] = []
    email = _back(of(EMAIL), user.email, wide)
    if email != user.email:
        user.email = email
        done.append(EMAIL)
    lost: list[str] = []
    for channel in linked_channels():
        notes = of(channel.key)
        if not notes:
            continue
        if wide(notes[0]):
            channel.stop_linking(db, user.id)
        now = channel.linked(db, user.id)
        # A code nobody used changed nothing.
        address = _back([r for r in notes if r.before != r.after], now, wide)
        if address != now:
            done.append(channel.key)
            if not channel.put_back(db, user.id, address):
                lost.append(channel.key)
    newest = next(iter(of(SECOND_STEP, CODES)), None)
    key = _back(of(SECOND_STEP), key_of(user), narrow)
    if key != key_of(user):
        user.totp_secret = key
        user.totp_enabled = key is not None
        user.totp_last_step = totp.current_step() if key else None
        done.append(SECOND_STEP)
    if newest is not None and narrow(newest):
        db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
        done.append(CODES)
    # A key somebody was shown but nobody confirmed is worth nothing any more.
    user.totp_next_secret = None
    if not user.totp_enabled:
        user.totp_secret = None
    if done:
        record(db, "sign_in_restored", "user", user.id, summary=", ".join(done))
    return Undone(tuple(done), tuple(lost))


__all__ = ["CODES", "EMAIL", "SECOND_STEP", "adopt", "key_of", "link_made", "note", "undo"]
