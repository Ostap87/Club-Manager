"""Notices for the personal cabinets: the athlete from 15 and the parents.

The access rule: an account is told only about the athletes it owns today (a live
:class:`~app.modules.portal.models.PortalLink` that is valid on the day of sending, see
:func:`app.modules.portal.service.link_valid`), never about another athlete, the staff's
notes or other people's names. It is applied when a notice is queued and again right
before it is sent (:func:`still_allowed`): the link may have ended, the child may have
turned 18, the account may be deactivated, or the module may be off for the role. The
person's own choice is re-checked there too (the kind unticked, the channel switched
off), and so is an announcement that was taken down while its notice waited.

A rule's notices also follow the member club (:mod:`.clubs`): none while the rule's
club is deleted or switched off, none about an athlete whose own club is deleted or
switched off, and what was queued before is cancelled by :func:`.delivery.club_block`.
The notices of an event (the club's answer, a decision) do not depend on it; an
announcement addressed to a deleted or switched-off club sends no notice.

Kinds: every kind until the person saves a choice; then exactly the ticked ones, so
with nothing ticked nothing arrives (:func:`wants`).

Channels: in the application always; Telegram and e-mail only after the person switched
them on in "Сповіщення" (``/my/notifications``). E-mail goes to the account's own address
(B24). Quiet hours and a daily cap apply to Telegram and e-mail (settings
``SCM_NOTIFY_QUIET_FROM`` / ``_UNTIL`` and ``SCM_NOTIFY_CABINET_DAILY_CAP``); over the cap
a notice stays in the application only.

A self account of a 15-17-year-old gets the same notices as a parent, except the debt of
a membership: money is the parents' business.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.clock import club_timezone, club_today
from app.core.db import utcnow
from app.core.models import ChangeRequest, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete
from app.modules.notifications import clubs, rules
from app.modules.notifications.messages import Rendered, render
from app.modules.notifications.models import (
    Channel,
    Delivery,
    DeliveryStatus,
    NotificationPref,
    ReminderRule,
    RuleKind,
)
from app.modules.notifications.rules import Item, _athletes, due_items, fresh, source_available

log = logging.getLogger("scm.notifications")

MODULE = "notifications"
PORTAL = "portal"
PREFIX = "my."  # Delivery.kind of a cabinet notice: "my.<kind>"
ADULT_AGE = 18
BATCH = 100  # commit every this many queued notices (an announcement to everybody)

# Rule kinds a rule may also send to the cabinets.
RULE_KINDS: tuple[str, ...] = (
    RuleKind.MEMBERSHIP_EXPIRING.value,
    RuleKind.MEMBERSHIP_DEBT.value,
    RuleKind.MEDICAL_EXPIRING.value,
    RuleKind.INSURANCE_EXPIRING.value,
    RuleKind.EQUIPMENT_RETURN.value,
    RuleKind.TOURNAMENT_UPCOMING.value,
    RuleKind.CUSTOM.value,
)
CLUB_REPLY = "club_reply"
ANNOUNCEMENT = "announcement"
CHANGE_DECIDED = "change_decided"
SESSION_CHANGE = "session_change"
EVENT_KINDS: tuple[str, ...] = (SESSION_CHANGE, CLUB_REPLY, ANNOUNCEMENT, CHANGE_DECIDED)
# What the own account of an athlete under 18 did, for the parents (``portal.minors``).
# Not among the kinds a person chooses: a parent hears it whatever is ticked; Telegram
# and e-mail stay the parent's choice.
MINOR_ACTION = "minor_action"
ALWAYS = frozenset({MINOR_ACTION})
# What a cabinet account may choose on its settings page (all on by default).
KINDS: tuple[str, ...] = RULE_KINDS + EVENT_KINDS
# The page of the cabinet a reminder leads to; any other kind leads to the first page.
PAGE_OF: dict[str, str] = {
    RuleKind.MEMBERSHIP_EXPIRING: "/my/payment",
    RuleKind.MEMBERSHIP_DEBT: "/my/payment",
    RuleKind.MEDICAL_EXPIRING: "/my/documents",
    RuleKind.INSURANCE_EXPIRING: "/my/documents",
    RuleKind.TOURNAMENT_UPCOMING: "/my/results",
    RuleKind.EQUIPMENT_RETURN: "/my/training",
}
PARENTS_ONLY = frozenset({RuleKind.MEMBERSHIP_DEBT.value})
REPLY_WINDOW_MINUTES = 10


# ---- is it on -----------------------------------------------------------------------------


def cabinets_ready(session: Session, club_id: str) -> bool:
    """The cabinets are open and this module is on for them."""
    if PORTAL not in registry:
        return False
    access = ModuleAccess(session, club_id)
    return access.is_enabled(PORTAL, Role.ATHLETE) and access.is_enabled(MODULE, Role.ATHLETE)


# ---- who owns an athlete today ------------------------------------------------------------


@dataclass(frozen=True)
class Owner:
    """An account that may be told about ``athlete`` today."""

    user_id: str
    relation: str  # self | parent
    athlete: Athlete
    athletes_owned: int  # how many athletes the account has (the name is shown when > 1)

    def may_hear(self, kind: str, today: date) -> bool:
        if kind == MINOR_ACTION:
            return self.relation == "parent"
        if kind in PARENTS_ONLY and self.relation == "self":
            return age_on(self.athlete.birth_date, today) >= ADULT_AGE
        return True


def _live_links(session: Session, club_id: str) -> Any:
    from app.modules.portal.models import PortalLink

    return (
        select(PortalLink, Athlete)
        .join(Athlete, Athlete.id == PortalLink.athlete_id)
        .join(User, User.id == PortalLink.user_id)
        .join(UserClub, (UserClub.user_id == User.id) & (UserClub.club_id == club_id))
        .where(
            PortalLink.club_id == club_id,
            PortalLink.deleted_at.is_(None),
            PortalLink.ended_at.is_(None),
            Athlete.club_id == club_id,
            Athlete.deleted_at.is_(None),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            UserClub.role == Role.ATHLETE.value,
        )
    )


def owners_of(
    session: Session, club_id: str, athlete_ids: Iterable[str], today: date
) -> dict[str, list[Owner]]:
    """Athlete id -> the accounts that own the athlete today."""
    from app.modules.portal.models import PortalLink
    from app.modules.portal.service import link_valid

    ids = list(dict.fromkeys(athlete_ids))
    if not ids:
        return {}
    rows = [
        (link, a)
        for link, a in session.execute(
            _live_links(session, club_id).where(PortalLink.athlete_id.in_(ids))
        ).all()
        if link_valid(link, a, today)
    ]
    users = {link.user_id for link, _ in rows}
    counts = _owned_counts(session, club_id, users, today)
    out: dict[str, list[Owner]] = {}
    for link, a in rows:
        out.setdefault(a.id, []).append(
            Owner(link.user_id, link.relation, a, counts.get(link.user_id, 1))
        )
    return out


def _owned_counts(
    session: Session, club_id: str, user_ids: set[str], today: date
) -> dict[str, int]:
    from app.modules.portal.models import PortalLink
    from app.modules.portal.service import link_valid

    if not user_ids:
        return {}
    counts: dict[str, int] = {}
    for link, a in session.execute(
        _live_links(session, club_id).where(PortalLink.user_id.in_(user_ids))
    ).all():
        if link_valid(link, a, today):
            counts[link.user_id] = counts.get(link.user_id, 0) + 1
    return counts


def owner(
    session: Session, club_id: str, user_id: str, athlete_id: str, today: date
) -> Owner | None:
    """The account's ownership of the athlete today, or None."""
    return next(
        (
            o
            for o in owners_of(session, club_id, [athlete_id], today).get(athlete_id, [])
            if o.user_id == user_id
        ),
        None,
    )


