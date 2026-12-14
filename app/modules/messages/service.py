"""Threads with the cabinets and announcements: who may read and write what.

The staff: ``message`` read shows the threads of the athletes the coach works with
(member clubs) and the announcements; write lets them answer and announce. A thread is
shared by the staff: a parent writes to the club, whoever works with the child answers.

The cabinets: an account reads and writes the threads of its own athletes (the caller
checks the ownership through the portal) and reads the announcements addressed to them.

What somebody has seen is kept per account (a user preference), so "unread" is each
person's own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import STAFF_ROLES, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.prefs import get_pref, set_pref
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped, search
from app.modules.athletes.service import MemberClubService
from app.modules.messages.events import MessageSent
from app.modules.messages.models import CabinetAnnouncement, CabinetMessage

MODULE = "messages"
MESSAGE = "message"  # the permission resource
BODY_MAX = 2000
TITLE_MAX = 160
THREAD_PAGE = 200  # messages of a thread shown at once (the latest)
THREADS_PAGE = 100
NEWS_PAGE = 30
HOURLY_LIMIT = 30  # messages one cabinet account may send in an hour
UNREAD_DAYS = 90  # older incoming messages do not count as unread
SEEN_PREF = "messages.seen"
ALL, CLUB, GROUP = "all", "club", "group"
GROUPS = "groups"  # the module that owns training groups; used only while it is on
GROUP_RESOURCE = "training.group"


class _MessageRepo(TenantRepository[CabinetMessage]):
    model = CabinetMessage


class _NewsRepo(TenantRepository[CabinetAnnouncement]):
    model = CabinetAnnouncement


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


@dataclass(frozen=True)
class ThreadRow:
    athlete: Athlete
    last: CabinetMessage
    unread: int


@dataclass(frozen=True)
class NewsRow:
    news: CabinetAnnouncement
    audience: str  # in words: everybody, a member club or a group with its name


def clean_body(raw: Any, limit: int = BODY_MAX) -> str:
    """The text as it will be kept: line ends normalised, outer blank space removed."""
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValidationFailed({"body": "messages.error.empty"})
    if len(text) > limit:
        raise ValidationFailed({"body": "messages.error.too_long"})
    return text


class MessageService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)
        self.messages = _MessageRepo(session, ctx)
        self.news = _NewsRepo(session, ctx)

    # ---- what the account has seen ------------------------------------------------------

    def _seen(self) -> dict[str, str]:
        user_id = self.ctx.actor.user_id
        if not user_id:
            return {}
        value = get_pref(self.session, user_id, self.ctx.club_id, SEEN_PREF, {})
        return dict(value) if isinstance(value, dict) else {}

    def seen_at(self, kind: str, athlete_id: str) -> datetime | None:
        raw = self._seen().get(f"{kind}:{athlete_id}")
        try:
            return aware(datetime.fromisoformat(raw)) if raw else None
        except ValueError:
            return None

    def mark_seen(self, athlete_id: str, *kinds: str) -> None:
        """Everything in the athlete's thread ("t") or news ("n") up to now is read by
        the actor. Does not commit."""
        user_id = self.ctx.actor.user_id
        if not user_id:
            return
        seen = self._seen()
        now = utcnow().isoformat()
        seen.update({f"{kind}:{athlete_id}": now for kind in kinds})
        set_pref(self.session, user_id, self.ctx.club_id, SEEN_PREF, seen)

    # ---- threads ------------------------------------------------------------------------

    def thread(self, athlete: Athlete) -> list[CabinetMessage]:
        """The latest messages of the athlete's thread, oldest first."""
        rows = self.session.scalars(
            self.messages.query()
            .where(CabinetMessage.athlete_id == athlete.id)
            .order_by(CabinetMessage.created_at.desc(), CabinetMessage.id.desc())
            .limit(THREAD_PAGE)
        ).all()
        return list(reversed(rows))

    def _sent_lately(self) -> int:
        since = utcnow() - timedelta(hours=1)
        return int(
            self.session.scalar(
                select(func.count(CabinetMessage.id)).where(
                    CabinetMessage.club_id == self.ctx.club_id,
                    CabinetMessage.author_user_id == self.ctx.actor.user_id,
                    CabinetMessage.created_at >= since,
                )
            )
            or 0
        )

    def send(self, athlete: Athlete, raw: Any, *, from_staff: bool) -> CabinetMessage:
        """Add a message to the athlete's thread in the actor's name. The caller has
        checked that the actor may write there (the staff: ``staff_athlete`` and the
        write level; a cabinet: the ownership). Does not commit."""
        body = clean_body(raw)
        if not from_staff and self._sent_lately() >= HOURLY_LIMIT:
            raise ValidationFailed({"body": "messages.error.too_many"})
        actor = self.ctx.actor
        message = self.messages.add(
            CabinetMessage(
                athlete_id=athlete.id,
                author_user_id=actor.user_id,
                author_name=actor.display_name or "",
                from_staff=from_staff,
                body=body,
            )
        )
        self.session.flush()
        self.mark_seen(athlete.id, "t")  # the author has read what was above
        bus.publish(
            self.session,
            MessageSent(
                club_id=self.ctx.club_id,
                actor_id=actor.user_id,
                message_id=message.id,
                athlete_id=athlete.id,
                from_staff=from_staff,
            ),
        )
        return message

    def remove(self, message_id: str) -> CabinetMessage:
        """Take a message out of the thread (administrators only; it is kept)."""
        message = self.messages.get(message_id)
        self.messages.soft_delete(message)
        return message

    # ---- the staff ----------------------------------------------------------------------

    def can_write(self) -> bool:
        return self.perms.can(f"{MESSAGE}.update")

    def staff_athlete(self, athlete_id: str) -> Athlete:
        """An athlete whose thread the staff member may open."""
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id == athlete_id,
        )
        found = self.session.scalars(scoped(stmt, self.ctx)).first()
        if found is None:
            raise NotFound(f"Athlete {athlete_id}")
        return found

    def _incoming(self) -> list[tuple[str, datetime]]:
        """(athlete id, when) of the messages from the cabinets of the actor's athletes
        that are recent enough to count as unread."""
        since = utcnow() - timedelta(days=UNREAD_DAYS)
        stmt = (
            select(CabinetMessage.athlete_id, CabinetMessage.created_at)
            .join(Athlete, Athlete.id == CabinetMessage.athlete_id)
            .where(
                CabinetMessage.club_id == self.ctx.club_id,
                CabinetMessage.deleted_at.is_(None),
                CabinetMessage.from_staff.is_(False),
                CabinetMessage.created_at >= since,
                Athlete.deleted_at.is_(None),
            )
        )
        return [(a, aware(when)) for a, when in self.session.execute(scoped(stmt, self.ctx))]

    def _unread_by_athlete(self) -> dict[str, int]:
        seen = self._seen()
        counts: dict[str, int] = {}
        for athlete_id, when in self._incoming():
            mark = seen.get(f"t:{athlete_id}")
            if not mark or when > aware(datetime.fromisoformat(mark)):
                counts[athlete_id] = counts.get(athlete_id, 0) + 1
        return counts

    def staff_unread(self) -> int:
        """Messages from the cabinets the staff member has not opened yet."""
        return sum(self._unread_by_athlete().values())

    def threads(self) -> list[ThreadRow]:
        """Threads of the actor's athletes, the one written in last first."""
        latest = (
            select(
                CabinetMessage.athlete_id.label("athlete_id"),
                func.max(CabinetMessage.created_at).label("last"),
            )
            .where(CabinetMessage.club_id == self.ctx.club_id, CabinetMessage.deleted_at.is_(None))
            .group_by(CabinetMessage.athlete_id)
            .subquery()
        )
        stmt = (
            select(CabinetMessage, Athlete)
            .join(
                latest,
                and_(
                    CabinetMessage.athlete_id == latest.c.athlete_id,
                    CabinetMessage.created_at == latest.c.last,
                ),
            )
            .join(Athlete, Athlete.id == CabinetMessage.athlete_id)
            .where(
                CabinetMessage.club_id == self.ctx.club_id,
                CabinetMessage.deleted_at.is_(None),
                Athlete.deleted_at.is_(None),
            )
            .order_by(CabinetMessage.created_at.desc(), CabinetMessage.id.desc())
            .limit(THREADS_PAGE)
        )
        unread = self._unread_by_athlete()
        rows: dict[str, ThreadRow] = {}
        for message, athlete in self.session.execute(scoped(stmt, self.ctx)):
            rows.setdefault(athlete.id, ThreadRow(athlete, message, unread.get(athlete.id, 0)))
        return list(rows.values())

    def find_athletes(self, q: str, limit: int = 8) -> list[Athlete]:
        """Athletes of the actor by name, to start a thread with."""
        if not q.strip():
            return []
        stmt = (
            select(Athlete)
            .where(Athlete.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None), search(q))
            .order_by(Athlete.sort_name)
            .limit(limit)
        )
        return list(self.session.scalars(scoped(stmt, self.ctx)))

    def staff_readers(self, athlete: Athlete) -> list[str]:
        """Ids of the active staff who may read the athlete's thread: whom to tell that
        the cabinet wrote. Each is asked with their own rights and member clubs."""
        from app.core.context import Actor

        rows = self.session.execute(
            select(User.id, User.display_name, UserClub.role)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.ctx.club_id,
                UserClub.role.in_(STAFF_ROLES),
                User.deleted_at.is_(None),
                User.is_active.is_(True),
            )
            .order_by(User.id)
        ).all()
        access = ModuleAccess(self.session, self.ctx.club_id)
        found = []
        for user_id, name, role in rows:
            actor = Actor(user_id, name, self.ctx.club_id, Role(role))
            ctx = ClubContext(club_id=self.ctx.club_id, actor=actor)
            if not access.is_enabled(MODULE, actor.role):
                continue
            if not PermissionService(self.session, actor).can_read(MESSAGE):
                continue
            mine = scoped(select(Athlete.id).where(Athlete.id == athlete.id), ctx)
            if self.session.scalar(mine) is not None:
                found.append(user_id)
        return found

    # ---- announcements: whom they are for --------------------------------------------------

    def audience_choices(self) -> list[tuple[str, str, list[tuple[str, str]]]]:
        """(kind, label key, [(id, name)]) the actor may address; "all" has no ids and is
        the administrator's. Training groups are offered while the groups module is on
        and the actor may see the groups."""
        out: list[tuple[str, str, list[tuple[str, str]]]] = []
        if self.ctx.actor.is_admin:
            out.append((ALL, "messages.audience.all", []))
        clubs = [(c.id, c.label) for c in MemberClubService(self.session, self.ctx).visible()]
        if clubs:
            out.append((CLUB, "messages.audience.club", clubs))
        if groups_on(self.session, self.ctx.club_id, self.ctx.actor.role) and self.perms.can_read(
            GROUP_RESOURCE
        ):
            from app.modules.groups.service import group_service

            groups = [(g.id, g.name) for g in group_service(self.session, self.ctx).groups()]
            if groups:
                out.append((GROUP, "messages.audience.group", groups))
        return out

    def _audience_name(self, news: CabinetAnnouncement, t: Any) -> str:
        label = f"messages.audience.{news.audience}"
        name = ""
        if news.audience == ALL:
            return str(t.gettext(label))
        if news.audience == CLUB:
            club = MemberClubService(self.session, self.ctx).find(news.audience_id or "")
            name = club.label if club is not None else ""
        elif news.audience == GROUP and GROUPS in registry:
            from app.modules.groups.models import TrainingGroup

            group = self.session.get(TrainingGroup, news.audience_id or "")
            name = group.name if group is not None and group.club_id == self.ctx.club_id else ""
        else:
            label = "messages.audience.gone"
        return f"{t.gettext(label)}: {name}" if name else str(t.gettext(label))

    def announce(self, raw_title: Any, raw_body: Any, target: str) -> CabinetAnnouncement:
        """Publish an announcement; ``target`` is "all" or "<kind>:<id>" from
        ``audience_choices``. The caller has checked the write level. Does not commit."""
        errors: dict[str, str] = {}
        title = " ".join(str(raw_title or "").split())
        if not title:
            errors["title"] = "messages.error.title"
        elif len(title) > TITLE_MAX:
            errors["title"] = "messages.error.too_long"
        try:
            body = clean_body(raw_body)
        except ValidationFailed as exc:
            errors.update(exc.errors)
            body = ""
        kind, _, target_id = str(target or "").partition(":")
        allowed = {
            (k, option_id)
            for k, _label, options in self.audience_choices()
            for option_id in ([o[0] for o in options] or [""])
        }
        if (kind, target_id) not in allowed:
            errors["target"] = "messages.error.target"
        if errors:
            raise ValidationFailed(errors)
        news = self.news.add(
            CabinetAnnouncement(
                title=title,
                body=body,
                audience=kind,
                audience_id=target_id or None,
                author_name=self.ctx.actor.display_name or "",
                is_active=True,
            )
        )
        self.session.flush()
        return news

    def _mine(self, news: CabinetAnnouncement, choices: set[tuple[str, str]]) -> bool:
        """Is the announcement one the staff member could have addressed (so may see and
        take down)? Announcements to everybody are shown to all the staff."""
        return (
            self.ctx.actor.is_admin
            or news.audience == ALL
            or (news.audience, news.audience_id or "") in choices
        )

    def announcements(self, t: Any, *, with_closed: bool = False) -> list[NewsRow]:
        """Announcements the staff member may see, newest first."""
        stmt = self.news.query().order_by(
            CabinetAnnouncement.created_at.desc(), CabinetAnnouncement.id.desc()
        )
        if not with_closed:
            stmt = stmt.where(CabinetAnnouncement.is_active.is_(True))
        choices = {
            (kind, option_id)
            for kind, _label, options in self.audience_choices()
            for option_id, _name in options
        }
        rows = self.session.scalars(stmt.limit(200)).all()
        return [NewsRow(n, self._audience_name(n, t)) for n in rows if self._mine(n, choices)]

    def close(self, news_id: str) -> CabinetAnnouncement:
        """Take an announcement down: by an administrator, or by a coach who could have
        addressed it (not one for everybody). Does not commit."""
        news = self.news.get(news_id)
        choices = {
            (kind, option_id)
            for kind, _label, options in self.audience_choices()
            for option_id, _name in options
        }
        if not self.ctx.actor.is_admin and (news.audience == ALL or not self._mine(news, choices)):
            raise PermissionDenied(f"{MESSAGE}.update")
        self.news.update(news, {"is_active": False})
        return news

    def remove_news(self, news_id: str) -> None:
        self.news.soft_delete(self.news.get(news_id))


