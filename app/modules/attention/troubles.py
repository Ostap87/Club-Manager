"""The program tells its owner by itself when something of its own does not work: a backup,
a nightly job, the sending of notices, the cloud, the space on the disk.

Nothing is looked for here a second time. The sources of «Потребує уваги» already know what
is wrong; those whose cause is the program itself name it in ``AttentionSource.troubles``.
The job ``attention.tell`` compares that with what it knew (``AttentionTrouble``) and sends:

* **one notice per problem**, when it is seen for the second time (``SETTLE``: in the morning
  the missed backup is being made and the bot has not been asked yet), and one more only if
  it became urgent (little space on the disk, then hardly any);
* **one when it is well again**: the cause has been gone for ``CALM``, and only if the
  problem had been told;
* at most one beginning in ``QUIET`` for the same problem, so that a disk on the edge of the
  limit does not write all day long (unless it is urgent now and was not then). A problem
  that is over before that is not told.

The notice is for the super-administrators who are administrators of the club: in the
application always (written at once, so also when the queue itself does not work), and by
the channels each has set up for himself (``notifications.delivery``: retries, the check
right before sending, the log). A problem of a channel is not sent by that channel, and a
beginning still waiting for its next try is taken back when the problem is over. What
concerns the whole installation is told once, in the first club that can tell it; its notice
in the application is in every club of the owner, whose bell shows one club at a time. The page
«Потребує уваги» switched off for the club changes nothing here: it is a list, this is an
alarm.

The text says what does not work, never whose data it was about, an address, a path or what
a server answered. A source that cannot answer now leaves its problems as they are.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.attention import DANGER, AttentionItem, AttentionQuery, AttentionUnknown
from app.core.clock import club_context
from app.core.config import get_settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.i18n import Translator, get_translator
from app.core.jobs import partly_failed
from app.core.models import Club, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.modules.attention.models import AttentionTrouble
from app.modules.attention.service import KEY_MAX, MODULE, installed_sources

log = logging.getLogger(__name__)

KIND = "program_trouble"
SETTLE = timedelta(minutes=10)
CALM = timedelta(hours=1)
QUIET = timedelta(hours=12)
TEXT_MAX = 200


def owners(session: Session, club_id: str) -> list[User]:
    """The super-administrators among the club's active administrators."""
    return list(
        session.scalars(
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == club_id,
                UserClub.role == Role.ADMIN.value,
                User.is_superadmin.is_(True),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(User.id)
        )
    )


@dataclass
class _Found:
    items: dict[tuple[str, str], AttentionItem]
    # The sources that gave an answer (none is an answer too).
    asked: set[str]


def _find(session: Session, club_id: str, owner: User, t: Translator, done: set[str]) -> _Found:
    """``done``: the sources whose problems of the installation another club has told."""
    actor = Actor(owner.id, owner.display_name, club_id, Role.ADMIN, True)
    ctx = club_context(session, club_id, actor)
    query = AttentionQuery(session, ctx, PermissionService(session, actor), t)
    access = ModuleAccess(session, club_id)
    out = _Found({}, set())
    for module, source in installed_sources():
        if source.troubles is None or (module != MODULE and not access.is_enabled(module)):
            continue
        try:
            items = list(source.troubles(query))
        except AttentionUnknown:
            continue
        except Exception as e:  # the type only, as on the page
            log.error("Troubles of %s could not be read: %s", source.key, type(e).__name__)
            partly_failed(e)
            session.rollback()
            continue
        out.asked.add(source.key)
        for item in items:
            if not (item.installation and source.key in done) and len(item.key) <= KEY_MAX:
                out.items[(source.key, item.key)] = item
    return out


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _within(moment: datetime | None, span: timedelta, now: datetime) -> bool:
    """``moment`` was less than ``span`` ago. One ahead of now was written by a clock that
    was wrong: it holds nothing up."""
    return moment is not None and timedelta(0) <= now - _aware(moment) < span


def _can_tell(session: Session, club_id: str) -> bool:
    return "notifications" in registry and ModuleAccess(session, club_id).is_enabled(
        "notifications"
    )