# ---- channels, consent and the cap ----------------------------------------------------------


def pref_of(session: Session, user_id: str) -> NotificationPref | None:
    return session.scalar(select(NotificationPref).where(NotificationPref.user_id == user_id))


def wants(pref: NotificationPref | None, kind: str) -> bool:
    """Nothing stored yet: every kind (the default). Once the person saved their choice,
    exactly the ticked kinds: an empty list means none (for the staff it means all)."""
    return pref is None or kind in ALWAYS or kind in (pref.kinds or [])


def notice_key(parts: Iterable[object], athlete_id: str, channel: str, user_id: str) -> str:
    """The dedup key of a cabinet notice: per occasion, athlete, channel and account."""
    from app.modules.notifications.delivery import dedup_key

    return dedup_key(PREFIX, *parts, athlete_id, channel, user_id)


def channels_of(
    session: Session, user_id: str, pref: NotificationPref | None
) -> list[tuple[str, str]]:
    """(channel, address): the application always; Telegram and e-mail only when the
    person switched them on (and, for Telegram, linked a chat; for e-mail, the account
    has an address)."""
    out = [(Channel.IN_APP.value, user_id)]
    chosen = set(pref.channels or []) if pref is not None else set()
    if Channel.TELEGRAM.value in chosen and pref is not None and pref.telegram_chat_id:
        out.append((Channel.TELEGRAM.value, pref.telegram_chat_id))
    if Channel.EMAIL.value in chosen:
        user = session.get(User, user_id)
        if user is not None and user.email:
            out.append((Channel.EMAIL.value, user.email))
    return out


def _day_start(now: datetime, timezone: str) -> datetime:
    local = now.astimezone(ZoneInfo(timezone))
    start = datetime.combine(local.date(), time(0, 0), tzinfo=ZoneInfo(timezone))
    return start.astimezone(UTC)


def over_cap(
    session: Session, user_id: str, channel: str, cap: int, now: datetime, timezone: str
) -> bool:
    """The account already got ``cap`` cabinet notices on this channel today."""
    if channel == Channel.IN_APP.value:
        return False
    count = session.scalar(
        select(func.count(Delivery.id)).where(
            Delivery.recipient_user_id == user_id,
            Delivery.channel == channel,
            Delivery.athlete_id.is_not(None),
            Delivery.status != DeliveryStatus.CANCELLED.value,
            Delivery.created_at >= _day_start(now, timezone),
            Delivery.created_at < now + timedelta(days=1),  # not of a clock that was ahead
        )
    )
    return int(count or 0) >= cap


def _hhmm(value: str) -> time:
    hours, _, minutes = value.partition(":")
    return time(int(hours), int(minutes))


def quiet_until(now: datetime, timezone: str, start: str, end: str) -> datetime | None:
    """When the quiet hours end, if ``now`` falls inside them (club time); else None."""
    zone = ZoneInfo(timezone)
    local = now.astimezone(zone)
    begin, finish = _hhmm(start), _hhmm(end)
    if begin == finish:
        return None
    t = local.time()
    inside = (begin <= t or t < finish) if begin > finish else (begin <= t < finish)
    if not inside:
        return None
    day = local.date() if t < finish else local.date() + timedelta(days=1)
    return datetime.combine(day, finish, tzinfo=zone).astimezone(UTC)


# ---- queueing -------------------------------------------------------------------------------


@dataclass
class Notice:
    """One notice about one athlete for its owners."""

    kind: str  # a cabinet kind (KINDS)
    athlete_id: str
    key: tuple[object, ...]  # dedup parts, without the account and the channel
    context: dict[str, Any]
    path: str
    rule_id: str | None = None
    # Nothing when the account was told about the same page after this moment.
    unless_told_since: datetime | None = None
    last_day: date | None = None  # see ``Delivery.last_day``
    # Other ``key`` s that mean the same was told already (``Item.same_told``).
    same: Callable[[], Iterable[tuple[object, ...]]] = tuple


