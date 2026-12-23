"""Whom a message about an athlete goes to, and by which channel each of them can be reached.

Who (the club's age rules, the same as in the cabinets):

- an adult athlete is told in person; a parent's access has ended;
- from 15 to 17 the athlete is told in person and, when the sender chose so, the parents
  too; what is about money goes to the parents only;
- under 15 the parents are told instead of the athlete, whatever the sender chose.

How a person is found: the account of a cabinet, the contacts of the card (the athlete's
own e-mail, a parent's e-mail) and a private chat with the club's bot that is linked to
the athlete. The same person found twice (an account and a contact with one e-mail, the
parent of two children) is one person and gets one message. A person with an account is
told the way they chose in the cabinet: a letter goes to them only when they switched
letters on, and Telegram is not used when their saved choice leaves it out.

Nobody is told about an athlete who left, or on behalf of a member club that is deleted
or switched off (:mod:`app.modules.notifications.clubs`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import User
from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete, AthleteParent, AthleteStatus
from app.modules.broadcast.models import Audience
from app.modules.notifications import cabinet, clubs
from app.modules.notifications.models import Channel, NotificationPref
from app.modules.portal.service import ADULT_AGE, SELF_AGE

SELF, PARENT = "self", "parent"
TELEGRAM_MODULE = "telegram_hub"
CHANNELS = (Channel.TELEGRAM.value, Channel.EMAIL.value, Channel.IN_APP.value)
IN_CHUNK = 500  # values of one IN (...): SQLite limits the variables of a statement


@dataclass
class Person:
    """Somebody to be told; ``athletes``: about whom (the children of a parent)."""

    key: str
    relation: str
    athletes: list[Athlete]
    user_id: str | None = None
    addresses: dict[str, str] = field(default_factory=dict)
    # What tells that two findings are one person: accounts, chats and e-mails.
    marks: set[str] = field(default_factory=set)
    # The person saved the choice of channels in the cabinet, and Telegram is not in it.
    no_telegram: bool = False
    # The own account of an athlete under 18.
    teen: bool = False

    @property
    def athlete_ids(self) -> list[str]:
        return [a.id for a in self.athletes]

    def first(self, channels: Iterable[str]) -> str | None:
        """The first of ``channels`` the person can be reached by."""
        return next((c for c in channels if c in self.addresses), None)

    def name(self) -> str:
        """The athletes' names: a parent is never named to the staff here."""
        return ", ".join(a.short_name for a in self.athletes)


@dataclass(frozen=True)
class _Chat:
    id: str
    chat_id: str
    entity_type: str
    athlete_id: str
    phone: str


def _digits(phone: str | None) -> str:
    digits = "".join(c for c in phone or "" if c.isdigit())
    return digits[-9:] if len(digits) >= 9 else ""


def _chunks(ids: list[str]) -> Iterable[list[str]]:
    for i in range(0, len(ids), IN_CHUNK):
        yield ids[i : i + IN_CHUNK]


def reachable_athletes(session: Session, club_id: str, ids: Iterable[str]) -> list[Athlete]:
    """Those of ``ids`` who are in the club today, by name."""
    found: list[Athlete] = []
    for part in _chunks(list(dict.fromkeys(ids))):
        found += session.scalars(
            select(Athlete).where(
                Athlete.id.in_(part),
                Athlete.club_id == club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status != AthleteStatus.LEFT.value,
                clubs.alive(Athlete.member_club_id),
            )
        )
    return sorted(found, key=lambda a: (a.sort_name, a.id))