def _key(row: AttentionTrouble, moment: datetime, channel: str, address: str) -> str:
    from app.modules.notifications.delivery import dedup_key

    return dedup_key(KIND, row.id, int(_aware(moment).timestamp()), channel, address)


def _outside(session: Session, user: User) -> list[tuple[str, str]]:
    """The channels the person has set up, without the application itself."""
    from app.modules.notifications.delivery import pref_of, user_channels

    return [(c, address) for c, address in user_channels(pref_of(session, user.id)) if address]


def _bells(session: Session, row: AttentionTrouble, user: User) -> list[str]:
    """The clubs whose bell shows the notice to the person."""
    if not row.installation:
        return [row.club_id]
    clubs = session.scalars(
        select(UserClub.club_id)
        .where(
            UserClub.user_id == user.id,
            UserClub.role == Role.ADMIN.value,
            UserClub.club_id != row.club_id,
        )
        .order_by(UserClub.club_id)
    )
    return [row.club_id, *(c for c in clubs if _can_tell(session, c))]


def _send(
    session: Session,
    row: AttentionTrouble,
    people: list[User],
    now: datetime,
    *,
    title: str,
    body: str,
    path: str | None,
    without: str = "",
    not_to: frozenset[tuple[str, str]] = frozenset(),
) -> None:
    """``without``: the channel that does not work; ``not_to``: the (channel, address) that
    did not hear of the beginning."""
    from app.modules.notifications import delivery
    from app.modules.notifications.messages import Rendered
    from app.modules.notifications.models import Notification

    title = title[:TEXT_MAX]
    for user in people:
        for club_id in _bells(session, row, user):
            session.add(
                Notification(
                    club_id=club_id,
                    user_id=user.id,
                    kind=KIND,
                    title=title,
                    body=body,
                    link=path,
                    created_at=now,
                )
            )
        for channel, address in _outside(session, user):
            if channel == without or (channel, address) in not_to:
                continue
            delivery.queue(
                session,
                club_id=row.club_id,
                kind=KIND,
                recipient=delivery.Recipient(channel, address, user_id=user.id, role=Role.ADMIN),
                rendered=Rendered(title, body),
                key=_key(row, now, channel, address),
                path=path,
            )


def _take_back(
    session: Session, row: AttentionTrouble, people: list[User]
) -> frozenset[tuple[str, str]]:
    """Cancel the last beginning where it has not left the program: it would come after the
    end. Returns the (channel, address) that never got it, or that it was not sent to."""
    from app.modules.notifications.models import Delivery, DeliveryStatus

    missed = set()
    for user in people:
        for channel, address in _outside(session, user):
            assert row.told_at is not None
            key = _key(row, row.told_at, channel, address)
            session.execute(
                update(Delivery)
                .where(
                    Delivery.dedup_key == key,
                    Delivery.status.in_([DeliveryStatus.QUEUED.value, DeliveryStatus.FAILED.value]),
                )
                .values(status=DeliveryStatus.CANCELLED.value, next_attempt_at=None)
                .execution_options(synchronize_session=False)
            )
            status = session.scalar(select(Delivery.status).where(Delivery.dedup_key == key))
            if status not in (DeliveryStatus.SENT.value, DeliveryStatus.SENDING.value):
                missed.add((channel, address))
    return frozenset(missed)


def _here(
    session: Session,
    row: AttentionTrouble,
    item: AttentionItem,
    people: list[User],
    now: datetime,
    t: Translator,
) -> bool:
    """The problem is there: note it, and tell it when nobody has. True when it was told."""
    urgent = item.tone == DANGER
    if row.ended_at is not None:  # it is back; ``told_urgent`` stays what was told last
        row.since, row.ended_at, row.told = now, None, False
    row.gone_at = None
    row.subject, row.title = item.subject[:TEXT_MAX], item.title[:TEXT_MAX]
    if row.told and (row.told_urgent or not urgent):
        return False
    if not row.told:
        if _within(row.since, SETTLE, now):
            return False
        if _within(row.told_at, QUIET, now) and (row.told_urgent or not urgent):
            return False
    title = t.gettext("attention.tell.title", subject=item.subject, title=item.title)
    body = "\n".join(x for x in (item.detail, t.gettext("attention.tell.hint")) if x)
    if row.told and row.told_at is not None:
        _take_back(session, row, people)
    _send(session, row, people, now, title=title, body=body, path=item.href, without=item.channel)
    row.told, row.told_urgent, row.told_at = True, urgent, now
    return True


