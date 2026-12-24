"""What was changed in the sign-in data of an account and from which device, so that
«Це не я» can put it back (:mod:`app.core.auth.devices`).

``note`` is called where a person changes their own address, two-step sign-in, recovery
codes or another way that reaches the account (a reset channel, by its key: Telegram). It
keeps the value before and after: the address, the chat, or the encrypted key of the
authenticator, never a key or a code in the clear. None of it goes to a log or to the
change log. ``undo`` looks at the last ``KEEP_DAYS`` days; older rows are dropped daily.

``undo`` goes back from the newest change while each one was made from a device in
question and nothing was changed since. So what the person did from a device of their own
stays: an old link can end sessions, but not undo a later protection.

* The address and the channels decide where the link for a new password goes. They go back
  when the change came from any new device nobody has vouched for, whichever of them the
  answer is about: a stranger who signs in twice is two devices, and the person may see
  the notice of the later one only. So the link never goes where such a device pointed.
* Two-step sign-in and the recovery codes go back only for an answer inside the program
  (``second_step``): the link of a letter may be read by whoever has a former mailbox. They
  go back for the very device the person answers about, and for a later one that has no
  notice of its own to be answered by: its link does not work and it was not refused by a
  letter (``KnownDevice.refused_at``). A later device with a link, or one refused by a
  letter already, keeps its notice, and its second step waits for the answer about itself.

What stands after all the answers does not depend on their order. A change that was put back
is forgotten, so the one before it is the newest again; the other changes of a refused device
are marked ``REFUSED`` and stay in doubt for every later answer, also when the device itself
is forgotten. The second step is marked only by an answer inside the program: after the link
of a letter its changes stay with the device, whose notice can still be answered. That a
letter refused a device is written on the device and not read from its link, which stops
working with the very answer: an answer about another device, before or after, finds the
same.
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

# Instead of the device: whoever made the change was not the owner.
REFUSED = "refused"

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
    db.add(
        SignInChange(
            user_id=user.id,
            device_id=actor.device_id,
            kind=kind,
            before=before,
            after=after,
            created_at=utcnow(),
        )
    )


def drop_old(db: Session) -> None:
    """The daily job (``app.core.jobs.core_jobs``). Commits."""
    db.execute(
        delete(SignInChange)
        .where(SignInChange.created_at < utcnow() - timedelta(days=KEEP_DAYS))
        .execution_options(synchronize_session=False)
    )
    db.commit()


def link_works(row: KnownDevice) -> bool:
    """The link «Це не я» of the message about this device can still be used."""
    return (
        row.alarm_hash is not None
        and row.alarm_expires_at is not None
        and _aware(row.alarm_expires_at) > utcnow()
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


def refuse(db: Session, device: KnownDevice) -> None:
    """The device is forgotten without an answer of its own (together with an earlier one,
    or as one too many): its changes stay in doubt. Not committed."""
    db.execute(
        update(SignInChange)
        .where(SignInChange.user_id == device.user_id, SignInChange.device_id == device.id)
        .values(device_id=REFUSED)
        .execution_options(synchronize_session=False)
    )


def vouch(db: Session, device: KnownDevice) -> None:
    """A device the account knows is forgotten as one too many: what was changed from it
    stays out of doubt, like a change from before the devices were remembered. Not
    committed."""
    db.execute(
        update(SignInChange)
        .where(SignInChange.user_id == device.user_id, SignInChange.device_id == device.id)
        .values(device_id=None)
        .execution_options(synchronize_session=False)
    )


def _back(
    rows: list[SignInChange], value: str | None, doubted: Callable[[SignInChange], bool]
) -> tuple[str | None, list[SignInChange]]:
    """The value before the newest unbroken run of doubted changes, and that run."""
    run = []
    for row in rows:
        if row.after != value or not doubted(row):
            break
        value = row.before
        run.append(row)
    return value, run


@dataclass(frozen=True)
class Undone:
    kinds: tuple[str, ...] = ()
    # Channels linked before that could not be linked again (their keys).
    lost: tuple[str, ...] = ()
    # Devices whose change of two-step sign-in or of the recovery codes stays.
    kept: frozenset[str] = frozenset()


def _recent(db: Session, user_id: str) -> list[SignInChange]:
    """The changes ``undo`` looks at, the newest first."""
    return list(
        db.scalars(
            select(SignInChange)
            .where(
                SignInChange.user_id == user_id,
                SignInChange.created_at >= utcnow() - timedelta(days=KEEP_DAYS),
            )
            .order_by(SignInChange.created_at.desc(), SignInChange.id.desc())
        )
    )


def _unvouched(db: Session, user_id: str) -> Callable[[SignInChange], bool]:
    """Was the change made from a new device nobody has vouched for, whichever it is."""
    devices = {
        d.id: d for d in db.scalars(select(KnownDevice).where(KnownDevice.user_id == user_id))
    }

    def way(row: SignInChange) -> bool:
        if row.device_id == REFUSED:
            return True
        if row.device_id is None:
            return False  # a session from before the devices were remembered
        other = devices.get(row.device_id)
        return other is None or other.waiting

    return way


def _ways_back(
    db: Session, user: User, rows: list[SignInChange], way: Callable[[SignInChange], bool]
) -> tuple[list[str], list[str], list[SignInChange]]:
    """The address and the channels go back over the changes ``way`` doubts: what was put
    back (kinds), the channels that could not be linked again, and the notes that went."""
    done: list[str] = []
    gone: list[SignInChange] = []
    email, run = _back([r for r in rows if r.kind == EMAIL], user.email, way)
    gone += run
    if email != user.email:
        user.email = email
        done.append(EMAIL)
    lost: list[str] = []
    for channel in linked_channels():
        notes = [r for r in rows if r.kind == channel.key]
        if not notes:
            continue
        if way(notes[0]):
            channel.stop_linking(db, user.id)
        now = channel.linked(db, user.id)
        # A code nobody used changed nothing.
        notes = [r for r in notes if r.before != r.after]
        address, run = _back(notes, now, way)
        gone += run
        if address != now:
            done.append(channel.key)
            if not channel.put_back(db, user.id, address):
                lost.append(channel.key)
                # Nothing is linked now. The change before goes on from there, so an
                # answer about it still finds the way to what was linked earlier.
                earlier = next(iter(notes[len(run) :]), None)
                if earlier is not None and earlier.after == address:
                    earlier.after = None
    return done, lost, gone


def standing_email(db: Session, user: User) -> str | None:
    """The address the account stands by: the one it has, unless a new device nobody has
    vouched for set it; then the last one before such changes. Changes nothing."""
    notes = [r for r in _recent(db, user.id) if r.kind == EMAIL]
    return _back(notes, user.email, _unvouched(db, user.id))[0]


def put_ways_back(db: Session, user: User, club_id: str | None = None) -> Undone:
    """Somebody else resets a credential of the account (``AuthService.forget_answers``):
    the address and the channels that new devices nobody has vouched for set go back, by
    the rule of «Це не я», so what the person is given next is not told to a stranger.
    Two-step sign-in is not touched. The caller holds the account. Not committed."""
    done, lost, gone = _ways_back(db, user, _recent(db, user.id), _unvouched(db, user.id))
    if done:
        # ``club_id``: the command on the computer has no session to take the club from.
        record(db, "sign_in_restored", "user", user.id, summary=", ".join(done), club_id=club_id)
    for row in gone:
        db.delete(row)
    db.flush()
    return Undone(tuple(done), tuple(lost))


def undo(db: Session, user: User, device: KnownDevice, *, second_step: bool) -> Undone:
    """Put back what was changed from ``device`` (see above); returns what was. The caller
    holds the account and ends the sessions. Not committed."""
    came = _aware(device.created_at)
    devices = {
        d.id: d for d in db.scalars(select(KnownDevice).where(KnownDevice.user_id == user.id))
    }
    rows = list(
        db.scalars(
            select(SignInChange)
            .where(
                SignInChange.user_id == user.id,
                SignInChange.created_at >= utcnow() - timedelta(days=KEEP_DAYS),
            )
            .order_by(SignInChange.created_at.desc(), SignInChange.id.desc())
        )
    )

    def of(*kinds: str) -> list[SignInChange]:
        return [r for r in rows if r.kind in kinds]

    def way(row: SignInChange) -> bool:
        """For the address and the channels: made from a device nobody has vouched for."""
        if row.device_id in (device.id, REFUSED):
            return True
        if row.device_id is None:
            return False  # a session from before the devices were remembered
        other = devices.get(row.device_id)
        return other is None or other.waiting

    def later(row: SignInChange) -> bool:
        """For the second step: this device, or one that came after it."""
        if row.device_id in (device.id, REFUSED):
            return True
        if row.device_id is None:
            return False
        other = devices.get(row.device_id)
        if other is None:
            return _aware(row.created_at) >= came
        return other.waiting and _aware(other.created_at) > came

    def narrow(row: SignInChange) -> bool:
        if not second_step or not later(row):
            return False
        other = devices.get(row.device_id or "")
        if row.device_id == device.id or other is None:
            return True
        return not link_works(other) and other.refused_at is None

    done, lost, gone = _ways_back(db, user, rows, way)
    newest = next(iter(of(SECOND_STEP, CODES)), None)
    key, run = _back(of(SECOND_STEP), key_of(user), narrow)
    gone += run
    moved = key != key_of(user)
    if moved:
        user.totp_secret = key
        user.totp_enabled = key is not None
        user.totp_last_step = totp.current_step() if key else None
        done.append(SECOND_STEP)
    # The codes go with the key they belong to, whichever new device made them.
    if newest is not None and (narrow(newest) or (moved and way(newest))):
        gone += [r for r in of(CODES) if narrow(r) or (moved and way(r))]
        db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
        done.append(CODES)
    # A key somebody was shown but nobody confirmed is worth nothing any more.
    user.totp_next_secret = None
    if not user.totp_enabled:
        user.totp_secret = None
    if done:
        record(db, "sign_in_restored", "user", user.id, summary=", ".join(done))
    kept = {
        r.device_id
        for r in of(SECOND_STEP, CODES)
        if r not in gone and way(r) and not narrow(r) and r.device_id and r.device_id != REFUSED
    }
    left = [r for r in rows if r not in gone]
    for row in gone:
        db.delete(row)
    for row in left:
        if row.device_id == device.id and (second_step or row.kind not in (SECOND_STEP, CODES)):
            row.device_id = REFUSED
    db.flush()
    return Undone(tuple(done), tuple(lost), frozenset(kept))


__all__ = [
    "CODES",
    "EMAIL",
    "REFUSED",
    "SECOND_STEP",
    "adopt",
    "drop_old",
    "key_of",
    "link_made",
    "link_works",
    "note",
    "put_ways_back",
    "refuse",
    "standing_email",
    "undo",
    "vouch",
]
