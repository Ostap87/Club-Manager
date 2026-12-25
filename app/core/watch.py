"""Unusually many personal cards opened or taken out by one account in a short time.

A stolen session or a leaving member of the staff looks like this: hundreds of cards one
after another, or the whole list saved to a file. The application counts and tells the
super-administrator; it never blocks, because a warning that is wrong must not stop work.

* **Cards**: different athletes whose card one account opened within an hour, one by one
  or as a list of full cards through the API. The web list does not count: it is what the
  staff has open all day. The numbers are kept by the hour of the clock, and an hour of
  reading does not begin with it: every hour is counted together with the one before it,
  so cards opened on both sides of the turn of an hour add up. The same card opened again
  in the same or the next hour counts once: which cards those were is known only to the
  memory of the process, for those two hours, and is written nowhere. That memory is per
  process: after a restart, or with several worker processes, a card opened again may
  count once more. The numbers themselves are in the database and common to all processes.
* **Records**: people in the files, lists and contacts one account took out within 24 hours.

What is stored is a number per account and hour (``AccessTally``), for ``KEEP_DAYS`` days.
The limits are the club's (``Club.settings["personal_data"]``) and only the
super-administrator changes them (``app.core.admin.personal_data``). The notice is an item
of "Needs attention" and a letter with the account's name and the numbers: one a day for
an account and a kind, and one more when the number has grown ``GROWTH`` times since
(the letter said 150 cards, the whole list was read after it). A letter that could not go
(the mail was down) is tried again every hour for ``RETRY``.

The letter closes the number of the present hour as it told it: the row of that hour gets
the moment of the letter as its ``hour``, and what is opened afterwards begins a new row
of the same hour. So what was told stays known without another column, and the hour is
still counted as one (``_cards_peaks`` adds the rows of an hour up).

Every route that lets personal data out calls ``count_export`` next to its entry in the
change log (``tests/unit/test_watch.py`` checks), every page of a card ``count_card``, every
answer of the API with the contacts of many people ``count_cards``. Counting never breaks
what it counts: a failure is one line in the log.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit.service import actor_for
from app.core.config import Settings, get_settings
from app.core.db import begin_write, savepoint, utcnow
from app.core.i18n import get_translator
from app.core.jobs import ScheduledJob, partly_failed, session_job
from app.core.mailer import mailer_for
from app.core.models import AccessTally, Club, User

log = logging.getLogger(__name__)

SETTINGS_KEY = "personal_data"
PAGE = "/admin/personal-data"

KEEP_DAYS = 14
EXPORT_WINDOW = timedelta(hours=24)
HOUR = timedelta(hours=1)
# A letter goes again when the number is this many times the one the last letter told.
GROWTH = 3
# How long a letter that did not go out (no mail that day) is tried again.
RETRY = timedelta(days=3)


@dataclass(frozen=True)
class Limit:
    key: str
    default: int
    min: int
    max: int


# Two or three full groups in one evening are 60-90 different athletes, and a coach opens
# the cards of a few of them; a hundred within one hour is a list being read through.
CARDS = Limit("cards", 100, 20, 2000)
# A group's list is 20-40 people, saved several times a day; the club's list is hundreds.
RECORDS = Limit("records", 300, 50, 20000)
LIMITS = (CARDS, RECORDS)


def stored(club: Club | None) -> dict[str, Any]:
    """The club's choices about personal data (limits and periods), as stored."""
    found = (club.settings or {}).get(SETTINGS_KEY) if club is not None else None
    return dict(found) if isinstance(found, dict) else {}