def _text(o: Owner, kind: str, context: dict[str, Any]) -> Rendered:
    who = o.athlete.first_name if o.athletes_owned > 1 else ""
    return render(f"my_{kind}", who=who, **context)


class Queuer:
    """Queues cabinet notices with the consent, the cap and the dedup key applied."""

    def __init__(self, session: Session, club_id: str, today: date, *, cap: int, timezone: str):
        from app.modules.notifications import delivery

        self.session = session
        self.club_id = club_id
        self.today = today
        self.cap = cap
        self.timezone = timezone
        self.now = utcnow()
        self._delivery = delivery
        self._prefs: dict[str, NotificationPref | None] = {}
        self.queued = 0
        self.over_cap = 0

    def _pref(self, user_id: str) -> NotificationPref | None:
        if user_id not in self._prefs:
            self._prefs[user_id] = pref_of(self.session, user_id)
        return self._prefs[user_id]

    def add(self, notice: Notice, owners: Iterable[Owner]) -> int:
        d = self._delivery
        n = 0
        for o in owners:
            if not o.may_hear(notice.kind, self.today):
                continue
            pref = self._pref(o.user_id)
            if not wants(pref, notice.kind):
                continue
            rendered = _text(o, notice.kind, notice.context)
            for channel, address in channels_of(self.session, o.user_id, pref):
                if over_cap(self.session, o.user_id, channel, self.cap, self.now, self.timezone):
                    self.over_cap += 1  # it stays in the application only
                    continue
                recipient = d.Recipient(channel, address, user_id=o.user_id, role=Role.ATHLETE)
                since = notice.unless_told_since
                if since is not None and d.told_since(
                    self.session, self.club_id, PREFIX + notice.kind, notice.path, recipient, since
                ):
                    continue
                same = (notice_key(k, notice.athlete_id, channel, o.user_id) for k in notice.same())
                delivery = d.queue(
                    self.session,
                    club_id=self.club_id,
                    kind=PREFIX + notice.kind,
                    recipient=recipient,
                    rendered=rendered,
                    key=notice_key(notice.key, notice.athlete_id, channel, o.user_id),
                    rule_id=notice.rule_id,
                    path=notice.path,
                    athlete_id=notice.athlete_id,
                    last_day=notice.last_day,
                    same=same,
                )
                if delivery is not None:
                    n += 1
                    self.queued += 1
                    if self.queued % BATCH == 0:
                        self.session.commit()
        return n


# ---- rule-driven ----------------------------------------------------------------------------


def _tournament_items(
    session: Session, rule: ReminderRule, today: date, only: str | None = None
) -> list[Item]:
    """One item per athlete entered for a tournament that starts on the rule's day. A
    withdrawn entry does not count, as on the cabinet's own tournament card. ``only``: the
    tournaments of this athlete, whatever their day (see ``rules.items_now``)."""
    from app.modules.competitions.models import Registration, RegistrationStatus, Tournament

    target = today + timedelta(days=rule.days_before)
    athletes = select(_athletes(rule, only=only).subquery().c.id)
    stmt = (
        select(Registration, Tournament)
        .join(Tournament, Tournament.id == Registration.tournament_id)
        .where(
            Tournament.club_id == rule.club_id,
            Tournament.deleted_at.is_(None),
            Registration.deleted_at.is_(None),
            Registration.status != RegistrationStatus.WITHDRAWN.value,
            Registration.athlete_id.in_(athletes),
        )
    )
    if only is None:
        stmt = stmt.where(Tournament.starts_on == target)
    rows = session.execute(fresh(stmt)).all()
    seen: set[tuple[str, str]] = set()
    items = []
    for reg, t in rows:
        if (t.id, reg.athlete_id) in seen:
            continue
        seen.add((t.id, reg.athlete_id))
        items.append(
            Item(
                entity_type="tournament",
                entity_id=t.id,
                occasion=t.starts_on,
                context={
                    "event": t.name,
                    "on": t.starts_on,
                    "location": t.location or "",
                    "days": (t.starts_on - today).days,
                },
                athlete_id=reg.athlete_id,
                last_day=t.starts_on,
            )
        )
    return items


def _custom_items(
    session: Session, rule: ReminderRule, today: date, only: str | None = None
) -> list[Item]:
    target = today + timedelta(days=rule.days_before)
    if rule.custom_date is None or (only is None and rule.custom_date != target):
        return []
    return [
        Item(
            entity_type="reminder_rule",
            entity_id=rule.id,
            occasion=rule.custom_date,
            context={"text": rule.custom_text or rule.name, "on": rule.custom_date},
            athlete_id=a.id,
            last_day=rule.custom_date,
        )
        for a in session.scalars(_athletes(rule, only=only))
    ]


def _heard(session: Session, items: list[Item]) -> list[Item]:
    """Without the athletes of a deleted or switched-off member club. A rule for all
    clubs still reports on an athlete of a deleted club to the staff (he is "without a
    club" there); to the cabinets nothing is sent on behalf of a club that is gone."""
    ids = {i.athlete_id for i in items if i.athlete_id}
    if not ids:
        return []
    heard = set(
        session.scalars(
            select(Athlete.id).where(Athlete.id.in_(ids), clubs.alive(Athlete.member_club_id))
        )
    )
    return [i for i in items if i.athlete_id in heard]


def rule_items(
    session: Session, rule: ReminderRule, today: date, due: list[Item] | None = None
) -> list[Item]:
    """The rule's occasions on ``today``, each about one athlete. None while the rule's
    member club is deleted or switched off, and none about an athlete whose own member
    club is deleted or switched off (:func:`_heard`). ``due``: what :func:`due_items`
    gave for this rule and day, when the caller has it already."""
    if rule.kind not in RULE_KINDS or not source_available(session, rule.club_id, rule.kind):
        return []
    if clubs.club_problem(session, rule.member_club_id) is not None:
        return []
    if rule.kind == RuleKind.TOURNAMENT_UPCOMING:
        items = _tournament_items(session, rule, today)
    elif rule.kind == RuleKind.CUSTOM:
        items = _custom_items(session, rule, today)
    else:
        items = due if due is not None else due_items(session, rule, today)
    return _heard(session, items)


