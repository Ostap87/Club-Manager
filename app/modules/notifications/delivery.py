"""Building deliveries (scan, events) and sending them (dispatch), plus Telegram linking.

Nothing here runs inside a web request: the jobs in :mod:`.jobs` call these functions in
the background. A web request only *queues* (e.g. "send test message").
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, null, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.auth.account_lock import hold_account
from app.core.auth.sign_in_changes import link_made
from app.core.changes.handlers import handlers as change_handlers
from app.core.changes.service import deciders
from app.core.clock import club_local_now, club_timezone, local_now_in
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import savepoint, utcnow
from app.core.events.bus import bus
from app.core.i18n import get_translator
from app.core.jobs import partly_failed
from app.core.models import ChangeRequest, ChangeStatus, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import hidden_for
from app.modules.athletes.models import Athlete, member_club_coach
from app.modules.athletes.queries import live_clubs
from app.modules.notifications import cabinet, clubs
from app.modules.notifications.channels import (
    EmailChannel,
    InAppChannel,
    LogChannel,
    NotificationChannel,
    OutgoingMessage,
    TelegramChannel,
)
from app.modules.notifications.codes import read_code, tries
from app.modules.notifications.events import NotificationSent
from app.modules.notifications.guard import INTERRUPTED, guards
from app.modules.notifications.messages import Rendered, render
from app.modules.notifications.models import (
    Channel,
    Delivery,
    DeliveryStatus,
    DestinationKind,
    NotificationDestination,
    NotificationPref,
    NotificationState,
    ReminderRule,
    RuleKind,
)
from app.modules.notifications.outgoing import config_for
from app.modules.notifications.rules import (
    ADMIN_KINDS,
    KIND_RESOURCES,
    KIND_UI,
    PROGRAM_TROUBLE,
    Item,
    Memo,
    debt_due,
    due_items,
    items_now,
    result_item,
)
from app.modules.notifications.settings import NotifySettings, get_notify_settings
from app.modules.notifications.telegram import TelegramUpdate, UpdateHandler

log = logging.getLogger("scm.notifications")

MODULE = "notifications"
RESOURCE = "notification"  # same as service.NOTIFICATION (service imports this module)
BACKOFF_MINUTES = (1, 5, 30, 120, 720)
STUCK_AFTER = timedelta(minutes=15)
# No wait is longer: neither the last pause above nor the quiet hours of a cabinet. A next
# attempt further away was planned by a clock that was ahead, so it is due now.
LONGEST_WAIT = timedelta(days=1)
# The last scan of a club day (``jobs.JOBS``: every 15 minutes). A later send time
# (23:46-23:59) would never come before midnight, so it counts as come at that scan.
LAST_SCAN = "23:45"
# How long before yesterday's send moment the rule's last scan may be for a missing
# yesterday to count as a jump of the club's calendar or a short outage around it, not
# as a pause of a day (``_days_to_scan``).
CATCH_UP_WINDOW = timedelta(hours=6)
# The scan runs every 15 minutes (``jobs.JOBS``): a scan that finds nothing due and no
# day to give up leaves a fresher moment as it is.
SCAN_INTERVAL = timedelta(minutes=15)
TELEGRAM_OFFSET_KEY = "telegram_offset"


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def dedup_key(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


# ---- recipients and visibility -----------------------------------------------------------


@dataclass(frozen=True)
class Recipient:
    channel: str
    address: str
    user_id: str | None = None
    destination_id: str | None = None
    # Visibility of athlete data: None = a broadcast destination chosen for the rule
    # (sees what the rule selects); otherwise the user's role and member clubs.
    role: Role | None = None
    clubs: frozenset[str] = frozenset()
    broadcast: bool = False

    def can_see(self, item: Item) -> bool:
        if self.broadcast:
            return True
        if item.admins_only:
            return self.role == Role.ADMIN
        if item.athlete_id is None and item.member_club_id is None:
            return True
        if self.role == Role.ADMIN:
            return True
        if self.role == Role.COACH:
            return item.member_club_id is not None and item.member_club_id in self.clubs
        return False  # athletes (Phase 2) and unknown roles: no athlete data


def coach_clubs(session: Session, user_id: str) -> frozenset[str]:
    return frozenset(
        session.scalars(
            select(member_club_coach.c.member_club_id).where(
                member_club_coach.c.user_id == user_id,
                member_club_coach.c.member_club_id.in_(live_clubs()),
            )
        )
    )


def member_role(session: Session, club_id: str, user_id: str) -> Role | None:
    row = session.scalar(
        select(UserClub)
        .join(User, User.id == UserClub.user_id)
        .where(
            UserClub.club_id == club_id,
            UserClub.user_id == user_id,
            User.deleted_at.is_(None),
            User.is_active.is_(True),
        )
    )
    return row.tier if row is not None else None


def pref_of(session: Session, user_id: str) -> NotificationPref | None:
    return session.scalar(select(NotificationPref).where(NotificationPref.user_id == user_id))


def wants(pref: NotificationPref | None, kind: str) -> bool:
    return pref is None or not pref.kinds or kind in pref.kinds


def user_channels(pref: NotificationPref | None) -> list[tuple[str, str]]:
    """(channel, address) pairs a user receives on, from their preferences."""
    chosen = (pref.channels if pref and pref.channels else None) or [Channel.IN_APP.value]
    out: list[tuple[str, str]] = []
    for ch in chosen:
        if ch == Channel.TELEGRAM and pref and pref.telegram_chat_id:
            out.append((ch, pref.telegram_chat_id))
        elif ch == Channel.EMAIL and pref and pref.email:
            out.append((ch, pref.email))
        elif ch == Channel.IN_APP:
            out.append((ch, ""))
    return out


def kind_readable(session: Session, club_id: str, user_id: str, role: Role, kind: str) -> bool:
    """Whether the user's permission matrix lets them see what a ``kind`` reminder says, and
    the page that shows the same is not hidden from this coach."""
    if (
        role == Role.COACH
        and kind in KIND_UI
        and KIND_UI[kind] in hidden_for(session, club_id, user_id)
    ):
        return False
    perms = PermissionService(session, Actor(user_id, None, club_id, role))
    return all(perms.can_read(r) for r in KIND_RESOURCES.get(kind, ()))


def user_recipients(session: Session, club_id: str, user_id: str, kind: str) -> list[Recipient]:
    role = member_role(session, club_id, user_id)
    if role is None or role == Role.ATHLETE:  # an account of a cabinet hears by its cabinet
        return []
    pref = pref_of(session, user_id)
    if not wants(pref, kind):
        return []
    clubs: frozenset[str] = frozenset()
    if role == Role.COACH:
        if not kind_readable(session, club_id, user_id, role, kind):
            return []
        clubs = coach_clubs(session, user_id)
    return [
        Recipient(ch, addr or user_id, user_id=user_id, role=role, clubs=clubs)
        for ch, addr in user_channels(pref)
    ]


def rule_owner_ok(session: Session, rule: ReminderRule) -> bool:
    """Whether the user who last saved the rule may still send what it sends.

    The rule form validates kind, member club and destinations against its author only
    when it is saved, so this repeats those checks for a coach-authored rule every time it
    fires: a coach who lost a club, the permission or the account stops broadcasting.
    """
    owner = rule.updated_by or rule.created_by
    if owner is None:
        return True  # created by the system (CLI, seed)
    role = member_role(session, rule.club_id, owner)
    if role == Role.ADMIN:
        return True
    if role != Role.COACH:
        return False
    perms = PermissionService(session, Actor(owner, None, rule.club_id, role))
    if not perms.can_read(RESOURCE):
        return False
    if not kind_readable(session, rule.club_id, owner, role, rule.kind):
        return False
    clubs = coach_clubs(session, owner)
    if rule.member_club_id is None or rule.member_club_id not in clubs:
        return False
    if rule.destination_ids:
        allowed = set(
            session.scalars(
                select(NotificationDestination.id).where(
                    NotificationDestination.id.in_(rule.destination_ids),
                    NotificationDestination.member_club_id.in_(clubs),
                )
            )
        )
        if not set(rule.destination_ids) <= allowed:
            return False
    return True


def recipients_for(session: Session, rule: ReminderRule) -> list[Recipient]:
    out: list[Recipient] = []
    if not rule_owner_ok(session, rule):
        log.warning("Reminder rule %s skipped: its author lost the required access", rule.id)
        return out
    if rule.destination_ids:
        for d in session.scalars(
            select(NotificationDestination).where(
                NotificationDestination.club_id == rule.club_id,
                NotificationDestination.deleted_at.is_(None),
                NotificationDestination.is_active.is_(True),
                NotificationDestination.id.in_(rule.destination_ids),
                # The group or address of a deleted or switched-off member club is silent.
                clubs.alive(NotificationDestination.member_club_id),
            )
        ):
            channel = Channel.TELEGRAM if d.kind == DestinationKind.TELEGRAM else Channel.EMAIL
            out.append(Recipient(channel, d.address, destination_id=d.id, broadcast=True))
    for email in rule.emails or []:
        out.append(Recipient(Channel.EMAIL, email, broadcast=True))
    for uid in rule.user_ids or []:
        out += user_recipients(session, rule.club_id, uid, rule.kind)
    return out


# ---- queueing -----------------------------------------------------------------------------


def told_since(
    session: Session, club_id: str, kind: str, path: str, recipient: Recipient, since: datetime
) -> bool:
    """Whether this person was told about this page after ``since``. For notices that
    gather several messages in a row: the window of their dedup key begins at fixed
    moments, so on its own it would let two messages written a minute apart, one on each
    side of such a moment, make two notices. A notice that will never arrive told nobody."""
    stmt = select(Delivery.id).where(
        Delivery.club_id == club_id,
        Delivery.kind == kind,
        Delivery.link == path,
        Delivery.channel == recipient.channel,
        Delivery.recipient == recipient.address,
        Delivery.created_at > since,
        # ``since`` is some minutes ago. A notice much later than that was written by a clock
        # that was ahead: it would keep the program silent until its day comes.
        Delivery.created_at < since + timedelta(hours=1),
        Delivery.status != DeliveryStatus.CANCELLED.value,
        or_(
            Delivery.status != DeliveryStatus.FAILED.value,
            Delivery.next_attempt_at.is_not(None),
        ),
    )
    return session.scalar(stmt.limit(1)) is not None


def queue(
    session: Session,
    *,
    club_id: str,
    kind: str,
    recipient: Recipient,
    rendered: Rendered,
    key: str,
    rule_id: str | None = None,
    path: str | None = None,
    athlete_id: str | None = None,
    last_day: date | None = None,
    same: Iterable[str] = (),
) -> Delivery | None:
    """Add a queued delivery unless one with the same dedup key exists. ``athlete_id``
    marks a personal cabinet's notice: the athlete it is about. ``last_day``: after this
    day of the club it is not sent any more (``Delivery.last_day``). ``same``: other keys
    under which it was told already."""
    if session.scalar(select(Delivery.id).where(Delivery.dedup_key == key)) is not None:
        return None
    others = list(same)  # made only now: mostly the key itself settles it
    if others and _told(session, others):
        return None
    d = Delivery(
        club_id=club_id,
        rule_id=rule_id,
        destination_id=recipient.destination_id,
        kind=kind,
        channel=recipient.channel,
        recipient=recipient.address,
        recipient_user_id=recipient.user_id,
        athlete_id=athlete_id,
        title=rendered.title,
        body=rendered.body,
        link=path,
        dedup_key=key,
        last_day=last_day,
        status=DeliveryStatus.QUEUED.value,
        attempts=0,
    )
    try:
        with savepoint(session):
            session.add(d)
    except IntegrityError:  # another worker queued it at the same moment
        return None
    return d


def last_day(item: Item, not_before: date | None) -> date | None:
    """The last day the reminder still says something. A reminder the scan sends a day late
    on purpose (``not_before``: the club's today) goes out today whatever it is about."""
    if item.last_day is None or not_before is None:
        return item.last_day
    return max(item.last_day, not_before)


def queue_items(
    session: Session,
    rule: ReminderRule,
    items: Iterable[Item],
    recipients: list[Recipient],
    not_before: date | None = None,
) -> int:
    n = 0
    for item in items:
        rendered = render(rule.kind, **item.context)
        for r in recipients:
            if not r.can_see(item):
                continue
            key = dedup_key(*item.key_parts(rule), r.channel, r.address)
            if queue(
                session,
                club_id=rule.club_id,
                kind=rule.kind,
                recipient=r,
                rendered=rendered,
                key=key,
                rule_id=rule.id,
                path=item.path,
                last_day=last_day(item, not_before),
                same=(dedup_key(*parts, r.channel, r.address) for parts in item.same_told(rule)),
            ):
                n += 1
    return n


def missed_debts(
    session: Session, rule: ReminderRule, today: date, unseen: Iterable[str] = ()
) -> tuple[int, int]:
    """How many people would hear of the debts whose reminder day is over, and how many
    reminders that makes (a person and a debt; two channels are one). By the queries the
    scan itself uses, without what was told already; nothing is queued. ``rule`` may be one
    that is not stored yet. ``unseen``: accounts the person who asks may not know of; they
    are not counted, so the page says "at least"."""
    items = [i for i in due_items(session, rule, today) if i.occasion < today]
    if not items:
        return 0, 0
    told = set(session.scalars(select(Delivery.dedup_key).where(Delivery.rule_id == rule.id)))
    hidden = set(unseen)
    parts = {i.entity_id: [i.key_parts(rule), *i.same_told(rule)] for i in items} if told else {}
    found = {
        (r.user_id or f"{r.channel}:{r.address}", "", i.entity_id)
        for r in recipients_for(session, rule)
        for i in items
        if r.user_id not in hidden
        and r.can_see(i)
        and told.isdisjoint(dedup_key(*p, r.channel, r.address) for p in parts.get(i.entity_id, ()))
    }
    found |= {
        (user_id, "cabinet", i.entity_id)
        for user_id, i, keys in cabinet.would_hear(session, rule, items, today)
        if told.isdisjoint(keys)
    }
    return len({who for who, *_ in found}), len(found)


def enabled_for(session: Session, club_id: str, cache: dict[str, bool]) -> bool:
    if club_id not in cache:
        cache[club_id] = ModuleAccess(session, club_id).is_enabled(MODULE)
    return cache[club_id]


def daily_scan(
    session: Session,
    timezone: str | None = None,
    now: datetime | None = None,
    settings: NotifySettings | None = None,
) -> int:
    """Queue today's due reminders of every enabled rule whose send time has come.

    "Today" and the send time are the club's own: each club is asked by its time zone
    (the club option ``core.timezone``). ``timezone`` names one zone for every club
    instead and ``now`` the moment (tests); without it the clock is ``app.core.clock``.

    Runs every few minutes; the dedup key makes it idempotent, so a rule fires once per
    occasion even when the scan runs many times a day. A rule limited to a member club
    that is deleted or switched off is skipped (:mod:`.clubs`); once the club is back,
    the next scan queues what is due that day. Every rule it looks at gets the moment in
    ``scanned_at``, whether anything is due or not, and is done with every day before
    today (``scanned_on`` is at least yesterday): a missing yesterday is caught up only
    by the first scan of the new day after a scan not long before yesterday's send time,
    which is how a jump of the club's calendar or a short outage looks
    (``_days_to_scan``). The marks are written past the ORM, keeping ``updated_at`` (the
    rule's last change, not its last scan); a scan with nothing to do and a mark younger
    than one scan interval writes nothing. Commits; returns the count.
    """
    rules = session.scalars(
        select(ReminderRule).where(
            ReminderRule.deleted_at.is_(None),
            ReminderRule.enabled.is_(True),
            ReminderRule.kind != RuleKind.RESULT_ADDED.value,
        )
    ).all()
    cache: dict[str, bool] = {}
    zones: dict[str, str] = {}
    memo: Memo = {}  # what the rules of this scan share (rules.due_items)
    cap = (settings or get_notify_settings()).cabinet_daily_cap
    # Member clubs that are deleted or switched off: asked once for the whole scan.
    silent = clubs.problems(session, (r.member_club_id for r in rules))
    n = 0
    for rule in rules:
        if not enabled_for(session, rule.club_id, cache):
            continue
        if rule.club_id not in zones:
            zones[rule.club_id] = timezone or _timezone(session, rule.club_id)
        zone = ZoneInfo(zones[rule.club_id])
        local = now.astimezone(zone) if now is not None else local_now_in(zone)
        today = local.date()
        send_time = min(rule.send_time, LAST_SCAN)
        came = send_time <= local.strftime("%H:%M")
        moment = local.astimezone(UTC)
        looked_at = _aware(rule.scanned_at)
        scanned_on = rule.scanned_on
        # Tomorrow may be done already (the time zone was moved west); a later day was
        # written by a clock that was ahead.
        if scanned_on is not None and scanned_on > today + timedelta(days=1):
            scanned_on = None
        days = _days_to_scan(scanned_on, looked_at, zone, send_time, today, came)
        try:
            if rule.member_club_id in silent:
                continue  # its member club is deleted or switched off: silent until it is back
            # Done with every day before today: queued now, or given up (old news).
            done = max(d for d in (scanned_on, today - timedelta(days=1), *days) if d)
            fresh = looked_at is not None and timedelta(0) <= moment - looked_at < SCAN_INTERVAL
            if days or done != rule.scanned_on or not fresh:
                # Looked at now, due or not: what tells a jump of the calendar from a pause.
                _mark_scanned(session, rule, moment, done)
            if not days:
                session.commit()
                continue
            queued = 0
            for day in days:
                # Worked out once: the staff and the cabinets are told about the same items.
                due = due_items(session, rule, day, memo)
                queued += queue_items(session, rule, due, recipients_for(session, rule), today)
                if rule.to_cabinets and rule_owner_ok(session, rule):
                    queued += cabinet.queue_rule(
                        session,
                        rule,
                        day,
                        cap=cap,
                        timezone=zone.key,
                        due=due,
                        not_before=today,
                    )
            session.commit()
            n += queued  # counted once it is stored: a rule that breaks queued nothing
        except Exception as e:  # one broken rule must not stop the others
            session.rollback()
            log.error("Reminder rule %s failed: %s", rule.id, type(e).__name__)
            partly_failed(e)
    return n


def _mark_scanned(session: Session, rule: ReminderRule, moment: datetime, done: date) -> None:
    """Write the scan marks with a Core update that keeps ``updated_at``, and tell the
    loaded rule the same values as committed state, so no flush writes old ones."""
    session.execute(
        update(ReminderRule)
        .where(ReminderRule.id == rule.id)
        .values(scanned_at=moment, scanned_on=done, updated_at=ReminderRule.updated_at)
        .execution_options(synchronize_session=False)
    )
    set_committed_value(rule, "scanned_at", moment)
    set_committed_value(rule, "scanned_on", done)


def _days_to_scan(
    done: date | None,
    looked_at: datetime | None,
    zone: ZoneInfo,
    send_time: str,
    today: date,
    send_time_came: bool,
) -> list[date]:
    """The club days a rule is looked at for now: today once its (effective) send time
    has come and, before it, yesterday when the scan never did it although it did the
    day before and the rule was looked at not long before yesterday's send moment
    (``looked_at``, a real UTC instant, at most ``CATCH_UP_WINDOW`` before
    ``send_time`` of yesterday in ``zone``).

    That is the day the club's calendar jumped over: the time zone was moved east across
    midnight while the send time of the old day had not come; or a short outage of the
    server around midnight took the send time with it. It is done at once, as it would
    have been on its own day ("today" in its text is that day, the date is written next
    to it), and nothing is sent twice: the key of a reminder is its occasion, not the
    day it was sent on. Only this one day: a rule that was not looked at for a while
    (switched off, the module or its member club off, the server down, even for exactly
    one day) does not send old news when it is back: the first scan after the pause
    gives that day up (``daily_scan`` moves ``scanned_on`` to it), so the scans after it
    do not take the pause for a jump. A rule never looked at since ``scanned_at`` exists
    gets no catch-up."""
    days = []
    yesterday = today - timedelta(days=1)
    if done is not None and done == yesterday - timedelta(days=1) and looked_at is not None:
        hour, minute = (int(p) for p in send_time.split(":"))
        sent = datetime.combine(yesterday, time(hour, minute), zone).astimezone(UTC)
        if looked_at >= sent - CATCH_UP_WINDOW:
            days.append(yesterday)
    if send_time_came:
        days.append(today)
    return days


# ---- dispatch -----------------------------------------------------------------------------


def channels_for(
    session: Session,
    settings: NotifySettings,
    env: str,
    telegram: TelegramChannel | None = None,
    email: EmailChannel | None = None,
    app_settings: Settings | None = None,
) -> dict[str, NotificationChannel]:
    if settings.is_dry_run(env):
        return {
            Channel.IN_APP.value: InAppChannel(session),
            Channel.TELEGRAM.value: LogChannel("telegram"),
            Channel.EMAIL.value: LogChannel("email"),
        }
    return {
        Channel.IN_APP.value: InAppChannel(session),
        Channel.TELEGRAM.value: telegram or TelegramChannel.from_settings(settings),
        Channel.EMAIL.value: email
        or EmailChannel(
            settings,
            configs=lambda club_id: config_for(session, club_id, settings, app_settings),
        ),
    }


def backoff(attempts: int) -> timedelta:
    return timedelta(minutes=BACKOFF_MINUTES[min(attempts, len(BACKOFF_MINUTES)) - 1])


def _message(
    d: Delivery, settings: NotifySettings, label: str, footer: str = "", late: str = ""
) -> OutgoingMessage:
    """``late``: the sentence that says of which day the message is."""
    link = d.link
    if link and d.channel != Channel.IN_APP:
        link = f"{settings.public_url}{link}" if settings.public_url else None
    body = d.body
    if late:  # "in 3 days" was counted from that day
        body = f"{body}\n\n{late}" if body else late
    if footer and d.channel == Channel.EMAIL and d.kind.startswith(cabinet.PREFIX):
        body = f"{body}\n\n{footer}" if body else footer  # how to switch it off
    return OutgoingMessage(
        delivery_id=d.id,
        club_id=d.club_id,
        kind=d.kind,
        to=d.recipient,
        title=d.title,
        body=body,
        link=link,
        link_label=label,
    )


ACCESS_REVOKED = "Access revoked"
OUT_OF_DATE = "No longer relevant"
DEBT_GONE = "Nothing is owed any more"
DEBT_APART = "The debt has a reminder of its own"
NOT_ASKED = "Not a recipient of this reminder any more"
MOVED = "It has another day now and a reminder of its own"
# Nothing is left of what the reminder of the kind was about.
GONE: dict[str, str] = {
    RuleKind.MEMBERSHIP_DEBT: DEBT_GONE,
    RuleKind.MEMBERSHIP_EXPIRING: "The membership is renewed or changed",
    RuleKind.MEDICAL_EXPIRING: "The certificate is replaced or deleted",
    RuleKind.INSURANCE_EXPIRING: "The policy is replaced or deleted",
    RuleKind.EQUIPMENT_RETURN: "The thing is returned",
    RuleKind.TOURNAMENT_UPCOMING: "The tournament is cancelled or the entry withdrawn",
    RuleKind.TEAM_DEPARTURE: "The departure is cancelled or over",
    RuleKind.RESULT_ADDED: "The result is changed or deleted",
}
# Kinds where an athlete has one valid paper: a new one takes the place of the old.
ONE_AT_A_TIME = frozenset(
    {RuleKind.MEMBERSHIP_EXPIRING, RuleKind.MEDICAL_EXPIRING, RuleKind.INSURANCE_EXPIRING}
)
# A message that waited this long (the server was off) says of which day it is.
LATE = timedelta(days=1)


def club_block(session: Session, d: Delivery, cache: dict[str, str | None]) -> str | None:
    """Re-check right before sending: the member club may have been deleted or switched
    off after the reminder was queued. Returns the reason for the delivery log, or None.

    Only what a rule queued is a scheduled reminder: the rule's own member club, the
    member club of the destination it goes to and, for a cabinet's notice, the member
    club of the athlete it is about (see :mod:`.clubs`). A cabinet hears nothing on
    behalf of a club that is deleted or switched off, though the staff still hears of
    the athletes of a deleted club as athletes without a club. Without a rule only the
    notice of an announcement addressed to such a club is stopped here; a test message
    and the other notices of an event (the club's answer, a decision on a change
    request) are not."""
    if d.rule_id is None:
        gone = cabinet.announcement_club(session, d)
        return clubs.CANCEL_REASON[gone] if gone is not None else None

    def problem(member_club_id: str | None) -> str | None:
        if member_club_id is None:
            return None
        if member_club_id not in cache:
            cache[member_club_id] = clubs.club_problem(session, member_club_id)
        return cache[member_club_id]

    rule = session.get(ReminderRule, d.rule_id)
    found = problem(rule.member_club_id) if rule is not None else None
    if found is None and d.destination_id is not None:
        destination = session.get(NotificationDestination, d.destination_id)
        found = problem(destination.member_club_id) if destination is not None else None
    if found is None and d.athlete_id is not None:
        athlete = session.get(Athlete, d.athlete_id)
        found = problem(athlete.member_club_id) if athlete is not None else None
    return clubs.CANCEL_REASON[found] if found is not None else None


def still_allowed(
    session: Session, d: Delivery, rules: dict[str, bool], now: datetime | None = None
) -> bool:
    """Re-check right before sending, on every channel (Telegram, e-mail, in-app): access
    may have been revoked after queueing. The rule and its author, the recipient's
    membership and role, the resources of the kind (``KIND_RESOURCES``, also for the
    notices of other modules such as ``summary_monthly``), an administrators' kind
    (``ADMIN_KINDS``) and, for a notice of an event, the right it was queued by
    (``_event_allowed``)."""
    if d.rule_id is not None:
        if d.rule_id not in rules:
            rule = session.get(ReminderRule, d.rule_id)
            rules[d.rule_id] = (
                rule is not None
                and rule.deleted_at is None
                and rule.enabled
                and rule_owner_ok(session, rule)
            )
        if not rules[d.rule_id]:
            return False
    if d.recipient_user_id is not None:
        role = member_role(session, d.club_id, d.recipient_user_id)
        if role is None:
            return False
        if d.kind in ADMIN_KINDS and role != Role.ADMIN:
            return False
        if role == Role.COACH and not kind_readable(
            session, d.club_id, d.recipient_user_id, role, d.kind
        ):
            return False
        if role == Role.ATHLETE and d.athlete_id is None:
            return False  # a cabinet account hears only about its own athletes
        if role != Role.ATHLETE and not _event_allowed(session, d, d.recipient_user_id):
            return False
    # A personal cabinet's notice: the ownership, the kind and the channel, again.
    return d.athlete_id is None or cabinet.still_allowed(session, d, now=now)


@dataclass(frozen=True)
class Again:
    """A reminder made again right before sending: what it says and is about now."""

    text: Rendered
    key: str
    last_day: date | None


def reminder_now(
    session: Session, d: Delivery, today: date, listed: dict[str, list[Recipient]]
) -> Again | str:
    """A reminder of a rule waited (a retry, the quiet hours, the queue, the program was
    off): its words from what is true at this moment, or the reason not to send it.

    ``items_now`` says what there is about the athlete, the tournament or the departure
    now, by the same queries as the scan. Which of it the reminder is about is told by its
    dedup key (``_same_occasion``; for a debt ``_debt_to_tell``).

    ``listed``: the present recipients of the rules, read once for a run of the queue, like
    the rules. Whoever the scan would not tell now (the same channel and address) is not sent
    what waited. A cabinet was asked for its own settings already (``still_allowed``)."""
    rule = session.get(ReminderRule, d.rule_id) if d.rule_id is not None else None
    if rule is None or rule.kind != d.kind.removeprefix(cabinet.PREFIX):
        return OUT_OF_DATE
    asked: list[Recipient] = []
    if d.athlete_id is not None:
        items = cabinet.items_now(session, rule, today, d.athlete_id)
    else:
        if rule.id not in listed:
            listed[rule.id] = recipients_for(session, rule)
        asked = [r for r in listed[rule.id] if (r.channel, r.address) == (d.channel, d.recipient)]
        if not asked:
            return NOT_ASKED
        about = (d.link or "").split("?", 1)[0].rsplit("/", 1)[-1] or None
        if about is None and rule.kind != RuleKind.CUSTOM:
            return OUT_OF_DATE
        items = items_now(session, rule, today, about)
    if items is None:
        return OUT_OF_DATE
    if not items:
        over = d.last_day is not None and d.last_day < today
        return OUT_OF_DATE if over else GONE.get(rule.kind, OUT_OF_DATE)

    def key_of(parts: tuple[object, ...]) -> str:
        if d.athlete_id is not None:
            return cabinet.notice_key(parts, d.athlete_id, d.channel, str(d.recipient_user_id))
        return dedup_key(*parts, d.channel, d.recipient)

    choose = _debt_to_tell if rule.kind == RuleKind.MEMBERSHIP_DEBT else _same_occasion
    found = choose(session, d, rule, items, today, key_of)
    if isinstance(found, str):
        return found
    item, key = found
    last = d.last_day if key == d.dedup_key else item.last_day
    if d.athlete_id is not None:
        text = cabinet.text_again(session, d, item)
        return Again(text, key, last) if text is not None else ACCESS_REVOKED
    if not any(r.can_see(item) for r in asked):
        return ACCESS_REVOKED
    if d.recipient_user_id is not None:  # the role and the clubs of this moment
        role = member_role(session, d.club_id, d.recipient_user_id)
        coached = coach_clubs(session, d.recipient_user_id) if role == Role.COACH else frozenset()
        reader = Recipient(d.channel, d.recipient, d.recipient_user_id, role=role, clubs=coached)
        if not reader.can_see(item):
            return ACCESS_REVOKED
    return Again(render(d.kind, **item.context), key, last)


KeyOf = Callable[[tuple[object, ...]], str]


def _same_occasion(
    session: Session,
    d: Delivery,
    rule: ReminderRule,
    items: list[Item],
    today: date,
    key_of: KeyOf,
) -> tuple[Item, str] | str:
    """The occasion the reminder was queued for, or what became of it: the same thing on
    another day, or (``ONE_AT_A_TIME``) the certificate, policy or membership that took its
    place. When the day of that is still ahead, the scan tells it then. When it has come
    already the scan may never tell it, so this reminder does, with the key of the new
    occasion: whoever comes second is dropped."""

    def mine(parts: tuple[object, ...]) -> bool:
        key = key_of(parts)
        return d.dedup_key in (key, _freed(d, key))

    over = d.last_day is not None and d.last_day < today
    item = next((i for i in items if mine(i.key_parts(rule))), None)
    if item is not None:
        if over:
            return OUT_OF_DATE
    else:
        gone = OUT_OF_DATE if over else GONE.get(rule.kind, OUT_OF_DATE)
        item = next((i for i in items if any(map(mine, i.other_days(rule, today)))), None)
        moved = OUT_OF_DATE if over else MOVED if item is not None else gone
        if item is None and rule.kind in ONE_AT_A_TIME:
            coming = [i for i in items if i.any_rule or i.occasion >= today]
            item = next((i for i in coming if _day_came(rule, i, today)), None) or next(
                iter(coming), None
            )
        if item is None or (item.last_day is not None and item.last_day < today):
            return gone
        if not _day_came(rule, item, today):
            return moved
    key = key_of(item.key_parts(rule))
    if key != d.dedup_key and _told(session, [key]):
        return MOVED
    return item, key


def _day_came(rule: ReminderRule, item: Item, today: date) -> bool:
    """Whether the rule's day to tell it is today or was before."""
    return item.any_rule or item.occasion - timedelta(days=rule.days_before) <= today


def _debt_to_tell(
    session: Session,
    d: Delivery,
    rule: ReminderRule,
    items: list[Item],
    today: date,
    key_of: KeyOf,
) -> tuple[Item, str] | str:
    """Which unpaid membership a reminder of a debt is about now, and its key.

    The membership it is about is the one its key was made of. That one may be paid, deleted
    or have its day ahead by now, while something else is owed whose day has come. Then the
    reminder is dropped only if the scan surely tells that debt, or it was told, or a reminder
    of it waits; otherwise it becomes the reminder of the latest such membership, with the key
    of that one: nobody tells it twice, and the first one can be told again."""

    def same(item: Item) -> Iterator[str]:
        return (key_of(parts) for parts in item.same_told(rule))

    item = next((i for i in items if d.dedup_key == key_of(i.key_parts(rule))), None)
    if item is None:
        item = next((i for i in items if d.dedup_key in same(i)), None)
    key = d.dedup_key
    first = rule.effective_from
    ahead = [i for i in items if i.occasion > today and (first is None or i.occasion >= first)]
    if item is None or item in ahead:
        due = [i for i in items if i.occasion <= today]
        if ahead and not due:
            return DEBT_APART
        item = (due or items)[0]
        key = key_of(item.key_parts(rule))
        # Tomorrow's scan too: today's may be over.
        start = item.occasion - timedelta(days=rule.days_before)
        if debt_due(rule, start, today + timedelta(days=1)) or _told(session, [key, *same(item)]):
            return DEBT_APART
        for other in due[1:]:
            if _told(session, [key_of(other.key_parts(rule)), *same(other)], waiting=True):
                return DEBT_APART
    return item, key


def _told(session: Session, keys: list[str], *, waiting: bool = False) -> bool:
    """Whether a delivery has one of the ``keys``; ``waiting``: one still to be sent."""
    found = select(Delivery.id).where(Delivery.dedup_key.in_(keys))
    if waiting:
        found = found.where(
            Delivery.status.in_([DeliveryStatus.QUEUED.value, DeliveryStatus.SENDING.value])
            | Delivery.next_attempt_at.is_not(None)
        )
    return session.scalar(found.limit(1)) is not None


def _freed(d: Delivery, key: str | None = None) -> str:
    """The key of a cancelled reminder: its own (``key``) is free for the scan again. It
    still begins like the own one, so that trying it again by hand finds what it is about."""
    key = key or d.dedup_key
    mark = f"f{d.id}"  # the other keys are hexadecimal: no capital letters
    return key if key.startswith(mark) else f"{mark}{key}"[:64]


def _event_allowed(session: Session, d: Delivery, user_id: str) -> bool:
    """A notice of an event goes to those the event's own rule named when it was queued:
    the deciders of a change request, the staff who may read a cabinet's thread. Asked
    again here: a coach who lost the right since then hears nothing. The record is found
    by the link of the notice; a record that is gone tells nobody."""
    if d.kind == CHANGE_KIND:
        change_id = _link_id(d.link, "/changes/")
        cr = session.get(ChangeRequest, change_id) if change_id else None
        return cr is not None and cr.club_id == d.club_id and user_id in deciders(session, cr)
    if d.kind == MESSAGE_KIND:
        from app.modules.messages.service import MessageService

        athlete_id = _link_id(d.link, "/messages/")
        athlete = session.get(Athlete, athlete_id) if athlete_id else None
        if athlete is None or athlete.club_id != d.club_id or athlete.deleted_at is not None:
            return False
        whole_club = ClubContext(d.club_id, Actor(None, None, d.club_id, Role.ADMIN))
        return user_id in MessageService(session, whole_club).staff_readers(athlete)
    if d.kind in (ABSENCE_KIND, ABSENCE_BACK_KIND):
        # Taken back, or the training has begun, or the right to the group's sheet is gone:
        # nobody hears it.
        if "absence" not in registry:
            return False
        from app.modules.absence.models import Absence
        from app.modules.absence.service import readers, readers_back

        notice_id = _link_id(d.link, "/absences/")
        notice = session.get(Absence, notice_id) if notice_id else None
        if notice is None or notice.club_id != d.club_id:
            return False
        if d.kind == ABSENCE_BACK_KIND:
            return user_id in readers_back(session, notice, [user_id])
        return user_id in readers(session, notice)
    if d.kind == REQUEST_KIND:
        # Answered, taken back, the tournament hidden from this coach: nobody hears it.
        if "competitions" not in registry:
            return False
        from app.modules.competitions.models import TournamentRequest
        from app.modules.competitions.requests import deciders as answerers

        request_id = (d.link or "").partition("#request-")[2]
        row = session.get(TournamentRequest, request_id) if request_id else None
        return row is not None and row.club_id == d.club_id and user_id in answerers(session, row)
    if d.kind == PROGRAM_TROUBLE:
        user = session.get(User, user_id)  # the owner's alone, not every administrator's
        return user is not None and user.is_superadmin
    if d.kind == FAMILY_KIND:
        # Answered, taken back, the right to change athletes gone: nobody hears it.
        if "family" not in registry:
            return False
        from app.modules.family.models import FamilyRelation
        from app.modules.family.service import deciders as confirmers

        relation_id = (d.link or "").partition("#relation-")[2]
        relation = session.get(FamilyRelation, relation_id) if relation_id else None
        return (
            relation is not None
            and relation.club_id == d.club_id
            and user_id in confirmers(session, relation)
        )
    if d.kind == SUMMARY_KIND:
        # The summary module's own list of today: the club option ``summary.recipients``
        # (administrators only, or also coaches; the module on for coaches and not
        # hidden from this one, the ``summary`` read) and the right to every figure the
        # letter names. Without the module, nobody.
        if "summary" not in registry:
            return False
        from app.modules.summary.delivery import still_allowed as letter_allowed

        return letter_allowed(session, d.club_id, user_id, d.link or "", d.body)
    return True


def _link_id(link: str | None, prefix: str) -> str | None:
    if not link or not link.startswith(prefix):
        return None
    return link[len(prefix) :].split("?", 1)[0].strip("/") or None


def dispatch(
    session: Session,
    settings: NotifySettings,
    env: str,
    *,
    channels: dict[str, NotificationChannel] | None = None,
    now: datetime | None = None,
    lang: str = "uk",
    timezone: str | None = None,
) -> dict[str, int]:
    """Send due deliveries (queued, or failed with a retry due). Each delivery is claimed
    with a conditional UPDATE, so two workers never send the same one. A delivery another
    module answers for (:mod:`.guard`) is checked by that module and, once interrupted on
    its way out, is not sent again by itself. A reminder of a rule is made again from what is
    true now (:func:`reminder_now`), before the claim: nothing is locked while it is sent.

    The quiet hours of the cabinets are counted by each club's own time zone (the club
    option ``core.timezone``); ``timezone`` names one zone for every club instead (tests).
    """
    now = now or utcnow()
    channels = channels or channels_for(session, settings, env)
    t = get_translator(lang)
    label = t.gettext("notifications.msg.open")
    where = (
        f"{settings.public_url}/my/notifications"
        if settings.public_url
        else t.gettext("notifications.my.mail_footer_place")
    )
    footer = t.gettext("notifications.my.mail_footer", where=where)
    stats = {"sent": 0, "failed": 0, "cancelled": 0}
    quiet: dict[str, datetime | None] = {}
    guarded = guards()
    # Recover deliveries left "sending" by a crashed worker. A guarded one that was on its
    # way out of the application stays as it is: it may have arrived.
    stuck = (
        Delivery.status == DeliveryStatus.SENDING.value,
        Delivery.updated_at < now - STUCK_AFTER,
    )
    if guarded:
        session.execute(
            update(Delivery)
            .where(
                *stuck,
                Delivery.kind.in_(list(guarded)),
                Delivery.channel != Channel.IN_APP.value,
            )
            .values(
                status=DeliveryStatus.FAILED.value, last_error=INTERRUPTED, next_attempt_at=None
            )
        )
    session.execute(
        update(Delivery)
        .where(*stuck)
        .values(
            status=DeliveryStatus.FAILED.value,
            last_error=INTERRUPTED,
            # The last attempt is spent: failed for good.
            next_attempt_at=case((Delivery.attempts < settings.max_attempts, now), else_=null()),
        )
    )
    session.commit()
    due = session.scalars(
        select(Delivery.id)
        .where(
            Delivery.attempts < settings.max_attempts,
            # A failed one without a next attempt failed for good (a refused address).
            or_(
                and_(
                    Delivery.status == DeliveryStatus.QUEUED.value,
                    Delivery.next_attempt_at.is_(None),
                ),
                and_(
                    Delivery.status.in_([DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value]),
                    or_(
                        Delivery.next_attempt_at <= now,
                        Delivery.next_attempt_at > now + LONGEST_WAIT,
                    ),
                ),
            ),
        )
        # A broadcast to hundreds of people lets the reminders and notices go first.
        .order_by(*([Delivery.kind.in_(list(guarded))] if guarded else []), Delivery.created_at)
        .limit(settings.batch_size)
    ).all()
    enabled: dict[str, bool] = {}
    rules_ok: dict[str, bool] = {}
    listed: dict[str, list[Recipient]] = {}
    dead_clubs: dict[str, str | None] = {}
    for delivery_id in due:
        d = session.get(Delivery, delivery_id)
        if d is None or not enabled_for(session, d.club_id, enabled):
            continue
        # The member club first: its reason says more than "access revoked" (a coach's
        # rule for a deleted club fails both checks).
        guard = guarded.get(d.kind)
        made: Again | None = None  # a reminder of a rule: the facts may have changed
        if guard is not None:
            try:
                reason = guard.check(session, d)
            except Exception as e:  # another module's fault must not stop the queue
                session.rollback()
                log.error("Delivery %s: its guard failed: %s", delivery_id, type(e).__name__)
                session.execute(
                    update(Delivery)
                    .where(
                        Delivery.id == delivery_id,
                        Delivery.status.in_(
                            [DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value]
                        ),
                    )
                    .values(next_attempt_at=now + backoff(1))
                )
                session.commit()
                stats["deferred"] = stats.get("deferred", 0) + 1
                continue
        else:
            local = now.astimezone(club_timezone(session, d.club_id))
            if d.rule_id is None and d.last_day is not None and d.last_day < local.date():
                reason = OUT_OF_DATE
            else:
                reason = club_block(session, d, dead_clubs)
            try:
                if reason is None and not still_allowed(session, d, rules_ok, now):
                    reason = ACCESS_REVOKED
                if reason is None and d.rule_id is not None:
                    found = reminder_now(session, d, local.date(), listed)
                    if isinstance(found, str):
                        reason = found
                    else:
                        made = found
            except Exception as e:  # another module's bug must neither send nor stop the batch
                session.rollback()
                log.error(
                    "Delivery %s: the access check failed (%s)", delivery_id, type(e).__name__
                )
                tried = d.attempts + 1
                session.execute(
                    update(Delivery)
                    .where(
                        Delivery.id == delivery_id,  # unless another worker has it meanwhile
                        Delivery.status.in_(
                            [DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value]
                        ),
                    )
                    .values(
                        status=DeliveryStatus.FAILED.value,
                        attempts=tried,
                        last_error=f"Internal error ({type(e).__name__})",
                        next_attempt_at=now + backoff(tried)
                        if tried < settings.max_attempts
                        else None,
                    )
                    .execution_options(synchronize_session=False)
                )
                session.commit()
                stats["failed"] += 1
                continue
        if reason is not None:
            # What comes back (a payment taken back, a tournament moved back) or a rule that
            # is switched on again: the key is free, and the scan tells what it finds then. Not
            # after a dead member club: what was cancelled with it is not sent when it is back.
            told_later = d.rule_id is not None and reason not in clubs.CANCEL_REASON.values()
            free = {"dedup_key": _freed(d)} if told_later else {}
            # Conditional: another worker may have sent it since it was read.
            stopped = session.execute(
                update(Delivery)
                .where(
                    Delivery.id == delivery_id,
                    Delivery.status.in_([DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value]),
                )
                .values(
                    status=DeliveryStatus.CANCELLED.value,
                    last_error=reason,
                    next_attempt_at=None,
                    **free,
                )
            )
            session.commit()
            stats["cancelled"] += stopped.rowcount  # type: ignore[attr-defined]
            continue
        if d.athlete_id is not None and d.channel != Channel.IN_APP:
            if d.club_id not in quiet:
                quiet[d.club_id] = cabinet.quiet_until(
                    now,
                    timezone or _timezone(session, d.club_id),
                    settings.quiet_from,
                    settings.quiet_until,
                )
            if quiet[d.club_id] is not None:
                # A cabinet's Telegram and e-mail wait for the end of the quiet hours.
                d.next_attempt_at = quiet[d.club_id]
                if d.last_day is not None and d.kind == f"{cabinet.PREFIX}{RuleKind.CUSTOM.value}":
                    # The words are the club's own: the morning after they are still read.
                    d.last_day = max(d.last_day, local.date() + timedelta(days=1))
                session.commit()
                stats["deferred"] = stats.get("deferred", 0) + 1
                continue
        again: dict[str, Any] = {}
        if made is not None:
            again = {
                "title": made.text.title,
                "body": made.text.body,
                "dedup_key": made.key,
                "last_day": made.last_day,
            }
        try:
            claimed = session.execute(
                update(Delivery)
                .where(
                    Delivery.id == delivery_id,
                    Delivery.status.in_([DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value]),
                )
                .values(
                    status=DeliveryStatus.SENDING.value,
                    attempts=Delivery.attempts + 1,
                    updated_at=now,
                    **again,
                )
                .execution_options(synchronize_session=False)
            )
            session.commit()
        except IntegrityError:
            # Another reminder of the same came first: the next run sees it and drops this.
            session.rollback()
            continue
        if claimed.rowcount != 1:  # type: ignore[attr-defined]
            continue
        session.refresh(d)
        channel = channels.get(d.channel)
        written = _aware(d.created_at)
        late = ""
        # A text made again a moment ago is of today.
        if guard is None and made is None and written is not None and now - written >= LATE:
            day = written.astimezone(club_timezone(session, d.club_id))
            late = t.gettext("notifications.msg.late", date=day.strftime("%d.%m.%Y"))
        try:
            result = (
                channel.send(_message(d, settings, label, footer, late))
                if channel is not None
                else None
            )
        except Exception as e:  # a channel bug must not stop the batch
            log.error("Delivery %s: channel error %s", d.id, type(e).__name__)
            result = None
            error = f"Internal error ({type(e).__name__})"
        else:
            error = "Unknown channel" if result is None else (result.error or "")
        if result is not None and result.ok:
            d.status = DeliveryStatus.SENT.value
            d.sent_at = now
            d.last_error = None
            d.next_attempt_at = None
            bus.publish(
                session,
                NotificationSent(
                    club_id=d.club_id,
                    delivery_id=d.id,
                    channel=d.channel,
                    kind=d.kind,
                    rule_id=d.rule_id,
                ),
            )
            stats["sent"] += 1
        else:
            retry = result.retry if result is not None else True
            d.status = DeliveryStatus.FAILED.value
            d.last_error = error[:200] or "Failed"
            d.next_attempt_at = (
                now + backoff(d.attempts) if retry and d.attempts < settings.max_attempts else None
            )
            if (
                guard is not None
                and d.channel != Channel.IN_APP
                and (result.unconfirmed if result is not None else channel is not None)
            ):
                # It may have arrived: its module decides, the queue does not repeat it.
                d.last_error, d.next_attempt_at = INTERRUPTED, None
            log.warning("Delivery %s via %s failed (attempt %d)", d.id, d.channel, d.attempts)
            stats["failed"] += 1
        session.commit()
    return stats


def retry_now(d: Delivery, now: datetime | None = None) -> None:
    """Admin action: try a failed delivery again at the next dispatch run."""
    d.status = DeliveryStatus.QUEUED.value
    d.attempts = 0
    d.next_attempt_at = now or utcnow()


# ---- Telegram linking (getUpdates polling, no webhook) -------------------------------------


def _state(session: Session, key: str) -> NotificationState | None:
    return session.get(NotificationState, key)


def telegram_poll(
    session: Session,
    settings: NotifySettings,
    telegram: TelegramChannel | None = None,
    now: datetime | None = None,
    lang: str = "uk",
) -> int:
    """The single ``getUpdates`` consumer of the bot. Every update goes to the handlers of
    the extension point ``telegram.update_handler`` (see :mod:`.telegram`); this module's
    own handler links a user's chat (``/start <code>``) and answers ``/chatid``. A
    ``/start <code>`` no handler took gets one answer, the same whatever the reason
    (unknown, used, expired, sent in a group). After several of them the chat's codes are
    not looked up for a while (:mod:`.codes`): it is told so once. Returns the number of
    user links made."""
    from app.modules.notifications.telegram import (
        LAST_POLL_KEY,
        TelegramUpdate,
        allowed_updates,
        dispatch,
        update_handlers,
    )

    telegram = telegram or TelegramChannel.from_settings(settings)
    if not telegram.configured:
        return 0
    now = now or utcnow()
    t = get_translator(lang)
    handlers = update_handlers()
    state = _state(session, TELEGRAM_OFFSET_KEY)
    offset = int(state.value) if state else None
    updates, error = telegram.get_updates(offset, allowed_updates(handlers))
    if error:
        log.warning("Telegram polling failed: %s", error)
        return 0
    linked = 0
    last = offset - 1 if offset is not None else None
    for raw in updates:
        upd = TelegramUpdate(session, raw, telegram, now, t)
        last = max(last or upd.update_id, upd.update_id)
        cmd = upd.command()
        has_code = cmd is not None and cmd[0] == "/start" and bool(cmd[1])
        if has_code and upd.chat_id is not None and tries.paused(upd.chat_id, now):
            continue
        dispatch(upd, handlers)
        linked += int(upd.notes.get("notifications_linked", 0))
        if has_code and not upd.handled and upd.chat_id is not None:
            if tries.wrong(upd.chat_id, now):
                answer = "notifications.telegram.many_codes"
            elif upd.chat.get("type") in ("group", "supergroup", "channel"):
                answer = "notifications.telegram.private_only"
            else:
                answer = "notifications.telegram.bad_code"
            telegram.send_plain(upd.chat_id, t.gettext(answer))
    if last is not None and updates:
        state = _state(session, TELEGRAM_OFFSET_KEY)
        if state is None:
            session.add(NotificationState(key=TELEGRAM_OFFSET_KEY, value=str(last + 1)))
        else:
            state.value = str(last + 1)
    # An empty response is a successful poll too; it does not advance the offset.
    session.merge(NotificationState(key=LAST_POLL_KEY, value=now.isoformat()))
    session.commit()
    return linked


def _handle_update(upd: TelegramUpdate) -> None:
    """Notifications' own handler: ``/chatid`` and ``/start <code>`` (user linking)."""
    cmd = upd.command()
    chat_id = upd.chat_id
    if cmd is None or chat_id is None:
        return
    command, arg = cmd
    t = upd.t
    if command == "/stop":
        _stop(upd, chat_id)
        return
    if command == "/chatid":
        upd.telegram.send_plain(chat_id, t.gettext("notifications.telegram.chat_id", id=chat_id))
        upd.handled = True
        return
    if command != "/start" or not arg:
        return
    session = upd.session
    code = read_code(arg)
    pref = session.scalar(select(NotificationPref).where(NotificationPref.link_code == code))
    if pref is None:
        return  # maybe another module's code; the poll loop answers if nobody took it
    if upd.chat.get("type") != "private":
        # A personal chat only: in a group everybody would get the person's messages
        # and password reset links. The code was seen by the group: it stops working.
        pref.link_code = None
        pref.link_code_expires_at = None
        session.commit()
        return  # not taken: the poll loop answers as to any other code in a group
    expires = _aware(pref.link_code_expires_at)
    if expires is None or expires < upd.now:
        return  # the poll loop answers as to an unknown code
    owner = session.get(User, pref.user_id)
    if owner is not None:
        hold_account(session, owner)
    session.refresh(pref)
    if pref.link_code != code:  # dropped a moment ago
        session.rollback()
        return
    upd.handled = True
    if pref.telegram_chat_id and pref.telegram_chat_id != str(chat_id):
        cancel_resets(session, pref.user_id)
    link_made(session, pref.user_id, Channel.TELEGRAM.value, pref.telegram_chat_id, str(chat_id))
    pref.telegram_chat_id = str(chat_id)
    pref.telegram_linked_at = upd.now
    pref.link_code = None
    pref.link_code_expires_at = None
    if Channel.TELEGRAM.value not in (pref.channels or []):
        pref.channels = [*(pref.channels or [Channel.IN_APP.value]), Channel.TELEGRAM.value]
    session.commit()
    upd.telegram.send_plain(chat_id, t.gettext("notifications.telegram.linked"))
    upd.notes["notifications_linked"] = 1
    _tell_linked(session, pref.user_id, t.gettext("notifications.reset.channel.telegram"))


def cancel_resets(session: Session, user_id: str) -> None:
    """Reset links already sent to a chat that is no longer the account's stop working."""
    from app.core.auth.service import AuthService
    from app.core.config import get_settings

    AuthService(session, get_settings()).cancel_resets(user_id)


def _tell_linked(session: Session, user_id: str, channel: str) -> None:
    """A letter to the account's address: a reset link now also goes to this chat, so a
    stolen session must not add the chat silently."""
    from app.core.auth.reset import channel_linked_letter, deliver
    from app.core.config import get_settings

    user = session.get(User, user_id)
    if user is None:
        return
    settings = get_settings()
    try:
        letter = channel_linked_letter(session, settings, user, channel)
        if letter is not None:
            deliver(session, settings, [letter])
    except Exception:  # the link is made; a mail problem must not stop the poll loop
        log.exception("Telegram link notice failed")


STOPPED_NOTE = "notifications_stopped"


def _stop(upd: TelegramUpdate, chat_id: int) -> None:
    """``/stop`` from the chat of a personal cabinet switches its Telegram channel off.

    One chat may be linked to several accounts (a coach who is also a parent has a staff
    account and a cabinet account): every cabinet account of the chat is switched off,
    and a staff account keeps its own settings. The person is always told, with the way
    to switch it on again (in the cabinet: a bare ``/start`` does not do it). The
    Telegram hub keeps its own meaning of ``/stop`` (no broadcasts) and, when it is on
    for the club, answers for itself as well."""
    session = upd.session
    prefs = session.scalars(
        select(NotificationPref)
        .where(NotificationPref.telegram_chat_id == str(chat_id))
        .order_by(NotificationPref.id)
    ).all()
    cabinets = [
        p
        for p in prefs
        if p.club_id is not None and member_role(session, p.club_id, p.user_id) == Role.ATHLETE
    ]
    if not cabinets:
        return
    for pref in cabinets:
        if Channel.TELEGRAM.value in (pref.channels or []):
            pref.channels = [c for c in pref.channels if c != Channel.TELEGRAM.value]
        cancel_resets(session, pref.user_id)  # links already in this chat stop working
    session.commit()
    upd.telegram.send_plain(chat_id, upd.t.gettext("notifications.telegram.stopped"))
    upd.notes[STOPPED_NOTE] = len(cabinets)


NOTIFICATIONS_HANDLER = UpdateHandler("notifications", _handle_update, order=10)


# ---- event-driven rules -------------------------------------------------------------------


def on_result_added(
    session: Session,
    club_id: str,
    athlete_id: str,
    result_id: str,
    place: int,
    event_date: date,
    event_name: str,
) -> int:
    """Queue congratulations for a medal (place 1-3) by the enabled ``result_added`` rules.

    It is a reminder rule that fires on an event, so the member club counts as in the
    scan: nothing for an athlete of a switched-off club, nothing by a rule limited to a
    deleted or switched-off club."""
    if place not in (1, 2, 3) or not enabled_for(session, club_id, {}):
        return 0
    athlete = session.get(Athlete, athlete_id)
    if athlete is None or athlete.deleted_at is not None:
        return 0
    if clubs.muted(session, athlete.member_club_id):
        return 0
    rules = session.scalars(
        select(ReminderRule).where(
            ReminderRule.club_id == club_id,
            ReminderRule.deleted_at.is_(None),
            ReminderRule.enabled.is_(True),
            ReminderRule.kind == RuleKind.RESULT_ADDED.value,
        )
    ).all()
    n = 0
    for rule in rules:
        if rule.member_club_id and athlete.member_club_id != rule.member_club_id:
            continue
        if clubs.club_problem(session, rule.member_club_id) is not None:
            continue
        if rule.discipline_id and rule.discipline_id not in {d.id for d in athlete.disciplines}:
            continue
        item = result_item(athlete, result_id, place, event_date, event_name)
        n += queue_items(session, rule, [item], recipients_for(session, rule))
    session.commit()
    return n


CHANGE_KIND = "change_request"


def on_change_proposed(session: Session, club_id: str, change_id: str) -> int:
    """A change request waits: tell everybody who may decide it (administrators, and the
    coaches the request lets decide), on the channels each of them chose. It is a call
    to act, not a reminder, so the choice of reminder kinds does not switch it off."""
    if not enabled_for(session, club_id, {}):
        return 0
    cr = session.get(ChangeRequest, change_id)
    if cr is None or cr.club_id != club_id or cr.status != ChangeStatus.PENDING.value:
        return 0
    handler = change_handlers.get(cr.entity_type)
    if handler is None:
        return 0
    # The name of the record, as an administrator would see it.
    whole_club = ClubContext(club_id, Actor(None, None, club_id, Role.ADMIN))
    t = get_translator("uk")
    rendered = render(
        CHANGE_KIND,
        title=handler.title(session, whole_club, cr),
        what=t.gettext(handler.label_key),
        fields=handler.caption(cr, t)
        or ", ".join(t.gettext(handler.field_label_key(f)) for f in cr.payload),
        name=cr.requested_by_name or "",
    )
    n = 0
    for user_id in deciders(session, cr):
        role = member_role(session, club_id, user_id)
        if role is None:
            continue
        for channel, address in user_channels(pref_of(session, user_id)):
            recipient = Recipient(channel, address or user_id, user_id=user_id, role=role)
            if queue(
                session,
                club_id=club_id,
                kind=CHANGE_KIND,
                recipient=recipient,
                rendered=rendered,
                key=dedup_key(CHANGE_KIND, cr.id, channel, recipient.address),
                path=f"/changes/{cr.id}",
            ):
                n += 1
    session.commit()
    return n


def on_club_reply(session: Session, club_id: str, message_id: str) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    s = get_notify_settings()
    return cabinet.on_club_reply(
        session, club_id, message_id, cap=s.cabinet_daily_cap, timezone=_timezone(session, club_id)
    )


def on_announcement(session: Session, club_id: str, announcement_id: str) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    s = get_notify_settings()
    return cabinet.on_announcement(
        session,
        club_id,
        announcement_id,
        cap=s.cabinet_daily_cap,
        timezone=_timezone(session, club_id),
    )


def session_notice_reach(
    session: Session, club_id: str, athlete_ids: Iterable[str], today: date
) -> dict[str, Any] | None:
    """``groups.session_notice``: the fields of ``NoticeReach``, with the end of the quiet
    hours when they are on now."""
    reach = cabinet.session_notice_reach(session, club_id, athlete_ids, today)
    if reach is None:
        return None
    s, timezone = get_notify_settings(), _timezone(session, club_id)
    end = cabinet.quiet_until(
        club_local_now(session, club_id), timezone, s.quiet_from, s.quiet_until
    )
    return {**reach, "quiet_until": s.quiet_until if end is not None else None}


def on_session_notice(session: Session, club_id: str, change_id: str, version: int) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    s = get_notify_settings()
    return cabinet.on_session_notice(
        session,
        club_id,
        change_id,
        version,
        cap=s.cabinet_daily_cap,
        timezone=_timezone(session, club_id),
    )


def on_change_decided(session: Session, club_id: str, change_id: str) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    s = get_notify_settings()
    return cabinet.on_change_decided(
        session, club_id, change_id, cap=s.cabinet_daily_cap, timezone=_timezone(session, club_id)
    )


def on_minor_action(
    session: Session,
    club_id: str,
    user_id: str | None,
    athlete_id: str | None,
    what: str,
    ref: str,
) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    s = get_notify_settings()
    return cabinet.on_minor_action(
        session,
        club_id,
        user_id,
        athlete_id,
        what,
        ref,
        cap=s.cabinet_daily_cap,
        timezone=_timezone(session, club_id),
    )


def on_decided(session: Session, club_id: str, what: str, record_id: str) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    s = get_notify_settings()
    return cabinet.on_decided(
        session,
        club_id,
        what,
        record_id,
        cap=s.cabinet_daily_cap,
        timezone=_timezone(session, club_id),
    )


def on_orders_ready(
    session: Session, club_id: str, order_ids: Iterable[str], athlete_id: str, moment: datetime
) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    return cabinet.on_orders_ready(
        session,
        club_id,
        order_ids,
        athlete_id,
        moment,
        cap=get_notify_settings().cabinet_daily_cap,
        timezone=_timezone(session, club_id),
    )


def _timezone(session: Session, club_id: str) -> str:
    """The name of the club's time zone (``app.core.clock``)."""
    return club_timezone(session, club_id).key


MESSAGE_KIND = "cabinet_message"
SUMMARY_KIND = "summary_monthly"  # the monthly letter of the summary module (Telegram)
MESSAGE_WINDOW_MINUTES = 10
ABSENCE_KIND = "absence_notice"
ABSENCE_BACK_KIND = "absence_withdrawn"
REQUEST_KIND = "tournament_request"
FAMILY_KIND = "family_request"


def on_tournament_request(session: Session, club_id: str, request_id: str) -> int:
    """A family asked to take part in a tournament: tell everybody who may answer it, on
    the channels each chose. The family's own words stay in the application."""
    from app.modules.competitions.models import Tournament, TournamentRequest
    from app.modules.competitions.requests import deciders as answerers

    if not enabled_for(session, club_id, {}):
        return 0
    row = session.get(TournamentRequest, request_id)
    if row is None or row.club_id != club_id:
        return 0
    athlete = session.get(Athlete, row.athlete_id)
    tournament = session.get(Tournament, row.tournament_id)
    if athlete is None or tournament is None:
        return 0
    rendered = render(
        REQUEST_KIND, name=athlete.short_name, title=tournament.name, day=tournament.starts_on
    )
    n = 0
    for user_id in answerers(session, row):
        role = member_role(session, club_id, user_id)
        if role is None:
            continue
        for channel, address in user_channels(pref_of(session, user_id)):
            recipient = Recipient(channel, address or user_id, user_id=user_id, role=role)
            if queue(
                session,
                club_id=club_id,
                kind=REQUEST_KIND,
                recipient=recipient,
                rendered=rendered,
                key=dedup_key(REQUEST_KIND, row.id, channel, recipient.address),
                path=f"/tournaments/{tournament.id}#request-{row.id}",
            ):
                n += 1
    session.commit()
    return n


def on_family_request(session: Session, club_id: str, relation_id: str) -> int:
    """Two athletes agreed that they are a family: tell everybody who may confirm it, on
    the channels each chose, with the card each of them can open."""
    from app.modules.family.models import FamilyRelation
    from app.modules.family.service import deciders as confirmers

    if not enabled_for(session, club_id, {}):
        return 0
    row = session.get(FamilyRelation, relation_id)
    if row is None or row.club_id != club_id:
        return 0
    one, two = session.get(Athlete, row.athlete_id), session.get(Athlete, row.other_id)
    if one is None or two is None:
        return 0
    rendered = render(FAMILY_KIND, one=one.short_name, two=two.short_name)
    n = 0
    for user_id, athlete_id in confirmers(session, row).items():
        role = member_role(session, club_id, user_id)
        if role is None:
            continue
        for channel, address in user_channels(pref_of(session, user_id)):
            recipient = Recipient(channel, address or user_id, user_id=user_id, role=role)
            if queue(
                session,
                club_id=club_id,
                kind=FAMILY_KIND,
                recipient=recipient,
                rendered=rendered,
                key=dedup_key(FAMILY_KIND, row.id, channel, recipient.address),
                path=f"/athletes/{athlete_id}/family#relation-{row.id}",
            ):
                n += 1
    session.commit()
    return n


def on_family_decided(session: Session, club_id: str, relation_id: str, status: str) -> int:
    if not enabled_for(session, club_id, {}):
        return 0
    s = get_notify_settings()
    return cabinet.on_family_decided(
        session,
        club_id,
        relation_id,
        status,
        cap=s.cabinet_daily_cap,
        timezone=_timezone(session, club_id),
    )


def on_absence(session: Session, club_id: str, notice_id: str) -> int:
    """An athlete will not come: tell whoever leads the training, once per notice, on the
    channels each chose. The reason may be an illness, so it stays in the application."""
    from app.modules.absence.models import Absence
    from app.modules.absence.service import readers, with_trainings

    if not enabled_for(session, club_id, {}):
        return 0
    notice = session.get(Absence, notice_id)
    if notice is None or notice.club_id != club_id:
        return 0
    athlete = session.get(Athlete, notice.athlete_id)
    if athlete is None or athlete.deleted_at is not None:
        return 0
    said = with_trainings(session, club_id, [notice])[0]
    rendered = render(
        ABSENCE_KIND,
        name=athlete.short_name,
        first=said.first_on,
        last=said.last_on,
        time=said.starts_at or "",
    )
    n = 0
    for user_id in readers(session, notice):
        role = member_role(session, club_id, user_id)
        pref = pref_of(session, user_id)
        if role is None:
            continue
        for channel, address in user_channels(pref):
            recipient = Recipient(channel, address or user_id, user_id=user_id, role=role)
            if queue(
                session,
                club_id=club_id,
                kind=ABSENCE_KIND,
                recipient=recipient,
                rendered=rendered,
                key=dedup_key(ABSENCE_KIND, notice.id, channel, recipient.address),
                path=f"/absences/{notice.id}",
            ):
                n += 1
    session.commit()
    return n


def on_absence_withdrawn(session: Session, club_id: str, notice_id: str) -> int:
    """The athlete comes after all: tell those the first notice has reached, on the same
    channels. A first notice that still waits is not sent any more (``_event_allowed``),
    so there is nothing to take back."""
    from app.modules.absence.models import Absence
    from app.modules.absence.service import readers_back, with_trainings

    if not enabled_for(session, club_id, {}):
        return 0
    notice = session.get(Absence, notice_id)
    athlete = session.get(Athlete, notice.athlete_id) if notice is not None else None
    if notice is None or notice.club_id != club_id or athlete is None or athlete.deleted_at:
        return 0
    path = f"/absences/{notice.id}"
    out = session.scalars(
        select(Delivery).where(
            Delivery.club_id == club_id,
            Delivery.kind == ABSENCE_KIND,
            Delivery.link == path,
            Delivery.status.in_([DeliveryStatus.SENDING.value, DeliveryStatus.SENT.value]),
        )
    ).all()
    allowed = readers_back(session, notice, {str(d.recipient_user_id) for d in out})
    said = with_trainings(session, club_id, [notice])[0]
    rendered = render(
        ABSENCE_BACK_KIND,
        name=athlete.short_name,
        first=said.first_on,
        last=said.last_on,
        time=said.starts_at or "",
    )
    n = 0
    for d in out:
        user_id = str(d.recipient_user_id)
        role = member_role(session, club_id, user_id)
        if user_id not in allowed or role is None:
            continue
        if queue(
            session,
            club_id=club_id,
            kind=ABSENCE_BACK_KIND,
            recipient=Recipient(d.channel, d.recipient, user_id=user_id, role=role),
            rendered=rendered,
            key=dedup_key(ABSENCE_BACK_KIND, notice.id, d.channel, d.recipient),
            path=path,
        ):
            n += 1
    session.commit()
    return n


def on_cabinet_message(session: Session, club_id: str, message_id: str) -> int:
    """Somebody wrote from a personal cabinet: tell the staff who work with the athlete
    and may read the thread, on the channels each of them chose. The text itself stays
    in the application. Several messages in a row make one notice."""
    from app.modules.messages.models import CabinetMessage
    from app.modules.messages.service import MessageService

    if not enabled_for(session, club_id, {}):
        return 0
    message = session.get(CabinetMessage, message_id)
    if message is None or message.club_id != club_id or message.deleted_at is not None:
        return 0
    athlete = session.get(Athlete, message.athlete_id)
    if message.from_staff or athlete is None or athlete.deleted_at is not None:
        return 0
    whole_club = ClubContext(club_id, Actor(None, None, club_id, Role.ADMIN))
    rendered = render(MESSAGE_KIND, name=athlete.short_name, author=message.author_name)
    when = _aware(message.created_at) or utcnow()
    window = int(when.timestamp() // (MESSAGE_WINDOW_MINUTES * 60))
    since = when - timedelta(minutes=MESSAGE_WINDOW_MINUTES)
    path = f"/messages/{athlete.id}"
    n = 0
    for user_id in MessageService(session, whole_club).staff_readers(athlete):
        role = member_role(session, club_id, user_id)
        if role is None:
            continue
        for channel, address in user_channels(pref_of(session, user_id)):
            recipient = Recipient(channel, address or user_id, user_id=user_id, role=role)
            if told_since(session, club_id, MESSAGE_KIND, path, recipient, since):
                continue
            if queue(
                session,
                club_id=club_id,
                kind=MESSAGE_KIND,
                recipient=recipient,
                rendered=rendered,
                key=dedup_key(MESSAGE_KIND, athlete.id, window, channel, recipient.address),
                path=path,
            ):
                n += 1
    session.commit()
    return n