def number(values: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    """A stored number, or the default when it is missing or not one the page accepts."""
    value = values.get(key)
    good = isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
    return value if good else default  # type: ignore[return-value]


def limits(session: Session, club_id: str) -> dict[str, int]:
    values = stored(session.get(Club, club_id))
    return {
        limit.key: number(values, limit.key, limit.default, limit.min, limit.max)
        for limit in LIMITS
    }


# ---- counting -------------------------------------------------------------------------------

_lock = threading.Lock()
# (club, account) -> the hour -> the cards counted in it; this hour and the one before.
# Memory only.
_opened: dict[tuple[str, str], dict[datetime, set[str]]] = {}


def forget_opened() -> None:
    """Drop what the memory holds (tests)."""
    with _lock:
        _opened.clear()


def _hour(now: datetime) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0)


def _first_time(club_id: str, user_id: str, ids: Iterable[str], hour: datetime) -> set[str]:
    """Those of ``ids`` this account has not been counted for in this hour or the one
    before: two hours next to each other are added up (``_cards_peaks``), and a card must
    be in that sum once."""
    kept = (hour, hour - HOUR)
    with _lock:
        for key, hours in list(_opened.items()):
            for old in [h for h in hours if h not in kept]:
                del hours[old]
            if not hours:
                del _opened[key]
        hours = _opened.setdefault((club_id, user_id), {})
        new = set(ids) - hours.get(hour, set()) - hours.get(hour - HOUR, set())
        hours.setdefault(hour, set()).update(new)
        return new


def _forget(club_id: str, user_id: str, ids: set[str], hour: datetime) -> None:
    with _lock:
        _opened.get((club_id, user_id), {}).get(hour, set()).difference_update(ids)


def _add(session: Session, club_id: str, user_id: str, hour: datetime, **more: int) -> None:
    here = (
        AccessTally.club_id == club_id,
        AccessTally.user_id == user_id,
        AccessTally.hour == hour,
    )
    raise_by = {k: getattr(AccessTally, k) + n for k, n in more.items()}
    grow = update(AccessTally).where(*here).values(raise_by)
    grow = grow.execution_options(synchronize_session=False)
    if session.execute(grow).rowcount:  # type: ignore[attr-defined]
        return
    try:
        with savepoint(session):
            session.add(AccessTally(club_id=club_id, user_id=user_id, hour=hour, **more))
            session.flush()
    except IntegrityError:  # another request of the same account was first
        session.execute(grow)


def count_export(session: Session, records: int) -> None:
    """``records`` people's data leave the program through the current request. In the
    transaction of the entry in the change log: the caller commits both. When the number
    cannot be written, the export and its entry still go on."""
    actor = actor_for(session)
    if actor.user_id is None or actor.club_id is None or records <= 0:
        return
    # The lock first, outside of what may fail quietly: without it nothing can be written,
    # the entry of the change log neither, and then the export must not go out.
    begin_write(session)
    session.flush()  # the entry of the change log is not part of what may be undone here
    try:
        with savepoint(session):
            _add(session, actor.club_id, actor.user_id, _hour(utcnow()), records=records)
    except Exception as e:
        log.warning("An export was not counted: %s", type(e).__name__)


def count_card(session: Session, athlete_id: str) -> None:
    """The current account opened the card of an athlete. Called when the answer is ready:
    it commits its own number, and a failure is logged and changes nothing for the person."""
    count_cards(session, (athlete_id,))


def count_cards(session: Session, athlete_ids: Iterable[str]) -> None:
    """The same for an answer of the API with the full cards or the contacts of many."""
    actor = actor_for(session)
    if actor.user_id is None or actor.club_id is None:
        return
    hour = _hour(utcnow())
    new = _first_time(actor.club_id, actor.user_id, athlete_ids, hour)
    if not new:
        return
    try:
        _add(session, actor.club_id, actor.user_id, hour, cards=len(new))
        session.commit()
    except Exception as e:
        session.rollback()
        _forget(actor.club_id, actor.user_id, new, hour)
        log.warning("Opened cards were not counted: %s", type(e).__name__)


# ---- what is unusual ------------------------------------------------------------------------