# ---- the cabinets: no viewer, the caller owns the athlete ---------------------------------


def groups_on(session: Session, club_id: str, role: Role | None) -> bool:
    return GROUPS in registry and ModuleAccess(session, club_id).is_enabled(GROUPS, role)


def _groups_of(session: Session, club_id: str, athlete: Athlete, today: date) -> set[str]:
    """Training groups the athlete is in today (the groups module is on)."""
    from sqlalchemy import or_

    from app.modules.groups.models import TrainingGroup, TrainingGroupMember

    return set(
        session.scalars(
            select(TrainingGroup.id)
            .join(TrainingGroupMember, TrainingGroupMember.group_id == TrainingGroup.id)
            .where(
                TrainingGroup.club_id == club_id,
                TrainingGroup.deleted_at.is_(None),
                TrainingGroupMember.athlete_id == athlete.id,
                TrainingGroupMember.deleted_at.is_(None),
                TrainingGroupMember.joined_on <= today,
                or_(TrainingGroupMember.left_on.is_(None), TrainingGroupMember.left_on >= today),
            )
        )
    )


def news_for(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> Sequence[CabinetAnnouncement]:
    """Announcements addressed to the athlete that are still up, newest first."""
    belongs: dict[str, set[str]] = {CLUB: {athlete.member_club_id or ""} - {""}}
    if groups_on(session, club_id, Role.ATHLETE):
        belongs[GROUP] = _groups_of(session, club_id, athlete, today)
    rows = session.scalars(
        select(CabinetAnnouncement)
        .where(
            CabinetAnnouncement.club_id == club_id,
            CabinetAnnouncement.deleted_at.is_(None),
            CabinetAnnouncement.is_active.is_(True),
        )
        .order_by(CabinetAnnouncement.created_at.desc(), CabinetAnnouncement.id.desc())
        .limit(200)
    ).all()
    return [
        n
        for n in rows
        if n.audience == ALL or (n.audience_id or "") in belongs.get(n.audience, set())
    ][:NEWS_PAGE]


def cabinet_unread(svc: MessageService, athlete: Athlete, today: date) -> tuple[int, int]:
    """(messages from the club, announcements) the account has not seen for the athlete."""
    since = utcnow() - timedelta(days=UNREAD_DAYS)
    seen_thread = svc.seen_at("t", athlete.id)
    seen_news = svc.seen_at("n", athlete.id)
    written = svc.session.scalars(
        select(CabinetMessage.created_at).where(
            CabinetMessage.club_id == svc.ctx.club_id,
            CabinetMessage.athlete_id == athlete.id,
            CabinetMessage.deleted_at.is_(None),
            CabinetMessage.from_staff.is_(True),
            CabinetMessage.created_at >= since,
        )
    ).all()
    thread = sum(1 for when in written if seen_thread is None or aware(when) > seen_thread)
    news = sum(
        1
        for n in news_for(svc.session, svc.ctx.club_id, athlete, today)
        if aware(n.created_at) >= since and (seen_news is None or aware(n.created_at) > seen_news)
    )
    return thread, news