def _chats(session: Session, club_id: str, ids: list[str]) -> dict[tuple[str, str], list[_Chat]]:
    """Private chats with the bot that are linked to the athletes: (side, athlete) -> chats.
    A chat the person stopped or blocked is not there."""
    out: dict[tuple[str, str], list[_Chat]] = {}
    if TELEGRAM_MODULE not in registry or not ModuleAccess(session, club_id).is_enabled(
        TELEGRAM_MODULE
    ):
        return out
    from app.modules.telegram_hub.models import EntityType, TgConversation

    sides = {EntityType.ATHLETE.value: SELF, EntityType.GUARDIAN.value: PARENT}
    for part in _chunks(ids):
        for c in session.scalars(
            select(TgConversation)
            .where(
                TgConversation.club_id == club_id,
                TgConversation.entity_type.in_(list(sides)),
                TgConversation.entity_id.in_(part),
                TgConversation.opted_out.is_(False),
                TgConversation.blocked.is_(False),
            )
            .order_by(TgConversation.id)
        ):
            assert c.entity_type is not None and c.entity_id is not None
            chat = _Chat(c.id, c.chat_id, c.entity_type, c.entity_id, _digits(c.phone))
            out.setdefault((sides[c.entity_type], c.entity_id), []).append(chat)
    return out


class _Finder:
    def __init__(self, session: Session, club_id: str, athletes: list[Athlete], today: date):
        self.session = session
        self.today = today
        ids = [a.id for a in athletes]
        self.owners: dict[str, list[cabinet.Owner]] = {}
        if cabinet.cabinets_ready(session, club_id):
            for part in _chunks(ids):
                self.owners.update(cabinet.owners_of(session, club_id, part, today))
        self.chats = _chats(session, club_id, ids)
        user_ids = sorted({o.user_id for found in self.owners.values() for o in found})
        self.users: dict[str, User] = {}
        self.prefs: dict[str, NotificationPref] = {}
        for part in _chunks(user_ids):
            self.users.update(
                (u.id, u) for u in session.scalars(select(User).where(User.id.in_(part)))
            )
            self.prefs.update(
                (p.user_id, p)
                for p in session.scalars(
                    select(NotificationPref).where(NotificationPref.user_id.in_(part))
                )
            )

    def _account(self, athlete: Athlete, user_id: str, relation: str) -> Person:
        pref = self.prefs.get(user_id)
        addresses = dict(cabinet.channels_of(self.session, user_id, pref))
        p = Person(f"u:{user_id}", relation, [athlete], user_id, addresses, {f"u:{user_id}"})
        p.no_telegram = pref is not None and Channel.TELEGRAM.value not in (pref.channels or [])
        user = self.users.get(user_id)
        # A teenager's account often has the family's e-mail: it does not make the teenager
        # and the parent one person (see ``_merged``).
        p.teen = relation == SELF and age_on(athlete.birth_date, self.today) < ADULT_AGE
        if user is not None and user.email and not p.teen:
            p.marks.add(_mail_mark(user.email))
        if pref is not None and pref.telegram_chat_id:
            p.marks.add(f"t:{pref.telegram_chat_id}")
        return p

    @staticmethod
    def _contact(key: str, relation: str, athlete: Athlete, email: str | None) -> Person:
        p = Person(key, relation, [athlete])
        if email:
            p.addresses[Channel.EMAIL.value] = email
            p.marks.add(_mail_mark(email))
        return p

    @staticmethod
    def _add_chat(p: Person, chat: _Chat) -> None:
        # The chat a person linked to the account comes before the club's own link.
        if not p.no_telegram:
            p.addresses.setdefault(Channel.TELEGRAM.value, chat.chat_id)
        p.marks.add(f"t:{chat.chat_id}")

    def side(self, athlete: Athlete, relation: str) -> list[Person]:
        """The people of one side: the athlete, or the parents."""
        people = [
            self._account(athlete, o.user_id, relation)
            for o in self.owners.get(athlete.id, [])
            if o.relation == relation
        ]
        chats = list(self.chats.get((relation, athlete.id), []))
        if relation == SELF:
            if not people:
                people = [self._contact(f"a:{athlete.id}", SELF, athlete, athlete.email)]
            for chat in chats:
                self._add_chat(people[0], chat)
            return people
        return self._parents(athlete, people, chats)

    def _parents(
        self, athlete: Athlete, accounts: list[Person], chats: list[_Chat]
    ) -> list[Person]:
        rows: list[AthleteParent] = athlete.parents
        contacts = [self._contact(f"p:{r.id}", PARENT, athlete, r.email) for r in rows]
        if len(accounts) == 1 and len(contacts) == 1:
            accounts[0].marks |= contacts[0].marks  # one parent: the account is theirs
            by_row = {rows[0].id: accounts[0]}
            contacts = []
        else:
            by_row = {r.id: c for r, c in zip(rows, contacts, strict=True)}
        people = [*accounts, *contacts]
        for chat in chats:
            row = next((r for r in rows if chat.phone and _digits(r.phone) == chat.phone), None)
            linked = next((p for p in accounts if f"t:{chat.chat_id}" in p.marks), None)
            if linked is not None:
                self._add_chat(linked, chat)
            elif row is not None:
                self._add_chat(by_row[row.id], chat)
            elif len(people) == 1 and len(chats) == 1:
                self._add_chat(people[0], chat)
            else:
                p = Person(f"c:{chat.id}", PARENT, [athlete])
                self._add_chat(p, chat)
                people.append(p)
        found = [p for p in people if p.addresses]
        # One parent the club can reach is enough: the other one is not "without a
        # channel". Nobody reachable is one line of the list, not one per parent.
        return found or [people[0] if people else Person(f"g:{athlete.id}", PARENT, [athlete])]