@dataclass(frozen=True)
class Alert:
    """One account over a limit on one day. ``at``: the last hour it was over; ``count``:
    the most within one window; ``told``: a letter about it went out and the number has
    not grown ``GROWTH`` times since."""

    user_id: str
    name: str
    kind: str  # "cards" | "records"
    count: int
    limit: int
    at: datetime
    told: bool


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _cards_peaks(rows: list[AccessTally], limit: int) -> Iterable[tuple[datetime, int]]:
    """The hours in which, together with the hour before, more cards were opened than the
    limit: fixed hours of the clock would let 99 cards at 11:59 and 99 at 12:00 pass a
    limit of 100. An hour may be in several rows (a letter closes one, see ``_tell``)."""
    by_hour: dict[datetime, int] = {}
    for row in rows:
        if row.cards:
            hour = _hour(_aware(row.hour))
            by_hour[hour] = by_hour.get(hour, 0) + row.cards
    for hour in sorted(by_hour):
        total = by_hour[hour] + by_hour.get(hour - HOUR, 0)
        if total > limit:
            yield hour, total


def _records_peaks(rows: list[AccessTally], limit: int) -> Iterable[tuple[datetime, int]]:
    """The 24-hour windows (by their last hour) with more records than the limit. One large
    export is within the windows of two days: on the next day it is told again only when
    what was taken out after it is over the limit by itself."""
    known: datetime | None = None  # the last hour already told about
    for i, last in enumerate(rows):
        if not last.records:
            continue
        start = _aware(last.hour) - EXPORT_WINDOW
        window = [r for r in rows[: i + 1] if _aware(r.hour) > start]
        total = sum(r.records for r in window)
        if total <= limit:
            continue
        at = _aware(last.hour)
        since_known = sum(r.records for r in window if known is None or _aware(r.hour) > known)
        if known is not None and at.date() != known.date() and since_known <= limit:
            continue
        known = at
        yield at, total


def _peaks(
    rows: list[AccessTally], allowed: dict[str, int]
) -> dict[tuple[str, date], tuple[datetime, int]]:
    """(kind, day) -> (the last hour over the limit, the most within one window)."""
    out: dict[tuple[str, date], tuple[datetime, int]] = {}
    found = (
        (CARDS.key, _cards_peaks(rows, allowed[CARDS.key])),
        (RECORDS.key, _records_peaks(rows, allowed[RECORDS.key])),
    )
    for kind, peaks in found:
        for at, count in peaks:
            known = out.get((kind, at.date()))
            out[(kind, at.date())] = (_hour(at), max(count, known[1] if known else 0))
    return out


def _as_told(rows: list[AccessTally], day: date) -> list[AccessTally]:
    """The numbers as the last letter about ``day`` knew them: the days before it, and of
    the day itself the rows a letter marked (it closes the hour it is sent in, so a marked
    row does not grow)."""
    return [
        r
        for r in rows
        if _aware(r.hour).date() < day or (r.told_at is not None and _aware(r.hour).date() == day)
    ]


def alerts(session: Session, club_id: str, *, now: datetime | None = None) -> list[Alert]:
    """The accounts over a limit in the last ``KEEP_DAYS`` days, the newest first, at most
    one per account, kind and day (UTC). The first hours of the period lack the numbers
    before them, which went with their days."""
    now = now or utcnow()
    since = now - timedelta(days=KEEP_DAYS)
    by_user: dict[str, list[AccessTally]] = {}
    for row in session.scalars(
        select(AccessTally)
        .where(
            AccessTally.club_id == club_id,
            AccessTally.hour >= since,
            AccessTally.hour <= now,  # not what a clock that was ahead has written
        )
        .order_by(AccessTally.hour)
        .execution_options(populate_existing=True)
    ):
        by_user.setdefault(row.user_id, []).append(row)
    if not by_user:
        return []
    allowed = limits(session, club_id)
    names = {
        u.id: u.display_name for u in session.scalars(select(User).where(User.id.in_(by_user)))
    }
    out: list[Alert] = []
    for user_id, rows in by_user.items():
        told_days = {_aware(r.hour).date() for r in rows if r.told_at is not None}
        for (kind, day), (at, count) in _peaks(rows, allowed).items():
            # What the letter about that day said of this kind, if one did.
            said = None
            if day in told_days:
                said = _peaks(_as_told(rows, day), allowed).get((kind, day))
            out.append(
                Alert(
                    user_id=user_id,
                    name=names.get(user_id, ""),
                    kind=kind,
                    count=count,
                    limit=allowed[kind],
                    at=at,
                    told=said is not None and count < GROWTH * said[1],
                )
            )
    return sorted(out, key=lambda a: (a.at, a.name, a.kind), reverse=True)


