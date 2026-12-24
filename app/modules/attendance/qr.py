"""QR attendance: the athletes' personal codes, the entrance devices and what a scan does.

**The code.** Every athlete has one attendance code: 40 random decimal digits (about 133
bits), kept as an opaque value in ``attendance_code``. Digits only, on purpose: a USB or
Bluetooth scanner types what it reads as keystrokes, and digits come out the same
whatever keyboard layout the computer at the entrance has; the QR code of digits is also
the smallest. The code says nothing about the athlete. A new code replaces the old one in
place, so the old card stops working at once.

**The device.** An entrance device is a link with a 256-bit random token that opens the
scan page of one member club without signing in. Only the SHA-256 of the token is kept.
A device that is switched off or deleted is not found any more, so its link is dead at
once.

**A scan** (``scan``) is matched to the training of the athlete's groups at the device's
member club now: from ``EARLY`` before the start to the end of the training, on the
club's clock; of several the nearest start wins. The trainings are read through the
registry, from the roster sources (``attendance.roster_source``: the groups module): the
sheet a training links to names its roster (``source``) and its start, the roster says
who is in it, ``Training.end`` when it is over. The mark is written by
``AttendanceService.apply`` into the session of that training, exactly like a coach's
mark, with ``AttendanceMark.source = "qr"``; nothing else counts the trainings of a
membership, so nothing else is written.

**The person at the reception.** Whoever has the right ``attendance.scan`` scans with a
phone of their own, signed in (``scan_by_person``): the same decision, for a member club
they work in. The mark, the audit log and the event name the person.

The device is nobody's account. A scan reads the schedule and writes its mark as a
reader of the device's club that no person can become: ``_device_actor`` (no user id; the
audit log names the device). Everything it is shown is ``ScanOutcome``: a first name with
the first letter of the surname, the training, the result.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time as monotonic_clock
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qs, urlsplit

import segno
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit.service import bind_actor, record
from app.core.clock import club_context, club_timezone
from app.core.config import get_settings
from app.core.context import Actor, ClubContext
from app.core.db import get_db, savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import get_translator
from app.core.models import AuditLog, Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import TenantRepository
from app.modules.athletes.flags import athlete_flags
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.athletes.service import MemberClubService
from app.modules.attendance.events import AttendanceScanned
from app.modules.attendance.extensions import (
    ROSTER_SOURCE,
    SCAN_NOTICE,
    Closed,
    Roster,
    RosterSource,
    ScanNotice,
)
from app.modules.attendance.models import (
    MARK_SOURCE_QR,
    AttendanceCode,
    AttendanceDevice,
    AttendanceMark,
    MarkStatus,
)
from app.modules.attendance.service import AttendanceService, lock_marks, parse_time

MODULE = "attendance"
CODE_ENTITY = "attendance_code"
SCAN = "attendance.scan"  # the right to scan the visitors with one's own phone
DEVICE_ENTITY = "attendance_device"

CODE_DIGITS = 40  # 10^40 values: about 133 bits
_CODE = re.compile(rf"[0-9]{{{CODE_DIGITS}}}")
DEVICE_NAME_MAX = 80

# A scan counts for a training from this long before its start...
EARLY = 30  # minutes
# ...until its end; a roster source that does not say when a training ends is taken as
# this long.
DEFAULT_LENGTH = 90  # minutes

# Scans of one device, per process: more than a queue at the door ever needs (three groups
# at once, some of them twice), and too few to try codes by the million.
RATE_LIMIT = 120
RATE_WINDOW = 60.0  # seconds

# What a scan can come to. Only the first writes a mark.
MARKED = "marked"
ALREADY = "already"
NO_TRAINING = "no_training"
OTHER_CLUB = "other_club"
INACTIVE = "inactive"
UNKNOWN = "unknown"
# The coach has changed or removed this athlete's QR mark of this training: the card does
# not undo the correction.
BY_COACH = "by_coach"
CANCELLED = "cancelled"  # the training of this hour is cancelled
MOVED = "moved"  # ... or takes place at another time
RESULTS = (
    MARKED,
    ALREADY,
    NO_TRAINING,
    OTHER_CLUB,
    INACTIVE,
    UNKNOWN,
    BY_COACH,
    CANCELLED,
    MOVED,
)
# Answers that are not a decision about the code; never an ``AttendanceScanned`` event.
# Over the rate limit nothing is looked up or written, not even the audit log (a flood
# of scans would fill it). A conflict with a coach's save at the same moment is rolled
# back and then written to the audit log on its own (``record_conflict``).
RATE_LIMITED = "rate_limited"
CONFLICT = "conflict"

# Colours of ``athlete.flags`` that send the athlete to the coach: the red warnings of
# the attendance sheet (no trainings left on the membership, a ban on training).
NOTICE_COLORS = frozenset({"red"})


# ---- the personal code -----------------------------------------------------------------------


def new_code() -> str:
    return f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"


def clean_code(raw: object) -> str | None:
    """What a scanner typed or a camera read, as a code; None when it cannot be one."""
    text = "".join(str(raw or "").split())
    return text if _CODE.fullmatch(text) else None


@lru_cache(maxsize=512)  # a page of the cabinet draws it, and so does the next page
def qr_svg(code: str) -> str:
    """The code as an inline SVG without a size of its own (the page gives it one), black
    on white: a scanner needs the contrast in the dark theme too. Never a Micro QR code:
    not every scanner reads those."""
    qr = segno.make_qr(code, error="m")
    return str(qr.svg_inline(border=3, dark="#000", light="#fff", omitsize=True))


def code_of(session: Session, club_id: str, athlete_id: str) -> AttendanceCode | None:
    found: AttendanceCode | None = session.scalar(
        select(AttendanceCode).where(
            AttendanceCode.club_id == club_id,
            AttendanceCode.athlete_id == athlete_id,
            AttendanceCode.deleted_at.is_(None),
        )
    )
    return found


def remember_scan(session: Session, club_id: str, outcome: ScanOutcome) -> None:
    """Leave the result by the athlete's code, for the phone that shows it. The caller
    commits. A code nobody has leaves nothing: there is no phone to tell."""
    if outcome.athlete_id is None:
        return
    row = code_of(session, club_id, outcome.athlete_id)
    if row is None:
        return
    moved = outcome.moved_to
    row.last_scan_at = utcnow()
    row.last_scan = {
        "result": outcome.result,
        "training": outcome.training,
        "start": outcome.start,
        "marked_at": outcome.marked_at,
        "notice": outcome.notice,
        "moved_to": [moved[0].isoformat(), moved[1]] if moved else None,
    }


def last_outcome(row: AttendanceCode) -> ScanOutcome | None:
    """What ``remember_scan`` left."""
    kept = row.last_scan
    if not isinstance(kept, dict) or kept.get("result") not in RESULTS:
        return None
    moved = kept.get("moved_to")
    return ScanOutcome(
        str(kept["result"]),
        training=str(kept.get("training") or ""),
        start=str(kept.get("start") or ""),
        marked_at=str(kept.get("marked_at") or ""),
        notice=bool(kept.get("notice")),
        moved_to=(date.fromisoformat(moved[0]), str(moved[1])) if moved else None,
    )


def ensure_code(session: Session, club_id: str, athlete_id: str) -> str:
    """The athlete's code; the first time it is asked for, it is made. Asking happens on
    pages that only read (the card, the cabinet), so a new code is stored through a
    short session of its own and does not wait for, or depend on, the caller's commit.
    Two first views at once: the unique index keeps one row, and both read it."""
    row = code_of(session, club_id, athlete_id)
    if row is not None:
        return row.token
    with get_db().session() as own:
        own.add(AttendanceCode(club_id=club_id, athlete_id=athlete_id, token=new_code()))
        try:
            own.commit()
        except IntegrityError:
            own.rollback()
        token = own.scalar(
            select(AttendanceCode.token).where(
                AttendanceCode.club_id == club_id, AttendanceCode.athlete_id == athlete_id
            )
        )
    assert token is not None
    return str(token)


def renew_code(session: Session, club_id: str, athlete_id: str) -> AttendanceCode:
    """Replace the athlete's code. The old one is gone with the flush: no scan finds it
    any more. The caller checked the right to do it and commits."""
    row = code_of(session, club_id, athlete_id)
    if row is None:
        row = AttendanceCode(club_id=club_id, athlete_id=athlete_id, token=new_code())
        session.add(row)
    else:
        row.token = new_code()
        row.issued_at = utcnow()
    session.flush()
    record(session, "renew", CODE_ENTITY, row.id, club_id=club_id)
    return row


# ---- entrance devices --------------------------------------------------------------------------


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_device_token() -> str:
    return secrets.token_urlsafe(32)  # 256 bits


class DeviceRepository(TenantRepository[AttendanceDevice]):
    model = AttendanceDevice


class DeviceService:
    """The administrator's side: the list of devices, a new one, on and off, a new link,
    deleting. Administrators of the club only, whatever grants a coach has."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        if not ctx.actor.is_admin:
            raise PermissionDenied("admin")
        self.session = session
        self.ctx = ctx
        self.repo = DeviceRepository(session, ctx)

    def clubs(self) -> Sequence[MemberClub]:
        return MemberClubService(self.session, self.ctx).visible()

    def list(self) -> Sequence[AttendanceDevice]:
        return self.repo.list(
            self.repo.query().order_by(AttendanceDevice.name, AttendanceDevice.id)
        )

    def get(self, device_id: str) -> AttendanceDevice:
        return self.repo.get(device_id)

    def create(self, name: object, member_club_id: object) -> tuple[AttendanceDevice, str]:
        """A new device and the token of its link, which is known only now."""
        errors: dict[str, str] = {}
        clean = " ".join(str(name or "").split())
        if not clean or len(clean) > DEVICE_NAME_MAX:
            errors["name"] = "attendance.devices.error.name"
        club_id = str(member_club_id or "")
        if club_id not in {c.id for c in self.clubs()}:
            errors["member_club_id"] = "attendance.error.club"
        if errors:
            raise ValidationFailed(errors)
        token = new_device_token()
        device = self.repo.add(
            AttendanceDevice(member_club_id=club_id, name=clean, token_hash=hash_token(token))
        )
        self.session.flush()
        return device, token

    def set_active(self, device: AttendanceDevice, active: bool) -> None:
        device.is_active = bool(active)

    def new_link(self, device: AttendanceDevice) -> str:
        """Another link for the same device; the old one stops working at once."""
        token = new_device_token()
        device.token_hash = hash_token(token)
        self.session.flush()
        record(self.session, "new_link", DEVICE_ENTITY, device.id)
        return token

    def delete(self, device: AttendanceDevice) -> None:
        """Gone for good as far as the link goes: the row stays for the audit log, and
        nothing brings the link back (a deleted device is not offered for a restore)."""
        device.is_active = False
        self.repo.soft_delete(device)