def items_now(
    session: Session, rule: ReminderRule, today: date, athlete_id: str
) -> list[Item] | None:
    """``rules.items_now`` with the cabinets' own tournaments and words of the club."""
    if rule.kind not in (RuleKind.TOURNAMENT_UPCOMING, RuleKind.CUSTOM):
        return rules.items_now(session, rule, today, athlete_id)
    if not source_available(session, rule.club_id, rule.kind):
        return None
    own = _custom_items if rule.kind == RuleKind.CUSTOM else _tournament_items
    items = own(session, rule, today, athlete_id)
    return items if items or rules.about_athlete(session, rule, athlete_id) else None


_CONTEXT_KEYS = (
    *("until", "days", "plan", "debt", "provider", "event", "on", "location", "text"),
    "left",  # trainings left on a membership
    *("item", "overdue"),  # a thing of the club to return
    "frozen_until",  # the last frozen day of a membership that is frozen now
)


def _context(item: Item) -> dict[str, Any]:
    return {k: v for k, v in item.context.items() if k in _CONTEXT_KEYS}


def text_again(session: Session, d: Delivery, item: Item) -> Rendered | None:
    """The words of a waiting notice made again from what is true now; None: the account
    does not own the athlete any more."""
    assert d.athlete_id is not None and d.recipient_user_id is not None
    today = club_today(session, d.club_id)
    found = owner(session, d.club_id, d.recipient_user_id, d.athlete_id, today)
    if found is None:
        return None
    return _text(found, d.kind.removeprefix(PREFIX), _context(item))


def queue_rule(
    session: Session,
    rule: ReminderRule,
    today: date,
    *,
    cap: int,
    timezone: str,
    due: list[Item] | None = None,
    not_before: date | None = None,
) -> int:
    """Queue the cabinet notices of a rule that has ``to_cabinets`` on. Does not commit
    (except every :data:`BATCH` notices). ``due``: see :func:`rule_items`; ``not_before``:
    see :func:`.delivery.last_day`."""
    from app.modules.notifications.delivery import last_day

    if not rule.to_cabinets or not cabinets_ready(session, rule.club_id):
        return 0
    items = rule_items(session, rule, today, due)
    owners = owners_of(session, rule.club_id, [i.athlete_id for i in items if i.athlete_id], today)
    q = Queuer(session, rule.club_id, today, cap=cap, timezone=timezone)
    for item in items:
        assert item.athlete_id is not None
        found = owners.get(item.athlete_id)
        if not found:
            continue
        notice = Notice(
            kind=rule.kind,
            athlete_id=item.athlete_id,
            key=item.key_parts(rule),
            context=_context(item),
            path=f"{PAGE_OF.get(rule.kind, '/my')}?a={item.athlete_id}",
            rule_id=rule.id,
            last_day=last_day(item, not_before),
            same=partial(item.same_told, rule),
        )
        q.add(notice, found)
    return q.queued


def reach_today(session: Session, rule: ReminderRule, today: date) -> int:
    """How many cabinet accounts the rule would reach today ("сьогодні отримають: N"):
    those that own an athlete the rule reports on, may hear this kind and did not switch
    it off in their own settings."""
    if rule.kind not in RULE_KINDS or not cabinets_ready(session, rule.club_id):
        return 0
    items = rule_items(session, rule, today)
    return len({o.user_id for o, _ in _hearers(session, rule, items, today)})


def _hearers(
    session: Session, rule: ReminderRule, items: list[Item], today: date
) -> list[tuple[Owner, Item]]:
    """Who would hear of what: the accounts that own the athlete of an item, may hear this
    kind and want it."""
    owners = owners_of(session, rule.club_id, [i.athlete_id for i in items if i.athlete_id], today)
    pairs = [
        (o, i)
        for i in items
        for o in owners.get(i.athlete_id or "", [])
        if o.may_hear(rule.kind, today)
    ]
    if not pairs:
        return []
    prefs = {
        p.user_id: p
        for p in session.scalars(
            select(NotificationPref).where(
                NotificationPref.user_id.in_({o.user_id for o, _ in pairs})
            )
        )
    }
    return [(o, i) for o, i in pairs if wants(prefs.get(o.user_id), rule.kind)]


def would_hear(
    session: Session, rule: ReminderRule, due: list[Item], today: date
) -> list[tuple[str, Item, set[str]]]:
    """(account, item, dedup keys) of the notices :func:`queue_rule` would make of ``due``;
    a key that is there already means it was told. The application is the channel every
    cabinet has, so its keys stand for all."""
    if not rule.to_cabinets or not cabinets_ready(session, rule.club_id):
        return []
    items = rule_items(session, rule, today, due)
    return [
        (
            o.user_id,
            i,
            {
                notice_key(parts, o.athlete.id, Channel.IN_APP.value, o.user_id)
                for parts in (i.key_parts(rule), *i.same_told(rule))
            },
        )
        for o, i in _hearers(session, rule, items, today)
    ]


# ---- event-driven ---------------------------------------------------------------------------