# ---- the letter and the clean-up --------------------------------------------------------------


def _tell(session: Session, settings: Settings, club_id: str) -> int:
    """One letter to the super-administrator about the accounts nobody was told about yet
    (or whose number has grown ``GROWTH`` times since the letter). Without mail the item
    of "Needs attention" is the notice; a letter that does not go out is tried again by
    the next runs, for ``RETRY``."""
    now = utcnow()
    fresh = [a for a in alerts(session, club_id, now=now) if not a.told and a.at >= now - RETRY]
    if not fresh:
        return 0
    mailer = mailer_for(session, settings, club_id)
    if mailer is None:
        return 0
    t = get_translator(settings.default_locale)
    lines = [t.ngettext(f"watch.alert.{a.kind}", a.count, name=a.name) for a in fresh]
    link = f"{settings.public_url.rstrip('/')}{PAGE}" if settings.public_url else ""
    text = "\n".join([t.gettext("watch.letter.text"), "", *lines, "", link]).rstrip()
    addresses = session.scalars(
        select(User.email).where(
            User.is_superadmin.is_(True),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            User.email.is_not(None),
        )
    ).all()
    subject = t.gettext("watch.letter.subject")
    sent = [mailer.send(session, settings, club_id, to, subject, text) for to in addresses if to]
    if not any(sent):
        return 0
    hour = _hour(now)
    for a in fresh:
        day = a.at.replace(hour=0, minute=0, second=0, microsecond=0)
        of_account = (AccessTally.club_id == club_id, AccessTally.user_id == a.user_id)
        session.execute(
            update(AccessTally)
            .where(
                *of_account,
                AccessTally.hour >= day,
                AccessTally.hour < day + timedelta(days=1),
            )
            .values(told_at=now)
            .execution_options(synchronize_session=False)
        )
        if day <= hour < day + timedelta(days=1) and now > hour:
            # The number of the present hour stays as the letter told it: what is opened
            # from now on begins a new row of the hour (``_add`` looks for the exact hour).
            session.execute(
                update(AccessTally)
                .where(*of_account, AccessTally.hour == hour)
                .values(hour=now)
                .execution_options(synchronize_session=False)
            )
    return len(fresh)


def run(session: Session, settings: Settings | None = None) -> int:
    """The hourly job: letters, club by club, then the numbers past their days go."""
    settings = settings or get_settings()
    told = 0
    for club_id in list(session.scalars(select(Club.id).order_by(Club.id))):
        try:
            told += _tell(session, settings, club_id)
            session.commit()
        except Exception as e:
            session.rollback()
            log.error("Notice about opened cards failed for %s: %s", club_id, type(e).__name__)
            partly_failed(e)
    now = utcnow()
    session.execute(
        delete(AccessTally).where(
            or_(
                AccessTally.hour < now - timedelta(days=KEEP_DAYS),
                AccessTally.hour > now + EXPORT_WINDOW,  # written by a clock that was ahead
            )
        )
    )
    session.commit()
    return told


def _job(session: Session) -> None:
    run(session)


JOBS = [
    ScheduledJob(
        "core.watch",
        session_job(_job),
        {"minute": 40},
        description="Tell about unusually many opened or exported cards; drop old numbers",
    )
]