def _mail_mark(email: str) -> str:
    return f"m:{email.strip().lower()}"


def mark(channel: str, address: str) -> str:
    """How an address on a channel is written among a person's ``marks``."""
    return f"t:{address}" if channel == Channel.TELEGRAM.value else _mail_mark(address)


def _absorb(into: Person, p: Person) -> None:
    known = set(into.athlete_ids)
    into.athletes += [a for a in p.athletes if a.id not in known]
    for channel, address in p.addresses.items():
        # An account is told the way the person chose; only a chat with the bot is added.
        if into.user_id is None or (channel == Channel.TELEGRAM.value and not into.no_telegram):
            into.addresses.setdefault(channel, address)
    if p.relation == PARENT:
        into.relation = PARENT
    into.marks |= p.marks


def _merged(people: Iterable[Person]) -> list[Person]:
    """The same person found twice becomes one, accounts first: they carry the person's
    own choice of channels. One letter goes to an address: when a teenager's account and a
    parent share it, the letter is the parent's and the teenager is told another way."""
    out: list[Person] = []
    for p in sorted(people, key=lambda p: p.user_id is None):
        same = [known for known in out if known.marks & p.marks]
        if not same:
            out.append(p)
            continue
        _absorb(same[0], p)
        for other in same[1:]:  # ``p`` ties together two findings that had nothing in common
            _absorb(same[0], other)
            out.remove(other)
    for p in out:
        email = p.addresses.get(Channel.EMAIL.value) if p.teen else None
        if email is not None:
            shared = _mail_mark(email)
            if any(
                o is not p and _mail_mark(o.addresses.get(Channel.EMAIL.value, "")) == shared
                for o in out
            ):
                del p.addresses[Channel.EMAIL.value]
            else:
                p.marks.add(shared)
    for p in out:
        p.athletes.sort(key=lambda a: (a.sort_name, a.id))
    return sorted(out, key=lambda p: (p.athletes[0].sort_name, p.relation != SELF, p.key))


def people_of(
    session: Session,
    club_id: str,
    athlete_ids: Iterable[str],
    *,
    audience: str,
    about_money: bool,
    today: date,
) -> list[Person]:
    """Everybody a message about these athletes goes to, each once, by the athlete's
    name; also those who cannot be reached (no ``addresses``)."""
    athletes = reachable_athletes(session, club_id, athlete_ids)
    finder = _Finder(session, club_id, athletes, today)
    found: list[Person] = []
    for a in athletes:
        age = age_on(a.birth_date, today)
        minor = age < ADULT_AGE
        parents = minor and (audience == Audience.FAMILY.value or about_money or age < SELF_AGE)
        if not minor or (age >= SELF_AGE and not about_money):
            found += finder.side(a, SELF)
        if parents:
            found += finder.side(a, PARENT)
    return _merged(found)