def device_by_token(session: Session, token: str) -> AttendanceDevice | None:
    """The live device of a link: switched on, not deleted, of a member club that is not
    deleted, in a club that has attendance switched on. Anything else is no device."""
    if not token or len(token) > 128:
        return None
    device: AttendanceDevice | None = session.scalar(
        select(AttendanceDevice)
        .join(MemberClub, MemberClub.id == AttendanceDevice.member_club_id)
        .where(
            AttendanceDevice.token_hash == hash_token(token),
            AttendanceDevice.deleted_at.is_(None),
            AttendanceDevice.is_active.is_(True),
            MemberClub.deleted_at.is_(None),
        )
    )
    if device is None or not ModuleAccess(session, device.club_id).is_enabled(MODULE):
        return None
    return device


class RateLimiter:
    """At most ``limit`` hits of one key in ``window`` seconds, counted in this process."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = monotonic_clock.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter(RATE_LIMIT, RATE_WINDOW)


# ---- a scan ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Slot:
    """A training of the athlete at the member club today."""

    source: str  # "group:<id>": whose roster it is
    label: str  # the name of the group
    member_club_id: str
    discipline_id: str | None
    start: time
    end: time
    closed: Closed | None = None  # cancelled or moved: a scan never counts for it


@dataclass(frozen=True)
class ScanOutcome:
    """Everything the device is told about a scan. No id of anybody goes to the page:
    ``athlete_id`` and ``session_id`` are for the audit log and the event."""

    result: str
    name: str = ""  # the first name and the first letter of the surname
    training: str = ""  # the group the scan was counted for
    start: str = ""  # "18:00"
    marked_at: str = ""  # "18:02": when the mark that is already there was written
    notice: bool = False  # "see the coach"
    moved_to: tuple[date, str] | None = None  # when a moved training takes place
    athlete_id: str | None = None
    session_id: str | None = None


def _device_actor(device: AttendanceDevice, ip: str | None) -> Actor:
    """Who a scan reads and writes as. Not a person and not an account: no user id, so
    no session, page or API call can ever be this actor. It reads the whole club (the
    schedule of every group, the warnings of the sheet) the way an administrator's
    query would, because the code scanned may be anybody's; what leaves the server is
    ``ScanOutcome``. The audit log shows the device by its name."""
    return Actor(
        user_id=None,
        display_name=f"QR: {device.name}",
        club_id=device.club_id,
        role=Role.ADMIN,
        ip=ip,
    )


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _end(start: time, raw: str) -> time:
    end = parse_time(raw)
    if end is not None and _minutes(end) > _minutes(start):
        return end
    last = min(_minutes(start) + DEFAULT_LENGTH, 23 * 60 + 59)
    return time(last // 60, last % 60)


def trainings_of(
    session: Session, ctx: ClubContext, athlete_id: str, member_club_id: str, now: datetime
) -> list[Slot]:
    """The trainings that a scan ``now`` may count for (``on_at``) at the member club whose
    roster has the athlete, read from the roster sources of the modules that are on for the
    club. Whom the other trainings of the day belong to is not asked: a club may have many."""
    day = now.date()
    access = ModuleAccess(session, ctx.club_id)
    found: list[Slot] = []
    for module, item in registry.extensions(ROSTER_SOURCE):
        if (
            not isinstance(item, RosterSource)
            or item.trainings is None
            or not access.is_enabled(module)
        ):
            continue
        rosters: dict[str, Roster | None] = {}
        for training in item.trainings(session, ctx, day):
            # The marking sheet of the training: /attendance?source=<key>:<value>&time=HH:MM
            query = parse_qs(urlsplit(training.href).query)
            source = (query.get("source") or [""])[0]
            start = parse_time((query.get("time") or [""])[0])
            key, _, value = source.partition(":")
            if key != item.key or not value or start is None:
                continue
            end = _end(start, training.end)
            if not on_at(start, end, now.time()):
                continue
            if source not in rosters:
                rosters[source] = item.resolve(session, ctx, value, day)
            roster = rosters[source]
            if (
                roster is None
                or roster.member_club_id != member_club_id
                or athlete_id not in roster.athlete_ids
            ):
                continue
            found.append(
                Slot(
                    source=source,
                    label=training.label,
                    member_club_id=roster.member_club_id,
                    discipline_id=roster.discipline_id,
                    start=start,
                    end=end,
                    closed=training.closed,
                )
            )
    return found


def on_at(start: time, end: time, now: time) -> bool:
    """Does a scan at ``now`` count for a training of these hours?"""
    return _minutes(start) - EARLY <= _minutes(now) <= _minutes(end)


def fitting(slots: Sequence[Slot], now: time) -> Slot | None:
    """The training a scan at ``now`` counts for: one that has begun, or begins within
    ``EARLY`` minutes, and is not over; of several, the nearest start."""
    at = _minutes(now)
    fit = [s for s in slots if on_at(s.start, s.end, now)]
    if not fit:
        return None
    return min(fit, key=lambda s: (abs(at - _minutes(s.start)), _minutes(s.start), s.source))


def needs_coach(session: Session, ctx: ClubContext, athlete_id: str, day: date) -> bool:
    """Should the device add "see the coach"? Asked before the mark is written: a module
    says so (``attendance.scan_notice``), or the attendance sheet of the day would show a
    red warning next to the athlete (no trainings left on the membership)."""
    access = ModuleAccess(session, ctx.club_id)
    for module, item in registry.extensions(SCAN_NOTICE):
        # A ScanNotice, or the bare function of a module that does not import attendance.
        check = item.check if isinstance(item, ScanNotice) else item
        if (
            callable(check)
            and access.is_enabled(module)
            and check(session, ctx.club_id, athlete_id, day)
        ):
            return True
    flags = athlete_flags(
        session,
        ctx,
        PermissionService(session, ctx.actor),
        [athlete_id],
        get_translator(get_settings().default_locale),
        day,
        training=True,
    )
    return any(f.color in NOTICE_COLORS for f in flags.get(athlete_id, []))


def _local_hhmm(session: Session, club_id: str, moment: datetime | None) -> str:
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(club_timezone(session, club_id)).strftime("%H:%M")


def _decide(
    session: Session,
    ctx: ClubContext,
    member_club_id: str,
    raw: object,
    name_of: Callable[[Athlete], str],
) -> ScanOutcome:
    """What the code comes to at ``member_club_id`` now; the mark is written when there is
    one to write. ``ctx`` reads the whole club, whoever scans: the code may be anybody's.
    ``name_of``: how much of a name whoever scans is shown."""
    club_id = ctx.club_id
    code = clean_code(raw)
    if code is None:
        return ScanOutcome(UNKNOWN)
    row = session.scalar(
        select(AttendanceCode).where(
            AttendanceCode.club_id == club_id,
            AttendanceCode.token == code,
            AttendanceCode.deleted_at.is_(None),
        )
    )
    athlete = (
        session.scalar(
            select(Athlete).where(
                Athlete.id == row.athlete_id,
                Athlete.club_id == club_id,
                Athlete.deleted_at.is_(None),
            )
        )
        if row is not None
        else None
    )
    # A code of another club of the installation, a replaced code and the code of a
    # deleted athlete all answer like a code nobody has.
    if athlete is None:
        return ScanOutcome(UNKNOWN)
    if athlete.status != AthleteStatus.ACTIVE.value:
        return ScanOutcome(INACTIVE, athlete_id=athlete.id)
    now = ctx.local_now()
    day = now.date()
    slots = trainings_of(session, ctx, athlete.id, member_club_id, now)
    slot = fitting([s for s in slots if s.closed is None], now.time())
    if slot is None:
        off = fitting([s for s in slots if s.closed is not None], now.time())
        if off is not None and off.closed is not None:
            # The device says that it is off, or when it is; the reason is not for a
            # public screen.
            return ScanOutcome(
                MOVED if off.closed.moved else CANCELLED,
                name=name_of(athlete),
                training=off.label,
                start=off.start.strftime("%H:%M"),
                moved_to=(off.closed.day, off.closed.time) if off.closed.day else None,
                athlete_id=athlete.id,
            )
        if athlete.member_club_id != member_club_id:
            return ScanOutcome(OTHER_CLUB, athlete_id=athlete.id)
        return ScanOutcome(NO_TRAINING, name=name_of(athlete), athlete_id=athlete.id)
    told: dict[str, Any] = {
        "name": name_of(athlete),
        "training": slot.label,
        "start": slot.start.strftime("%H:%M"),
        "athlete_id": athlete.id,
    }
    svc = AttendanceService(session, ctx, PermissionService(session, ctx.actor))
    existing = svc.find(slot.member_club_id, day, slot.discipline_id, slot.start, slot.source)
    mark: AttendanceMark | None = None
    if existing is not None:
        mark = next((m for m in existing.marks if m.athlete_id == athlete.id), None)
    if existing is not None and mark is not None and mark.status == MarkStatus.PRESENT.value:
        return ScanOutcome(
            ALREADY,
            marked_at=_local_hhmm(session, club_id, mark.updated_at),
            session_id=existing.id,
            **told,
        )
    if mark is not None and mark.status == MarkStatus.EXCUSED.value:
        # The coach knows why the athlete is not training today (ill, let off). The card
        # at the door does not turn that into "present", nor use up a training of the
        # membership; if the athlete trains after all, the coach changes the mark.
        return ScanOutcome(BY_COACH, session_id=existing.id if existing else None, **told)
    if existing is not None and _overruled(session, ctx, athlete.id, existing.id):
        # This card was counted for this training, and a person has changed or removed
        # the mark since (the athlete left, or somebody else's card was scanned). The
        # card at the door does not undo the correction, nor use up a training of the
        # membership again; the coach changes it on the sheet. An "absent" that the
        # coach's save gave a latecomer, who has not scanned yet, is not a correction:
        # the scan turns it into "present".
        return ScanOutcome(BY_COACH, session_id=existing.id, **told)
    notice = needs_coach(session, ctx, athlete.id, day)
    data: dict[str, object] = {"marks": {athlete.id: MarkStatus.PRESENT.value}}
    if existing is None:
        data.update(
            member_club_id=slot.member_club_id,
            held_on=day.isoformat(),
            discipline_id=slot.discipline_id,
            start_time=slot.start.strftime("%H:%M"),
            source=slot.source,
            note=None,
        )
    saved = svc.apply(data, existing, mark_source=MARK_SOURCE_QR, led=False)
    return ScanOutcome(MARKED, notice=notice, session_id=saved.id, **told)


def athlete_of_code(session: Session, ctx: ClubContext, raw: object) -> str | None:
    """The athlete of the club whose current code this is; None: a code nobody has."""
    code = clean_code(raw)
    if code is None:
        return None
    found: str | None = session.scalar(
        select(AttendanceCode.athlete_id).where(
            AttendanceCode.club_id == ctx.club_id,
            AttendanceCode.token == code,
            AttendanceCode.deleted_at.is_(None),
        )
    )
    return found


def _overruled(session: Session, ctx: ClubContext, athlete_id: str, session_id: str) -> bool:
    """Was the athlete's mark on the session written by a scan and then changed by a
    person? The mark itself does not remember (a person's change clears its source), the
    audit log does: a ``marked`` scan row of this athlete and session. Only scans of the
    last day are read (a scan counts for a training of today)."""
    rows = session.scalars(
        select(AuditLog.changes).where(
            AuditLog.club_id == ctx.club_id,
            AuditLog.created_at >= utcnow() - timedelta(days=1),
            AuditLog.entity_type.in_((DEVICE_ENTITY, CODE_ENTITY)),
            AuditLog.action == "scan",
            AuditLog.summary == MARKED,
        )
    )
    for changes in rows:
        if not isinstance(changes, dict):
            continue
        athlete = changes.get("athlete_id")
        sheet = changes.get("session_id")
        if (
            isinstance(athlete, list)
            and isinstance(sheet, list)
            and athlete[-1:] == [athlete_id]
            and sheet[-1:] == [session_id]
        ):
            return True
    return False


def public_name(athlete: Athlete) -> str:
    """What the device may show of a person: "Ivan K."."""
    initial = athlete.last_name.strip()[:1]
    return f"{athlete.first_name.strip()} {initial}." if initial else athlete.first_name.strip()


def scan(
    session: Session, device: AttendanceDevice, raw: object, *, ip: str | None = None
) -> ScanOutcome:
    """One scan at ``device``: decide, write the mark when there is one to write, put the
    result into the audit log and publish ``AttendanceScanned``. The caller commits,
    and asks ``limiter.allow(device.id)`` first: over the rate limit the caller answers
    without calling this, so nothing is read or written at all.

    Two scans of one training at once, also in two server processes, must not each find
    "no sheet of this training yet" and each start one (the training would be counted
    twice). So the scan takes the write lock before it reads: ``savepoint`` begins the
    transaction with it on SQLite, and on PostgreSQL the row of the member club is
    locked (``lock_marks``); the other scan waits and then finds the sheet the first one
    started."""
    actor = _device_actor(device, ip)
    bind_actor(session, actor)
    with savepoint(session):
        lock_marks(session, device.member_club_id)
        ctx = club_context(session, device.club_id, actor)
        outcome = _decide(session, ctx, device.member_club_id, raw, public_name)
        remember_scan(session, device.club_id, outcome)
        device.last_used_at = utcnow()
        record(
            session,
            "scan",
            DEVICE_ENTITY,
            device.id,
            summary=outcome.result,
            changes={
                "result": [None, outcome.result],
                "athlete_id": [None, outcome.athlete_id],
                "session_id": [None, outcome.session_id],
            },
            club_id=device.club_id,
        )
        bus.publish(
            session,
            AttendanceScanned(
                club_id=device.club_id,
                device_id=device.id,
                member_club_id=device.member_club_id,
                result=outcome.result,
                athlete_id=outcome.athlete_id,
                session_id=outcome.session_id,
                notice=outcome.notice,
            ),
        )
    return outcome


def record_conflict(session: Session, device: AttendanceDevice, *, ip: str | None = None) -> None:
    """The audit row of a scan whose transaction was rolled back (``CONFLICT``: a coach
    saved the same athlete's mark on the same sheet at the same moment). Nothing else is
    written and no event is published: the scan changed nothing. The caller commits."""
    bind_actor(session, _device_actor(device, ip))
    record(
        session,
        "scan",
        DEVICE_ENTITY,
        device.id,
        summary=CONFLICT,
        changes={"result": [None, CONFLICT]},
        club_id=device.club_id,
    )


# ---- a scan by a person --------------------------------------------------------------------


def may_scan(perms: PermissionService) -> bool:
    return perms.can(f"{SCAN}.create")


def scan_clubs(session: Session, ctx: ClubContext) -> Sequence[MemberClub]:
    """The member clubs the person may scan at: those they are assigned to, every one for
    an administrator."""
    return MemberClubService(session, ctx).visible()


def _scan_club(session: Session, ctx: ClubContext, member_club_id: str | None) -> str:
    """The club of the scan: the one asked for, or the only one there is."""
    clubs = [c.id for c in scan_clubs(session, ctx)]
    if not member_club_id and len(clubs) == 1:
        return clubs[0]
    if member_club_id not in clubs:
        raise ValidationFailed({"member_club_id": "attendance.error.club"})
    return str(member_club_id)


def scan_by_person(
    session: Session,
    ctx: ClubContext,
    perms: PermissionService,
    member_club_id: str | None,
    raw: object,
) -> ScanOutcome:
    """One scan with the phone of a signed-in person who may scan (``SCAN``): the decision,
    the lock and what is left behind are those of ``scan``. The caller commits and asks
    the rate limiter first.

    The person at the reception scans everybody who comes to their member club, and has
    no right to read the athletes, the groups or the attendance. So the decision reads
    with the reach of an administrator's query, as the device's does, through a context
    that never leaves this function; what comes back is ``ScanOutcome``. Everything
    written (the mark, the audit rows) is in the person's own name: the session is bound
    to them by the request."""
    perms.require(f"{SCAN}.create")
    club = _scan_club(session, ctx, member_club_id)
    with savepoint(session):
        lock_marks(session, club)
        reader = replace(ctx, actor=replace(ctx.actor, role=Role.ADMIN))
        outcome = _decide(session, reader, club, raw, lambda athlete: athlete.short_name)
        remember_scan(session, ctx.club_id, outcome)
        record_by_person(session, ctx, club, outcome)
        bus.publish(
            session,
            AttendanceScanned(
                club_id=ctx.club_id,
                actor_id=ctx.actor.user_id,
                member_club_id=club,
                result=outcome.result,
                athlete_id=outcome.athlete_id,
                session_id=outcome.session_id,
                notice=outcome.notice,
            ),
        )
    return outcome


def record_by_person(
    session: Session, ctx: ClubContext, member_club_id: str, outcome: ScanOutcome
) -> None:
    """The audit row: about the code that was read (none for a code nobody has). The
    scanner of one training (the today module) leaves one too, for ``_overruled``."""
    code = code_of(session, ctx.club_id, outcome.athlete_id) if outcome.athlete_id else None
    changes: dict[str, object] = {
        "result": [None, outcome.result],
        "member_club_id": [None, member_club_id],
    }
    if outcome.result != CONFLICT:
        changes["athlete_id"] = [None, outcome.athlete_id]
        changes["session_id"] = [None, outcome.session_id]
    record(
        session,
        "scan",
        CODE_ENTITY,
        code.id if code is not None else None,
        summary=outcome.result,
        changes=changes,
        club_id=ctx.club_id,
    )


def record_person_conflict(session: Session, ctx: ClubContext, member_club_id: str | None) -> None:
    """``record_conflict`` of a person's scan. The caller commits."""
    club = _scan_club(session, ctx, member_club_id)
    record_by_person(session, ctx, club, ScanOutcome(CONFLICT))