def _gone(
    session: Session, row: AttentionTrouble, people: list[User], now: datetime, t: Translator
) -> bool:
    """The problem is not there: after ``CALM`` it is over. True when that was told."""
    if row.gone_at is None or _aware(row.gone_at) > now:
        row.gone_at = now
        return False
    if now - _aware(row.gone_at) < CALM:
        return False
    row.ended_at = now
    if not row.told or row.told_at is None:
        return False
    not_to = _take_back(session, row, people)
    _send(
        session,
        row,
        people,
        now,
        title=t.gettext("attention.tell.over", subject=row.subject),
        body=t.gettext("attention.tell.was", title=row.title),
        path=None,
        not_to=not_to,
    )
    return True


def _take_over(
    session: Session, club_id: str, own: AttentionTrouble | None, source: str, key: str
) -> AttentionTrouble | None:
    """The row of a problem of the installation, wherever it was told until now (that club's
    notifications were switched off, or on again in one before it): it goes on here, so that
    it neither begins a second time nor seems to be over there."""
    others = list(
        session.scalars(
            select(AttentionTrouble)
            .where(
                AttentionTrouble.source == source,
                AttentionTrouble.item == key,
                AttentionTrouble.club_id != club_id,
                AttentionTrouble.installation.is_(True),
                AttentionTrouble.ended_at.is_(None),
            )
            .order_by(AttentionTrouble.told.desc(), AttentionTrouble.since)
        )
    )
    if not others:
        return own
    # The one here only when it is the one that was told.
    row = own if own and own.ended_at is None and own.told else others[0]
    for other in [own, *others]:
        if other is not None and other is not row:
            session.delete(other)
    session.flush()
    row.club_id = club_id
    return row


def _tell_club(
    session: Session, club_id: str, people: list[User], t: Translator, now: datetime, told_of: _Done
) -> int:
    found = _find(session, club_id, people[0], t, told_of.sources)
    # The bot does not answer: that nothing leaves by Telegram is the same problem.
    channels = told_of.channels | {
        i.channel for i in found.items.values() if i.channel and i.installation
    }
    rows = {
        (r.source, r.item): r
        for r in session.scalars(
            select(AttentionTrouble).where(AttentionTrouble.club_id == club_id)
        )
    }
    told = 0
    for (source, key), item in found.items.items():
        row = rows.get((source, key))
        if item.installation:
            row = _take_over(session, club_id, row, source, key)
        if item.channel in channels and not item.installation and not (row and row.told):
            continue
        if row is None:
            row = AttentionTrouble(
                club_id=club_id,
                source=source,
                item=key,
                subject="",
                title="",
                since=now,
                installation=item.installation,
                told=False,
                told_urgent=False,
            )
            session.add(row)
            session.flush()  # its id is in the keys of the notices
        row.installation = item.installation
        told += _here(session, row, item, people, now, t)
    for (source, key), row in rows.items():
        if row.ended_at is None and source in found.asked and (source, key) not in found.items:
            told += _gone(session, row, people, now, t)
    session.commit()
    told_of.sources |= found.asked
    told_of.channels |= channels
    return told


@dataclass
class _Done:
    """What of the installation the clubs before have told."""

    sources: set[str]
    channels: set[str]


def tell(session: Session, now: datetime | None = None) -> int:
    """The job: club by club, each in its own transaction (the notices are written together
    with the note that they were). A club without notifications is passed over: its problems
    are told once there is a way. Returns how many beginnings and ends were told."""
    now = now or utcnow()
    t = get_translator(get_settings().default_locale)
    told = 0
    done = _Done(set(), set())
    for club_id in list(session.scalars(select(Club.id).order_by(Club.created_at, Club.id))):
        try:
            people = owners(session, club_id)
            if people and _can_tell(session, club_id):
                told += _tell_club(session, club_id, people, t, now, done)
        except Exception as e:  # one club's fault must not leave the others without notices
            session.rollback()
            log.error("Notices about troubles failed for a club: %s", type(e).__name__)
            partly_failed(e)
    return told
