"""The program tells its owner by itself when something of its own does not work: a backup,
a nightly job, the sending of notices, the cloud, the space on the disk.

Nothing is looked for here a second time. The sources of «Потребує уваги» already know what
is wrong; those whose cause is the program itself name it in ``AttentionSource.troubles``.
The job ``attention.tell`` compares that with what it knew (``AttentionTrouble``) and sends:

* **one notice per problem**, when it is first seen, and one more only if it became urgent
  (little space on the disk, then hardly any);
* **one when it is well again**: the cause has been gone for ``CALM``, and only if the
  problem had been told;
* at most one beginning in ``QUIET`` for the same problem, so that a disk on the edge of the
  limit does not write all day long. A problem that is over before that is not told.

The notice is for the super-administrators who are administrators of the club: in the
application always, and by the channels each has set up for himself
(``notifications.delivery``: retries, the check right before sending, the log). A problem
of a channel is not sent by that channel. What concerns the whole installation is told once,
in the first club that has somebody to tell. The page «Потребує уваги» switched off for the
club changes nothing here: it is a list, this is an alarm.

The text says what does not work, never whose data it was about, an address, a path or what
a server answered. A source that cannot answer now leaves its problems as they are.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.attention import DANGER, AttentionItem, AttentionQuery
from app.core.clock import club_context
from app.core.config import get_settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.i18n import Translator, get_translator
from app.core.models import Club, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.modules.attention.models import AttentionTrouble
from app.modules.attention.service import KEY_MAX, MODULE, installed_sources

log = logging.getLogger(__name__)

KIND = "program_trouble"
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


def _find(session: Session, club_id: str, owner: User, t: Translator, *, first: bool) -> _Found:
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
        except Exception as e:  # the type only, as on the page
            log.error("Troubles of %s could not be read: %s", source.key, type(e).__name__)
            session.rollback()
            continue
        out.asked.add(source.key)
        for item in items:
            if (first or not item.installation) and len(item.key) <= KEY_MAX:
                out.items[(source.key, item.key)] = item
    return out


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _within(moment: datetime | None, span: timedelta, now: datetime) -> bool:
    """``moment`` was less than ``span`` ago. One ahead of now was written by a clock that
    was wrong: it holds nothing up."""
    return moment is not None and timedelta(0) <= now - _aware(moment) < span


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
) -> bool:
    """Queue the notice for everybody; False when there is no way to (the notifications are
    not installed or switched off): it is told once there is one."""
    if "notifications" not in registry:
        return False
    if not ModuleAccess(session, row.club_id).is_enabled("notifications"):
        return False
    from app.modules.notifications import delivery
    from app.modules.notifications.messages import Rendered
    from app.modules.notifications.models import Channel

    in_app = (Channel.IN_APP.value, "")
    for user in people:
        channels = delivery.user_channels(delivery.pref_of(session, user.id))
        for channel, address in dict.fromkeys([in_app, *channels]):
            if channel == without:
                continue
            address = address or user.id
            delivery.queue(
                session,
                club_id=row.club_id,
                kind=KIND,
                recipient=delivery.Recipient(channel, address, user_id=user.id, role=Role.ADMIN),
                rendered=Rendered(title[:TEXT_MAX], body),
                key=delivery.dedup_key(KIND, row.id, now.isoformat(), channel, address),
                path=path,
            )
    return True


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
    if row.ended_at is not None:  # it is back
        row.since, row.ended_at, row.told, row.told_urgent = now, None, False, False
    row.gone_at = None
    row.subject, row.title = item.subject[:TEXT_MAX], item.title[:TEXT_MAX]
    if row.told and (row.told_urgent or not urgent):
        return False
    if not row.told and _within(row.told_at, QUIET, now):
        return False
    title = t.gettext("attention.tell.title", subject=item.subject, title=item.title)
    body = "\n".join(x for x in (item.detail, t.gettext("attention.tell.hint")) if x)
    if not _send(
        session, row, people, now, title=title, body=body, path=item.href, without=item.channel
    ):
        return False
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
    return row.told and _send(
        session,
        row,
        people,
        now,
        title=t.gettext("attention.tell.over", subject=row.subject),
        body=t.gettext("attention.tell.was", title=row.title),
        path=None,
    )


def _tell_club(
    session: Session, club_id: str, people: list[User], t: Translator, now: datetime, first: bool
) -> int:
    found = _find(session, club_id, people[0], t, first=first)
    rows = {
        (r.source, r.item): r
        for r in session.scalars(
            select(AttentionTrouble).where(AttentionTrouble.club_id == club_id)
        )
    }
    told = 0
    for (source, key), item in found.items.items():
        row = rows.get((source, key))
        if row is None:
            row = AttentionTrouble(
                club_id=club_id, source=source, item=key, subject="", title="", since=now
            )
            session.add(row)
            session.flush()  # its id is in the keys of the notices
        told += _here(session, row, item, people, now, t)
    for (source, key), row in rows.items():
        if row.ended_at is None and source in found.asked and (source, key) not in found.items:
            told += _gone(session, row, people, now, t)
    return told


def tell(session: Session, now: datetime | None = None) -> int:
    """The job: club by club, each in its own transaction (the notices are queued together
    with the note that they were). Returns how many problems and ends were told."""
    now = now or utcnow()
    t = get_translator(get_settings().default_locale)
    told = 0
    first = True
    for club_id in list(session.scalars(select(Club.id).order_by(Club.created_at, Club.id))):
        try:
            people = owners(session, club_id)
            if not people:
                continue
            told += _tell_club(session, club_id, people, t, now, first)
            session.commit()
        except Exception as e:  # one club's fault must not leave the others without notices
            session.rollback()
            log.error("Notices about troubles failed for a club: %s", type(e).__name__)
        first = False
    return told
