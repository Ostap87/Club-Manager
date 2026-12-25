"""The monthly letter: who gets it, what it says, and the job of the 1st of the month.

Every recipient gets the figures he may see himself: the summary is built with his own
context (an administrator: the whole club; a coach: his member clubs and only the
sections his rights open). The letter holds totals and a link, never a name, a phone, an
e-mail address or the money of one athlete.

E-mail goes through the mailer of the club (``app.core.mailer.mailer_for``); without one
nothing is mailed. Telegram goes through the delivery queue of the notifications module
(``delivery.queue``) to those who chose Telegram in their notification settings, while
that module is installed and switched on; its dispatch job sends it.

The job sends a month at most once per club: the letter is recorded in the change log
(``summary_letter`` / ``summary_auto``, the month as the id) before it goes, and a month
that is recorded is not sent again. «Надіслати зараз» of an administrator always sends
and is recorded as ``summary_send``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from app.core import clock
from app.core.audit.service import record
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import begin_write, utcnow
from app.core.i18n import Translator, get_translator
from app.core.jobs import partly_failed
from app.core.mailer import mailer_for
from app.core.models import AuditLog, Club, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.options import ClubOptions
from app.core.rbac.service import PermissionService
from app.core.storage import storage_settings
from app.core.ui import module_hidden
from app.modules.summary.options import ADMINS_AND_COACHES, RECIPIENTS, SEND
from app.modules.summary.service import (
    MODULE,
    SUMMARY,
    Summary,
    SummaryService,
    default_month,
    month_key,
)

log = logging.getLogger("scm.summary")

ENTITY = "summary_letter"  # the change log's entity type of a sent letter
AUTO = "summary_auto"  # the job's letter of a month (at most one per club and month)
TAKEN_BACK = "summary_auto_early"  # a claim of a month that was not over: it does not count
MANUAL = "summary_send"  # «Надіслати зараз»
KIND = "summary_monthly"  # the kind of a Telegram delivery of the notifications module
SEND_HOUR = 8  # the club's time on the 1st
# The program runs on the club's own machine: when it is off for the whole 1st, the
# month's letter still goes at the first run up to the end of this day of the month.
CATCH_UP_LAST_DAY = 7


@dataclass(frozen=True)
class Recipient:
    user_id: str
    name: str
    email: str | None
    role: Role


@dataclass
class Letter:
    recipient: Recipient
    subject: str
    text: str


@dataclass
class SendResult:
    emails: int = 0
    telegrams: int = 0
    letters: list[Letter] = field(default_factory=list)

    @property
    def sent(self) -> int:
        return self.emails + self.telegrams


def page_path(first: date) -> str:
    return f"/summary?month={month_key(first)}"


def month_label(t: Translator, first: date) -> str:
    return t.gettext(
        "summary.month_year", month=t.gettext(f"summary.month.{first.month}"), year=first.year
    )


def _members(session: Session, club_id: str, role: Role) -> list[User]:
    return list(
        session.scalars(
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == club_id,
                UserClub.role == role.value,
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(User.display_name, User.id)
        )
    )


def _actor(club_id: str, user: User, role: Role) -> Actor:
    return Actor(user.id, user.display_name, club_id, role, is_superadmin=user.is_superadmin)


def recipients(session: Session, club_id: str) -> list[Recipient]:
    """The administrators of the club; with the option «Адміністратори й тренери» also
    the coaches who may read the summary (the module on for coaches, not hidden)."""
    out = [
        Recipient(u.id, u.display_name, u.email, Role.ADMIN)
        for u in _members(session, club_id, Role.ADMIN)
    ]
    if ClubOptions(session, club_id).get(RECIPIENTS) != ADMINS_AND_COACHES:
        return out
    if not ModuleAccess(session, club_id).is_enabled(MODULE, Role.COACH):
        return out
    for u in _members(session, club_id, Role.COACH):
        actor = _actor(club_id, u, Role.COACH)
        if not PermissionService(session, actor).can_read(SUMMARY):
            continue
        if module_hidden(session, actor, MODULE):
            continue
        out.append(Recipient(u.id, u.display_name, u.email, Role.COACH))
    return out


def compose(t: Translator, club_name: str, summary: Summary, link: str) -> tuple[str, str] | None:
    """Subject and plain text of the letter; None when there is nothing to say. Only the
    lines of the sections (totals) and the link go in."""
    label = month_label(t, summary.month)
    body: list[str] = [t.gettext("summary.mail.intro", month=label, club=club_name), ""]
    any_lines = False
    for section in summary.sections:
        if section.spec.lines is None:
            continue
        lines = section.spec.lines(section.data, t)
        if not lines:
            continue
        any_lines = True
        body.append(t.gettext(section.title_key))
        body += [f"- {line}" for line in lines]
        body.append("")
    if not any_lines:
        return None
    body.append(t.gettext("summary.mail.link", link=link))
    return t.gettext("summary.mail.subject", month=label, club=club_name), "\n".join(body)


def letters(session: Session, settings: Settings, club_id: str, first: date) -> list[Letter]:
    """One letter per recipient, each with the figures that recipient may see."""
    club = session.get(Club, club_id)
    if club is None:
        return []
    t = get_translator(settings.default_locale)
    path = page_path(first)
    link = f"{settings.public_url.rstrip('/')}{path}" if settings.public_url else path
    out = []
    for r in recipients(session, club_id):
        user = session.get(User, r.user_id)
        if user is None:
            continue
        ctx = clock.club_context(session, club_id, _actor(club_id, user, r.role))
        summary = SummaryService(session, ctx).build(first)
        composed = compose(t, club.name, summary, link)
        if composed is not None:
            out.append(Letter(r, *composed))
    return out


def _said(text: str) -> set[tuple[str, str]]:
    """What a letter speaks of: (title of the section, name of the figure), no numbers."""
    out, title = set(), ""
    for line in text.splitlines():
        if line.startswith("- "):
            out.add((title, line.partition(":")[0]))
        elif line:
            title = line
    return out


def still_allowed(session: Session, club_id: str, user_id: str, link: str, text: str) -> bool:
    """A queued Telegram letter, right before it goes: is the user still a recipient, and
    would a letter composed now still name every figure this one names? A right taken away
    after queueing (or an administrator who is a coach now) keeps the letter from going."""
    found = next((r for r in recipients(session, club_id) if r.user_id == user_id), None)
    user = session.get(User, user_id)
    if found is None or user is None:
        return False
    said = _said(text)
    if not said:
        return True
    year, _, month = link.rpartition("month=")[2].partition("-")
    if not (year.isdigit() and month.isdigit()):
        return False  # figures of an unknown month: nothing to compare them with
    t = get_translator(storage_settings().default_locale)
    titles = {title for title, _figure in said}
    ctx = clock.club_context(session, club_id, _actor(club_id, user, found.role))
    now = SummaryService(session, ctx).build(
        date(int(year), int(month), 1), only=lambda s: t.gettext(s.title_key) in titles
    )
    composed = compose(t, "", now, "")
    return composed is not None and said <= _said(composed[1])


def _telegram_targets(session: Session, club_id: str, user_id: str) -> list[str]:
    """The Telegram chats the user receives notifications in; none while the
    notifications module is not installed or switched off for the club.

    The user's choice of reminder kinds (``delivery.wants``) is not asked: the monthly
    letter is not one of the kinds that choice offers, so a user who limited it could
    never get the letter back. Whether he gets it is the club option
    ``summary.recipients``, as for the notices of ``storage_monitor`` and of change
    requests."""
    if "notifications" not in registry or not ModuleAccess(session, club_id).is_enabled(
        "notifications"
    ):
        return []
    from app.modules.notifications import delivery as nd
    from app.modules.notifications.models import Channel

    pref = nd.pref_of(session, user_id)
    return [addr for ch, addr in nd.user_channels(pref) if ch == Channel.TELEGRAM.value and addr]


def _queue_telegram(
    session: Session, club_id: str, letter: Letter, first: date, address: str, nonce: str
) -> bool:
    from app.modules.notifications import delivery as nd
    from app.modules.notifications.messages import Rendered

    r = letter.recipient
    recipient = nd.Recipient("telegram", address, user_id=r.user_id, role=r.role)
    key = nd.dedup_key(KIND, club_id, month_key(first), nonce, "telegram", address)
    queued = nd.queue(
        session,
        club_id=club_id,
        kind=KIND,
        recipient=recipient,
        rendered=Rendered(title=letter.subject, body=letter.text),
        key=key,
        path=page_path(first),
    )
    return queued is not None


def deliver(
    session: Session,
    settings: Settings,
    club_id: str,
    found: list[Letter],
    first: date,
    nonce: str,
) -> SendResult:
    """Mail the letters and queue their Telegram copies. Does not commit."""
    result = SendResult(letters=found)
    mailer = mailer_for(session, settings, club_id)
    for letter in found:
        if mailer is not None and letter.recipient.email:
            try:
                ok = mailer.send(
                    session, settings, club_id, letter.recipient.email, letter.subject, letter.text
                )
            except Exception as e:  # a mail problem must not stop the other letters
                log.warning("Monthly summary letter failed (%s)", type(e).__name__)
                ok = False
            result.emails += int(ok)
        for address in _telegram_targets(session, club_id, letter.recipient.user_id):
            result.telegrams += int(
                _queue_telegram(session, club_id, letter, first, address, nonce)
            )
    return result


def reachable(session: Session, settings: Settings, club_id: str, found: list[Letter]) -> bool:
    """Can any of the letters go anywhere: an address and a mailer, or a Telegram chat."""
    mailer = mailer_for(session, settings, club_id) is not None
    return any(
        (mailer and letter.recipient.email)
        or _telegram_targets(session, club_id, letter.recipient.user_id)
        for letter in found
    )


def send_now(session: Session, settings: Settings, ctx: ClubContext, first: date) -> SendResult:
    """«Надіслати зараз»: the month to the recipients, by an administrator; recorded in
    the change log. Commits."""
    PermissionService(session, ctx.actor).require_admin()
    found = letters(session, settings, ctx.club_id, first)
    result = deliver(session, settings, ctx.club_id, found, first, clock_nonce())
    record(
        session,
        MANUAL,
        ENTITY,
        month_key(first),
        summary=f"month={month_key(first)} emails={result.emails} telegram={result.telegrams}",
        club_id=ctx.club_id,
    )
    session.commit()
    return result


def clock_nonce() -> str:
    """Tells one press of «Надіслати зараз» from another in the dedup key of Telegram."""
    return utcnow().isoformat()


def _claims(session: Session, club_id: str, *months: ColumnElement[bool]) -> dict[str, int]:
    """By month: how many times it was claimed, less the claims taken back."""
    rows = session.execute(
        select(AuditLog.entity_id, AuditLog.action, func.count())
        .where(
            AuditLog.club_id == club_id,
            AuditLog.entity_type == ENTITY,
            AuditLog.action.in_((AUTO, TAKEN_BACK)),
            *months,
        )
        .group_by(AuditLog.entity_id, AuditLog.action)
    )
    found: dict[str, int] = {}
    for month, action, n in rows:
        found[str(month)] = found.get(str(month), 0) + (n if action == AUTO else -n)
    return found


def already_sent(session: Session, club_id: str, first: date) -> bool:
    """Did the job claim this month's letter?

    After the database is restored from a copy made in the first days of the month,
    before the letter went, the copy knows nothing of it and the letter goes once more.
    That is left so on purpose: the program cannot tell it from a letter that never went,
    and a second letter does less harm than none."""
    month = month_key(first)
    return _claims(session, club_id, AuditLog.entity_id == month).get(month, 0) > 0


def _take_back_early(session: Session, club_id: str, today: date) -> None:
    """A claim of a month that is not over was made by a clock that was ahead. The log is
    not rewritten: an entry takes the claim back, so that the month's own letter goes.
    Counted, not compared by time: the moments of that clock are later than any of ours.
    Commits when there is something to take back."""
    early = AuditLog.entity_id > month_key(default_month(today))
    if not any(n > 0 for n in _claims(session, club_id, early).values()):
        return
    begin_write(session)
    for month, n in _claims(session, club_id, early).items():
        for _ in range(n):
            record(session, TAKEN_BACK, ENTITY, month, summary=f"month={month}", club_id=club_id)
    session.commit()


def due_month(session: Session, club_id: str, now: datetime | None = None) -> date | None:
    """The month to send for this club now: the previous one, from 08:00 of the 1st (the
    club's time) to the end of the 7th (a machine that was off on the 1st catches up).
    None at any other time; the claim of ``already_sent`` keeps it to one letter."""
    local = now.astimezone(clock.club_timezone(session, club_id)) if now else None
    local = local or clock.club_local_now(session, club_id)
    if local.day > CATCH_UP_LAST_DAY or (local.day == 1 and local.hour < SEND_HOUR):
        return None
    return default_month(local.date())


def monthly_job(session: Session, settings: Settings, now: datetime | None = None) -> int:
    """Send the letter of the previous month to every club that asked for it, once.
    Runs every quarter of an hour; does something only from 08:00 of the 1st to the end
    of the 7th (each club by its own time). Returns the number of messages sent or
    queued; commits."""
    total = 0
    for club_id in list(session.scalars(select(Club.id).order_by(Club.id))):
        try:
            total += _send_due(session, settings, club_id, now)
        except Exception as e:  # one club's failure must not stop the letters of the others
            session.rollback()
            log.exception("Monthly summary failed for a club")
            partly_failed(e)
    return total


def _send_due(session: Session, settings: Settings, club_id: str, now: datetime | None) -> int:
    """The job's work for one club; the number of messages sent or queued. Commits."""
    if not ModuleAccess(session, club_id).is_enabled(MODULE):
        return 0
    options = ClubOptions(session, club_id)
    if not options.get(SEND):
        return 0
    zone = clock.club_timezone(session, club_id)
    local = now.astimezone(zone) if now else clock.club_local_now(session, club_id)
    _take_back_early(session, club_id, local.date())
    first = due_month(session, club_id, now)
    if first is None or already_sent(session, club_id, first):
        return 0
    found = letters(session, settings, club_id, first)
    if not found or not reachable(session, settings, club_id, found):
        return 0  # nobody to tell yet: a mailer set up later in the window still sends
    # Claimed before it goes: a restart in the middle never sends the month twice (at
    # most once: a letter the mail server refuses after the claim is not sent again).
    record(
        session,
        AUTO,
        ENTITY,
        month_key(first),
        summary=f"month={month_key(first)}",
        club_id=club_id,
    )
    session.commit()
    result = deliver(session, settings, club_id, found, first, "auto")
    session.commit()
    return result.sent