def on_club_reply(
    session: Session, club_id: str, message_id: str, *, cap: int, timezone: str
) -> int:
    """The club answered in an athlete's thread: tell the accounts that own the athlete,
    without the text. Several answers within ten minutes make one notice."""
    from app.modules.messages.models import CabinetMessage

    if not cabinets_ready(session, club_id):
        return 0
    message = session.get(CabinetMessage, message_id)
    if (
        message is None
        or message.club_id != club_id
        or message.deleted_at is not None
        or not message.from_staff
    ):
        return 0
    today = club_today(session, club_id)
    owners = owners_of(session, club_id, [message.athlete_id], today).get(message.athlete_id, [])
    when = (
        message.created_at if message.created_at.tzinfo else message.created_at.replace(tzinfo=UTC)
    )
    window = int(when.timestamp() // (REPLY_WINDOW_MINUTES * 60))
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    q.add(
        Notice(
            kind=CLUB_REPLY,
            athlete_id=message.athlete_id,
            key=(CLUB_REPLY, message.athlete_id, window),
            context={},
            path=f"/my/messages?a={message.athlete_id}",
            unless_told_since=when - timedelta(minutes=REPLY_WINDOW_MINUTES),
        ),
        owners,
    )
    session.commit()
    return q.queued


def _shown(session: Session, club_id: str, athlete: Athlete, today: date) -> Any:
    """Ids of the announcements the athlete's cabinet shows today and a notice tells
    about: the condition is the one the cabinet itself uses
    (:func:`app.modules.messages.service._addressed_to`), so a notice never tells about
    what the cabinet does not show. One thing is narrower here: an announcement addressed
    to a switched-off member club stays on the page of its athletes and gets no notice,
    as nothing is sent on behalf of such a club (a deleted club has no athletes, so the
    cabinet's condition already leaves it out)."""
    from app.modules.messages.models import CabinetAnnouncement
    from app.modules.messages.service import CLUB, _addressed_to

    return select(CabinetAnnouncement.id).where(
        *_addressed_to(session, club_id, athlete, today),
        or_(
            CabinetAnnouncement.audience != CLUB,
            CabinetAnnouncement.audience_id.in_(clubs.reminder_clubs()),
        ),
    )


def _audience(
    session: Session, club_id: str, news: Any, athletes: list[Athlete], today: date
) -> set[str]:
    """Ids of those of ``athletes`` the announcement is addressed to, by :func:`_shown`.

    Asking it for every athlete costs several statements each, so: an announcement to
    everybody or to a member club has one answer for all athletes of the same member
    club and is asked once per club; one to a training group is asked only about the
    athletes who were ever put into that group."""
    from app.modules.messages.models import CabinetAnnouncement
    from app.modules.messages.service import ALL, CLUB, GROUP, groups_on

    def addressed(athlete: Athlete) -> bool:
        stmt = _shown(session, club_id, athlete, today).where(CabinetAnnouncement.id == news.id)
        return session.scalar(stmt) is not None

    if news.audience == GROUP:
        if not groups_on(session, club_id):
            return set()
        from app.modules.groups.models import TrainingGroupMember

        listed = set(
            session.scalars(
                select(TrainingGroupMember.athlete_id).where(
                    TrainingGroupMember.group_id == news.audience_id
                )
            )
        )
        return {a.id for a in athletes if a.id in listed and addressed(a)}
    if news.audience not in (ALL, CLUB):
        return {a.id for a in athletes if addressed(a)}
    by_club: dict[str | None, bool] = {}
    out: set[str] = set()
    for a in athletes:
        club = a.member_club_id if a.live_club is not None else None
        if club not in by_club:
            by_club[club] = addressed(a)
        if by_club[club]:
            out.add(a.id)
    return out


def on_announcement(
    session: Session, club_id: str, announcement_id: str, *, cap: int, timezone: str
) -> int:
    """A new announcement: tell the accounts of the athletes it is addressed to (see
    :func:`_audience`)."""
    from app.modules.messages.models import CabinetAnnouncement

    if not cabinets_ready(session, club_id):
        return 0
    news = session.get(CabinetAnnouncement, announcement_id)
    if news is None or news.club_id != club_id or news.deleted_at is not None:
        return 0
    today = club_today(session, club_id)
    candidates = list(
        dict.fromkeys(a.id for _link, a in session.execute(_live_links(session, club_id)).all())
    )
    owners = owners_of(session, club_id, candidates, today)
    addressed = _audience(
        session, club_id, news, [found[0].athlete for found in owners.values()], today
    )
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    for athlete_id, found in owners.items():
        if athlete_id not in addressed:
            continue
        q.add(
            Notice(
                kind=ANNOUNCEMENT,
                athlete_id=athlete_id,
                key=(ANNOUNCEMENT, news.id),
                context={"title": news.title},
                path=f"/my/messages?a={athlete_id}",
            ),
            found,
        )
    session.commit()
    return q.queued


def _heard_ids(session: Session, athlete_ids: Iterable[str]) -> list[str]:
    """Without the athletes of a deleted or switched-off member club (as ``_heard``)."""
    ids = list(athlete_ids)
    heard = set(
        session.scalars(
            select(Athlete.id).where(Athlete.id.in_(ids), clubs.alive(Athlete.member_club_id))
        )
    )
    return [i for i in ids if i in heard]


def session_notice_reach(
    session: Session, club_id: str, athlete_ids: Iterable[str], today: date
) -> dict[str, Any] | None:
    """Whom a notice about a changed training would reach now; None while the cabinets do
    not hear this module."""
    if not cabinets_ready(session, club_id):
        return None
    told: list[str] = []
    accounts: dict[str, set[str]] = {}
    for athlete_id, owners in owners_of(
        session, club_id, _heard_ids(session, athlete_ids), today
    ).items():
        for o in owners:
            pref = pref_of(session, o.user_id)
            if not o.may_hear(SESSION_CHANGE, today) or not wants(pref, SESSION_CHANGE):
                continue
            accounts[o.user_id] = {c for c, _address in channels_of(session, o.user_id, pref)}
            if athlete_id not in told:
                told.append(athlete_id)
    return {
        "athlete_ids": tuple(told),
        "accounts": len(accounts),
        "telegram": sum(Channel.TELEGRAM.value in c for c in accounts.values()),
        "email": sum(Channel.EMAIL.value in c for c in accounts.values()),
    }


def session_change_path(athlete_id: str, change_id: str) -> str:
    """The cabinet's page at the changed training. The notice is found by its change
    again right before sending (``_session_change_up``)."""
    return f"/my/training?a={athlete_id}#change-{change_id}"


def on_session_notice(
    session: Session, club_id: str, change_id: str, version: int, *, cap: int, timezone: str
) -> int:
    """Somebody confirmed the notice about a changed training: tell the cabinets of the
    athletes of the group, once per version of the change."""
    from app.modules.groups.models import TrainingGroup, TrainingSessionChange
    from app.modules.groups.sessions import athletes_of

    if not cabinets_ready(session, club_id):
        return 0
    change = session.get(TrainingSessionChange, change_id)
    if (
        change is None
        or change.club_id != club_id
        or change.deleted_at is not None
        or change.version != version
        or change.notified_version != version
        or not change.notice_text
    ):
        return 0
    group = session.get(TrainingGroup, change.group_id)
    if group is None:
        return 0
    today = club_today(session, club_id)
    ids = _heard_ids(session, athletes_of(session, club_id, change.group_id, today))
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    for athlete_id, found in owners_of(session, club_id, ids, today).items():
        q.add(
            Notice(
                kind=SESSION_CHANGE,
                athlete_id=athlete_id,
                key=(SESSION_CHANGE, change.id, version),
                context={"group": group.name, "text": change.notice_text},
                path=session_change_path(athlete_id, change.id),
            ),
            found,
        )
    session.commit()
    return q.queued


def on_change_decided(
    session: Session, club_id: str, change_id: str, *, cap: int, timezone: str
) -> int:
    """A change asked for from a cabinet was approved or rejected: tell its author, with
    the decision note."""
    if not cabinets_ready(session, club_id):
        return 0
    cr = session.get(ChangeRequest, change_id)
    if cr is None or cr.club_id != club_id or not cr.requested_by or not cr.entity_id:
        return 0
    today = club_today(session, club_id)
    found = owner(session, club_id, cr.requested_by, cr.entity_id, today)
    if found is None:
        return 0  # not filed from a cabinet, or the account no longer owns the athlete
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    q.add(
        Notice(
            kind=CHANGE_DECIDED,
            athlete_id=cr.entity_id,
            key=(CHANGE_DECIDED, cr.id, cr.status),
            context={
                "what": "change",
                "approved": cr.status == "approved",
                "note": cr.decision_note or "",
            },
            path=f"/my/profile?a={cr.entity_id}",
        ),
        [found],
    )
    session.commit()
    return q.queued


# What the staff decides besides changes of data: the module it lives in, and the page of
# the cabinet where the answer is read.
DECIDED: dict[str, tuple[str, str]] = {
    "certificate": ("medical", "/my/medical"),
    "policy": ("insurance", "/my/insurance"),
    "tournament": ("competitions", "/my/tournaments"),
}


def _decided_row(session: Session, what: str, record_id: str) -> Any:
    if what == "certificate":
        from app.modules.medical.models import CertificateUpload

        return session.get(CertificateUpload, record_id)
    if what == "policy":
        from app.modules.insurance.models import PolicyUpload

        return session.get(PolicyUpload, record_id)
    from app.modules.competitions.models import TournamentRequest

    return session.get(TournamentRequest, record_id)


def _tournament(session: Session, tournament_id: str) -> Any:
    from app.modules.competitions.models import Tournament

    return session.get(Tournament, tournament_id)


def on_decided(
    session: Session, club_id: str, what: str, record_id: str, *, cap: int, timezone: str
) -> int:
    """The staff answered what a cabinet sent (``DECIDED``: a photo of a certificate or of
    a policy, a request to take part in a tournament): tell the accounts that own the
    athlete. Why it was declined is read in the cabinet, not in the message. It goes under
    the kind of the club's other decisions."""
    from app.modules.portal.models import ACCEPTED, DECLINED

    module, page = DECIDED[what]
    if module not in registry or not cabinets_ready(session, club_id):
        return 0
    row = _decided_row(session, what, record_id)
    if row is None or row.club_id != club_id or row.status not in (ACCEPTED, DECLINED):
        return 0
    today = club_today(session, club_id)
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    asked = _tournament(session, row.tournament_id) if what == "tournament" else None
    name = asked.name if asked is not None else ""
    q.add(
        Notice(
            kind=CHANGE_DECIDED,
            athlete_id=row.athlete_id,
            key=(CHANGE_DECIDED, row.id, row.status),
            context={"what": what, "approved": row.status == ACCEPTED, "note": "", "name": name},
            path=f"{page}?a={row.athlete_id}",
            last_day=(asked.ends_on or asked.starts_on) if asked is not None else None,
        ),
        owners_of(session, club_id, [row.athlete_id], today).get(row.athlete_id, []),
    )
    session.commit()
    return q.queued


ORDERS_PAGE = "/my/shop/orders"
ORDER_AT = f"{ORDERS_PAGE}#order-"


READY_NAMES = 3  # the title of a notice is short


def _ready_owners(
    session: Session, club_id: str, order: Any, owners: list[Owner], today: date
) -> list[Owner]:
    """Who hears that ``order`` can be picked up: the account that asked for it; when that
    is the child's own account, or the staff recorded the order, also the parents and the
    adult athlete. What one parent asked for is not told to the other (nor shown)."""
    elders = [
        o for o in owners if o.relation == "parent" or age_on(o.athlete.birth_date, today) >= 18
    ]
    author = next((o for o in owners if o.user_id == order.created_by), None)
    if author in elders and author is not None:
        return [author]
    if author is not None:
        return [author, *elders]
    from app.modules.portal.models import PortalLink

    childs = session.scalar(  # the child's own account, closed since
        select(PortalLink.id).where(
            PortalLink.club_id == club_id,
            PortalLink.user_id == order.created_by,
            PortalLink.athlete_id == order.athlete_id,
            PortalLink.relation == "self",
        )
    )
    if childs:
        return elders
    by_cabinet = session.scalar(
        select(UserClub.role).where(
            UserClub.user_id == order.created_by,
            UserClub.club_id == club_id,
            UserClub.role == Role.ATHLETE.value,
        )
    )
    return [] if by_cabinet else elders


def on_orders_ready(
    session: Session,
    club_id: str,
    order_ids: Iterable[str],
    athlete_id: str,
    moment: datetime,
    *,
    cap: int,
    timezone: str,
) -> int:
    """Things from the club's shop were put aside at ``moment``: the family can come for
    them. The notice names all that waits for them of that order. A thing that went back
    and is ready again is told about again, instead of what was not sent about it yet."""
    if "shop" not in registry or not cabinets_ready(session, club_id):
        return 0
    from app.modules.shop.models import ShopOrder

    named = ShopOrder.id.in_(list(order_ids))
    baskets = select(ShopOrder.basket_id).where(named, ShopOrder.basket_id.is_not(None))
    whole = session.scalars(
        select(ShopOrder)
        .where(
            ShopOrder.club_id == club_id,
            or_(named, ShopOrder.basket_id.in_(baskets)),
            ShopOrder.athlete_id == athlete_id,
            ShopOrder.deleted_at.is_(None),
        )
        .order_by(ShopOrder.id)
    ).all()
    orders = [o for o in whole if o.status == "ready"]
    if not orders:
        return 0
    today = club_today(session, club_id)
    owners = owners_of(session, club_id, [athlete_id], today).get(athlete_id, [])
    names = [f"{o.item_name} ({o.size})" if o.size else o.item_name for o in orders]
    shown = ", ".join(names[:READY_NAMES])
    if len(names) > READY_NAMES:
        shown += f" (+{len(names) - READY_NAMES})"
    session.execute(
        update(Delivery)
        .where(
            Delivery.club_id == club_id,
            Delivery.athlete_id == athlete_id,
            Delivery.link.in_(
                [f"{ORDER_AT}{o.id}" for o in whole]
            ),  # also what was handed over since
            Delivery.status == DeliveryStatus.QUEUED.value,
        )
        .values(status=DeliveryStatus.CANCELLED.value, last_error="Replaced by a newer notice")
        .execution_options(synchronize_session=False)
    )
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    q.add(
        Notice(
            kind=CHANGE_DECIDED,
            athlete_id=athlete_id,
            key=(CHANGE_DECIDED, "order", orders[0].id, moment.isoformat()),
            context={"what": "order", "approved": True, "note": "", "name": shown},
            path=f"{ORDER_AT}{orders[0].id}",
        ),
        _ready_owners(session, club_id, orders[0], owners, today),
    )
    session.commit()
    return q.queued


def on_family_decided(
    session: Session, club_id: str, relation_id: str, status: str, *, cap: int, timezone: str
) -> int:
    """A relation of two athletes was confirmed, declined or ended: tell the accounts of
    both, each once, without the other one's name (it is read in the cabinet)."""
    from app.modules.family.models import FamilyRelation

    if not cabinets_ready(session, club_id):
        return 0
    row = session.get(FamilyRelation, relation_id)
    if row is None or row.club_id != club_id:
        return 0
    today = club_today(session, club_id)
    owners = owners_of(session, club_id, [row.athlete_id, row.other_id], today)
    # An account that has both hears it about its own athlete.
    both = sorted(
        (o for found in owners.values() for o in found), key=lambda o: o.relation != "self"
    )
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    told: set[str] = set()
    for o in both:
        if o.user_id in told:
            continue
        told.add(o.user_id)
        q.add(
            Notice(
                kind=CHANGE_DECIDED,
                athlete_id=o.athlete.id,
                key=(CHANGE_DECIDED, row.id, status),
                context={"what": "family", "approved": status == "confirmed", "note": status},
                path=f"/my/family?a={o.athlete.id}",
            ),
            [o],
        )
    session.commit()
    return q.queued


def _order_waits(session: Session, d: Delivery) -> bool:
    """What a queued notice says can be picked up still can: the thing it leads to, or
    another one ordered together with it. It may have been handed over meanwhile."""
    if "shop" not in registry:
        return False
    from app.modules.shop.models import ShopOrder

    order = session.get(ShopOrder, (d.link or "").removeprefix(ORDER_AT))
    if order is None or order.club_id != d.club_id:
        return False
    together = (
        ShopOrder.basket_id == order.basket_id if order.basket_id else ShopOrder.id == order.id
    )
    return (
        session.scalar(
            select(ShopOrder.id)
            .where(
                ShopOrder.club_id == d.club_id,
                together,
                ShopOrder.status == "ready",
                ShopOrder.deleted_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )


# What the own account of an athlete under 18 may do: the page of the cabinet where the
# parent reads about it.
MINOR_PAGES: dict[str, str] = {
    "change": "/my/profile",
    "absence": "/my/training",
    "tournament": "/my/tournaments",
    "order": "/my/shop/orders",
    "certificate": "/my/medical",
    "policy": "/my/insurance",
    "family": "/my/family",
}
MINOR_WINDOW = timedelta(minutes=1)  # one notice for the requests of one sent form


def on_minor_action(
    session: Session,
    club_id: str,
    user_id: str | None,
    athlete_id: str | None,
    what: str,
    ref: str,
    *,
    cap: int,
    timezone: str,
) -> int:
    """The own account of an athlete under 18 did something (``MINOR_PAGES``): tell the
    parents who have the athlete's cabinet, in one short line: who and what, no details
    and no file. Nobody to tell: nothing is sent. Anybody else acted: nothing either."""
    from app.modules.portal.minors import acted_as_minor

    if what not in MINOR_PAGES or not cabinets_ready(session, club_id):
        return 0
    today = club_today(session, club_id)
    athlete = acted_as_minor(session, club_id, user_id, athlete_id, today)
    if athlete is None:
        return 0
    q = Queuer(session, club_id, today, cap=cap, timezone=timezone)
    path = MINOR_PAGES[what]
    q.add(
        Notice(
            kind=MINOR_ACTION,
            athlete_id=athlete.id,
            key=(MINOR_ACTION, what, ref),
            context={"what": what, "name": athlete.first_name},
            path=path if what == "order" else f"{path}?a={athlete.id}",
            # A form of the card makes a request per group of fields: one notice.
            unless_told_since=q.now - MINOR_WINDOW if what == "change" else None,
        ),
        owners_of(session, club_id, [athlete.id], today).get(athlete.id, []),
    )
    session.commit()
    return q.queued


# ---- right before sending -------------------------------------------------------------------


def _announcement_up(session: Session, d: Delivery, athlete: Athlete, today: date) -> bool:
    """The announcement a queued notice tells about is still shown in the athlete's
    cabinet: it may have been closed or deleted while the notice waited (the quiet hours
    last all night). A notice keeps no id of its announcement, so its dedup key is
    compared with the keys of the announcements the cabinet shows now."""
    if "messages" not in registry or d.athlete_id is None or d.recipient_user_id is None:
        return False
    return any(
        notice_key((ANNOUNCEMENT, news_id), d.athlete_id, d.channel, d.recipient_user_id)
        == d.dedup_key
        for news_id in session.scalars(_shown(session, d.club_id, athlete, today))
    )


def _session_change_up(session: Session, d: Delivery, now: datetime) -> bool:
    """The changed training a queued notice tells about is still changed that way and
    is not over: the change may have been edited or withdrawn while the notice waited
    for the end of the quiet hours. The change is named by the link of the notice, its
    version by the dedup key."""
    if "groups" not in registry or not ModuleAccess(session, d.club_id).is_enabled("groups"):
        return False
    from app.modules.groups.models import TrainingSessionChange, TrainingSlot

    change_id = (d.link or "").partition("#change-")[2]
    change = session.get(TrainingSessionChange, change_id) if change_id else None
    if change is None or change.club_id != d.club_id or change.deleted_at is not None:
        return False
    slot = session.get(TrainingSlot, change.slot_id)
    planned = slot.ends_at if slot is not None else "23:59"
    ends = max(
        (change.held_on, planned),
        (change.new_date or change.held_on, change.new_ends_at or planned),
    )
    here = now.astimezone(club_timezone(session, d.club_id))
    if ends < (here.date(), here.strftime("%H:%M")):
        return False
    key = (SESSION_CHANGE, change.id, change.version)
    return notice_key(key, d.athlete_id or "", d.channel, d.recipient_user_id or "") == d.dedup_key


def announcement_club(session: Session, d: Delivery) -> str | None:
    """Why the member club a queued announcement notice was addressed to no longer
    reminds (:data:`.clubs.DELETED` or :data:`.clubs.OFF`), or None: for the delivery
    log, which then names the club instead of "access revoked". A notice keeps no id of
    its announcement, so its dedup key is compared with the keys of the announcements
    addressed to such clubs (usually there are none)."""
    if (
        d.kind != PREFIX + ANNOUNCEMENT
        or "messages" not in registry
        or d.athlete_id is None
        or d.recipient_user_id is None
    ):
        return None
    from app.modules.messages.models import CabinetAnnouncement
    from app.modules.messages.service import CLUB

    rows = session.execute(
        select(CabinetAnnouncement.id, CabinetAnnouncement.audience_id).where(
            CabinetAnnouncement.club_id == d.club_id,
            CabinetAnnouncement.audience == CLUB,
            CabinetAnnouncement.audience_id.not_in(clubs.reminder_clubs()),
        )
    )
    for news_id, member_club_id in rows:
        key = notice_key((ANNOUNCEMENT, news_id), d.athlete_id, d.channel, d.recipient_user_id)
        if key == d.dedup_key:
            return clubs.club_problem(session, member_club_id)
    return None


def still_allowed(
    session: Session, d: Delivery, today: date | None = None, now: datetime | None = None
) -> bool:
    """A queued cabinet notice may still go out: the cabinets are on, the account still
    owns the athlete today, may hear this kind and still wants it, the announcement it
    tells about is still up, and the channel is still switched on."""
    if d.athlete_id is None or d.recipient_user_id is None:
        return False
    if not cabinets_ready(session, d.club_id):
        return False
    today = today or club_today(session, d.club_id)
    kind = d.kind.removeprefix(PREFIX)
    found = owner(session, d.club_id, d.recipient_user_id, d.athlete_id, today)
    if found is None or not found.may_hear(kind, today):
        return False
    pref = pref_of(session, d.recipient_user_id)
    if not wants(pref, kind):
        return False  # the person unticked this kind while the notice was waiting
    if d.rule_id is not None:
        rule = session.get(ReminderRule, d.rule_id)
        if rule is None or not rule.to_cabinets:
            return False
    if kind == ANNOUNCEMENT and not _announcement_up(session, d, found.athlete, today):
        return False
    if kind == SESSION_CHANGE and not _session_change_up(session, d, now or utcnow()):
        return False
    if (d.link or "").startswith(ORDER_AT) and not _order_waits(session, d):
        return False
    if d.channel == Channel.IN_APP.value:
        return True
    if pref is None or d.channel not in (pref.channels or []):
        return False
    if d.channel == Channel.TELEGRAM.value:
        return pref.telegram_chat_id == d.recipient
    user = session.get(User, d.recipient_user_id)
    return user is not None and user.email == d.recipient
