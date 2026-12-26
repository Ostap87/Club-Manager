"""Telegram hub: permissions, visibility, chats, posts, conversations and broadcasts.

Rules (see ``docs/telegram.md``):

* RBAC resource ``telegram`` (none / read / write). Only admins register, confirm,
  configure and remove chats, and only admins delete posts (``delete`` is an admin-only
  action). Posting needs write, and a coach posts only to chats the admin allowed for
  them (``post_user_ids`` or ``post_roles``).
* A conversation (a private chat with the bot) is visible when the actor may see the
  person it is linked to: an athlete or their guardian -> the athlete is visible
  (member-club scope) and ``athlete.contacts`` is readable; a helper -> the helper list
  rules (owner / shared with the actor); a user of the club -> admins only. Unlinked
  conversations (unknown senders) -> admins and the users an admin named in the hub
  settings. Anything else answers 404.
* Public posts (channels and groups) name athletes or show their photos only with the
  consent recorded on the athlete (``Athlete.consent_given``); people without it are left
  out and the composer says how many.

Web requests never call Telegram: they write rows and the job (:mod:`.worker`) sends.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Select, false, func, or_, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.clock import club_timezone
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import read_once, utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import STAFF_ROLES, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.admin_rights import kept_hidden, visible_users
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.search import matches, words
from app.core.storage import Storage, new_key, put_for_row
from app.core.storage.names import clean_name
from app.core.tenancy import NotFound
from app.modules.athletes.models import Athlete, Discipline, athlete_discipline
from app.modules.athletes.queries import search
from app.modules.athletes.service import CONTACTS, CORE, AthleteRepository
from app.modules.notifications.models import Channel, NotificationPref
from app.modules.telegram_hub.bot import clean_html, esc, plain, storage_ext
from app.modules.telegram_hub.models import (
    BroadcastStatus,
    ChatKind,
    ChatStatus,
    Direction,
    EntityType,
    LinkSource,
    PendingAction,
    PostStatus,
    RecipientStatus,
    RequestStatus,
    ScheduleMode,
    TgBroadcast,
    TgBroadcastRecipient,
    TgChat,
    TgClubSettings,
    TgConversation,
    TgLinkCode,
    TgMessage,
    TgPost,
    TgRequest,
    TgTemplate,
)
from app.modules.telegram_hub.settings import hub_settings

RESOURCE = "telegram"
MODULE = "telegram_hub"
PAGE_SIZE = 50
TEXT_MAX = 4000
CHUNK = 500  # ids asked about in one query
CAPTION_MAX = 1000
TEMPLATES = ("training_cancelled", "training_moved", "competition", "results", "departure")
SELECTIONS = ("member_club", "discipline", "team", "helpers", "users")
POST_ROLES = (Role.COACH.value,)
PHOTO_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MEDALS = {1: "\U0001f947", 2: "\U0001f948", 3: "\U0001f949"}


# What an administrator sets for a chat: recorded before and after.
CHAT_SETTINGS = (
    "team_id",
    "post_user_ids",
    "post_roles",
    "store_messages",
    "schedule_mode",
    "allow_requests",
)


def chat_hash(chat_id: str | int) -> str:
    """Short hash of a chat id for the audit log (ids themselves are not recorded)."""
    return hashlib.sha256(str(chat_id).encode()).hexdigest()[:12]


def _text(raw: Any, limit: int) -> str:
    return str(raw or "").strip()[:limit]


def _bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "on", "yes")


def _ids(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    return [str(i).strip() for i in items if str(i).strip()]


def digits(phone: str | None) -> str:
    """Last 9 digits of a phone number (enough to match +380 / 0XX forms)."""
    d = re.sub(r"\D", "", phone or "")
    return d[-9:] if len(d) >= 9 else ""


@dataclass(frozen=True)
class Upload:
    filename: str
    content_type: str
    data: bytes


@dataclass
class Person:
    """A broadcast recipient candidate."""

    name: str
    chat_id: str | None
    conversation_id: str | None = None
    user_id: str | None = None


@dataclass
class Preview:
    total: int
    recipients: list[Person]
    without: list[str] = field(default_factory=list)
    label: str = ""


@dataclass
class Filled:
    text: str
    excluded: list[str] = field(default_factory=list)  # names left out (consent)


@dataclass(frozen=True)
class LinkTarget:
    entity_type: str
    entity_id: str
    label: str
    href: str | None


class HubService:
    def __init__(
        self, session: Session, ctx: ClubContext, settings: Settings, t: Translator
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.settings = settings
        self.t = t
        self.perms = PermissionService(session, ctx.actor)
        self._athlete_ids: set[str] | None = None
        self._helper_ids: set[str] | None = None

    # ---- access -----------------------------------------------------------------------

    def require_module(self) -> None:
        # Works only together with notifications (the bot and the update loop).
        if not self._module_on("notifications"):
            raise NotFound("Telegram")
        self.perms.require(f"{RESOURCE}.read")

    @property
    def me(self) -> str:
        if not self.ctx.actor.user_id:
            raise PermissionDenied(f"{RESOURCE}.read")
        return self.ctx.actor.user_id

    @property
    def is_admin(self) -> bool:
        return self.ctx.actor.is_admin

    @property
    def can_write(self) -> bool:
        return self.perms.can(f"{RESOURCE}.update")

    def require_write(self) -> None:
        self.perms.require(f"{RESOURCE}.update")

    def require_admin(self) -> None:
        if not self.is_admin:
            raise PermissionDenied(f"{RESOURCE}.admin")

    @property
    def club_id(self) -> str:
        return self.ctx.club_id

    def _module_on(self, module: str) -> bool:
        return module in registry and ModuleAccess(self.session, self.club_id).is_enabled(
            module, self.ctx.actor.role
        )

    # ---- visibility of people -----------------------------------------------------------

    def can_see_contacts(self) -> bool:
        return self.perms.can(f"{CONTACTS}.read")

    def _visible_athletes(self) -> Select[Any]:
        """The ids of the athletes the viewer sees, as a query."""
        return AthleteRepository(self.session, self.ctx).query().with_only_columns(Athlete.id)

    def visible_athlete_ids(self) -> set[str]:
        if self._athlete_ids is None:
            if not self.can_see_contacts():
                self._athlete_ids = set()
            else:
                self._athlete_ids = set(self.session.scalars(self._visible_athletes()))
        return self._athlete_ids

    def helper_service(self) -> Any | None:
        if not self._module_on("helpers"):
            return None
        from app.modules.helpers.service import HELPER, HelperService

        if not self.perms.can(f"{HELPER}.read"):
            return None
        return HelperService(self.session, self.ctx)

    def visible_helper_ids(self) -> set[str]:
        if self._helper_ids is None:
            svc = self.helper_service()
            if svc is None:
                self._helper_ids = set()
            else:
                from app.modules.helpers.models import Helper

                def read() -> frozenset[str]:
                    stmt = svc.query(include_archived=True).with_only_columns(Helper.id)
                    return frozenset(self.session.scalars(stmt))

                key = ("telegram.helpers", self.club_id, self.ctx.actor)
                self._helper_ids = set(read_once(self.session, key, read))
        return self._helper_ids

    def club_settings(self) -> TgClubSettings:
        row = self.session.scalar(
            select(TgClubSettings).where(TgClubSettings.club_id == self.club_id)
        )
        if row is None:
            row = TgClubSettings(club_id=self.club_id, unlinked_user_ids=[])
            self.session.add(row)
            self.session.flush()
        return row

    def sees_unlinked(self) -> bool:
        if self.is_admin:
            return True
        row = self.session.scalar(
            select(TgClubSettings).where(TgClubSettings.club_id == self.club_id)
        )
        return bool(row and self.ctx.actor.user_id in (row.unlinked_user_ids or []))

    def _conversation_scope(self) -> Any:
        conds: list[Any] = []
        if self.can_see_contacts():
            # A query inside the query: not a list of the whole club in each of them.
            conds.append(
                TgConversation.entity_type.in_(
                    (EntityType.ATHLETE.value, EntityType.GUARDIAN.value)
                )
                & TgConversation.entity_id.in_(self._visible_athletes())
            )
        helpers = self.visible_helper_ids()
        if helpers:
            conds.append(
                (TgConversation.entity_type == EntityType.HELPER.value)
                & TgConversation.entity_id.in_(helpers)
            )
        if self.is_admin:
            conds.append(TgConversation.entity_type == EntityType.USER.value)
        if self.sees_unlinked():
            conds.append(TgConversation.entity_type.is_(None))
        return or_(*conds) if conds else false()

    # ---- chats ------------------------------------------------------------------------

    def _chats(self) -> Select[Any]:
        return select(TgChat).where(TgChat.club_id == self.club_id, TgChat.deleted_at.is_(None))

    def may_post(self, chat: TgChat) -> bool:
        if chat.status != ChatStatus.ACTIVE.value or not self.can_write:
            return False
        if self.is_admin:
            return True
        role = self.ctx.actor.role.value if self.ctx.actor.role else ""
        return self.me in (chat.post_user_ids or []) or role in (chat.post_roles or [])

    def _all_chats(self) -> list[TgChat]:
        stmt = self._chats().order_by(TgChat.status, TgChat.title)
        return cast(list[TgChat], list(self.session.scalars(stmt)))

    def chats(self, *, include_removed: bool = False) -> list[TgChat]:
        # The home page asks three times: its block and two kinds of what needs attention.
        key = ("telegram.chats", self.club_id)
        rows = [*read_once(self.session, key, self._all_chats)]
        if not include_removed:
            rows = [c for c in rows if c.status != ChatStatus.REMOVED.value or self.is_admin]
        if self.is_admin:
            return rows
        return [c for c in rows if self.may_post(c)]

    def chat(self, chat_id: str) -> TgChat:
        chat = cast(TgChat | None, self.session.scalar(self._chats().where(TgChat.id == chat_id)))
        if chat is None or (not self.is_admin and not self.may_post(chat)):
            raise NotFound(f"Telegram chat {chat_id}")
        return chat

    def add_chat(self, raw: Mapping[str, Any]) -> TgChat:
        """Admin: register a chat by its id (-100...) or @username; the job checks it."""
        self.require_admin()
        ref = _text(raw.get("chat"), 64)
        if ref.startswith("https://t.me/"):
            ref = "@" + ref.removeprefix("https://t.me/").strip("/")
        if not (re.fullmatch(r"-?\d{5,20}", ref) or re.fullmatch(r"@[A-Za-z0-9_]{4,32}", ref)):
            raise ValidationFailed({"chat": "telegram_hub.error.chat_ref"})
        existing = self.session.scalar(
            select(TgChat).where(TgChat.club_id == self.club_id, TgChat.chat_id == ref)
        )
        if existing is not None and existing.deleted_at is None:
            raise ValidationFailed({"chat": "telegram_hub.error.chat_exists"})
        # One bot serves the whole installation: a chat belongs to the club that
        # registered it first (a pending chat counts). An @name is checked by the job.
        taken = self.session.scalar(
            select(TgChat.id).where(
                TgChat.chat_id == ref,
                TgChat.club_id != self.club_id,
                TgChat.deleted_at.is_(None),
                TgChat.status != ChatStatus.REMOVED.value,
            )
        )
        if taken is not None:
            raise ValidationFailed({"chat": "telegram_hub.error.chat_taken"})
        chat = existing or TgChat(club_id=self.club_id, chat_id=ref, kind=ChatKind.CHANNEL.value)
        chat.deleted_at = None
        chat.title = _text(raw.get("title"), 255) or ref
        chat.username = ref[1:] if ref.startswith("@") else None
        chat.status = ChatStatus.ACTIVE.value
        chat.check_requested = True
        chat.created_by = self.me
        self.session.add(chat)
        self.session.flush()
        self._audit_chat("telegram_chat_registered", chat)
        return chat

    def confirm_chat(self, chat: TgChat) -> TgChat:
        self.require_admin()
        chat.status = ChatStatus.ACTIVE.value
        chat.check_requested = True
        self._audit_chat("telegram_chat_registered", chat)
        return chat

    def remove_chat(self, chat: TgChat) -> None:
        self.require_admin()
        chat.status = ChatStatus.REMOVED.value
        chat.deleted_at = utcnow()
        chat.deleted_by = self.me
        for post in self.session.scalars(
            select(TgPost).where(
                TgPost.chat_ref_id == chat.id,
                TgPost.status.in_((PostStatus.SCHEDULED.value, PostStatus.QUEUED.value)),
            )
        ):
            post.status = PostStatus.CANCELLED.value
        self._audit_chat("telegram_chat_removed", chat)

    def update_chat(self, chat: TgChat, raw: Mapping[str, Any]) -> TgChat:
        self.require_admin()
        team_id = _text(raw.get("team_id"), 26) or None
        if team_id and team_id not in {t.id for t in self.teams()}:
            raise ValidationFailed({"team_id": "telegram_hub.error.team"})
        users = {u.id for u in self.club_users()}
        before = {k: getattr(chat, k) for k in CHAT_SETTINGS}
        chat.team_id = team_id
        hidden = kept_hidden(self.session, self.ctx.actor, chat.post_user_ids or [])
        chat.post_user_ids = [u for u in _ids(raw.get("post_user_ids")) if u in users] + hidden
        chat.post_roles = [r for r in _ids(raw.get("post_roles")) if r in POST_ROLES]
        group = chat.kind != ChatKind.CHANNEL.value
        chat.store_messages = _bool(raw.get("store_messages")) and group
        mode = _text(raw.get("schedule_mode"), 16) or ScheduleMode.OFF.value
        if mode not in {m.value for m in ScheduleMode}:
            raise ValidationFailed({"schedule_mode": "telegram_hub.error.schedule_mode"})
        chat.schedule_mode = mode if group else ScheduleMode.OFF.value
        chat.allow_requests = _bool(raw.get("allow_requests")) and group
        changes = {
            k: [old, getattr(chat, k)] for k, old in before.items() if old != getattr(chat, k)
        }
        if changes:
            self._audit("telegram_chat_updated", "tg_chat", chat.id, changes=changes)
        return chat

    # ---- requests of group members (/ask) ---------------------------------------------

    def requests(self, chat: TgChat, limit: int = 50) -> list[TgRequest]:
        """Open requests first, then the latest answered or closed ones."""
        stmt = (
            select(TgRequest)
            .where(TgRequest.club_id == self.club_id, TgRequest.chat_ref_id == chat.id)
            .order_by((TgRequest.status != RequestStatus.OPEN.value), TgRequest.created_at.desc())
            .limit(limit)
        )
        return list(self.session.scalars(stmt))

    def request(self, request_id: str) -> TgRequest:
        req = self.session.scalar(
            select(TgRequest).where(TgRequest.id == request_id, TgRequest.club_id == self.club_id)
        )
        if req is None:
            raise NotFound(f"Telegram request {request_id}")
        self.chat(req.chat_ref_id)  # only people who see the chat see its requests
        return req

    def close_request(self, req: TgRequest) -> None:
        chat = self.chat(req.chat_ref_id)
        if not self.may_post(chat):
            raise PermissionDenied(f"{RESOURCE}.update")
        if req.status == RequestStatus.OPEN.value:
            req.status = RequestStatus.CLOSED.value
            req.answered_by = self.me
            req.answered_at = utcnow()
            self._audit("telegram_request_closed", "tg_chat", chat.id)

    def open_requests(self) -> dict[str, int]:
        """Open requests per chat, for the chats this user sees."""
        ids = [c.id for c in self.chats()]
        if not ids:
            return {}
        rows = self.session.execute(
            select(TgRequest.chat_ref_id, func.count())
            .where(
                TgRequest.club_id == self.club_id,
                TgRequest.chat_ref_id.in_(ids),
                TgRequest.status == RequestStatus.OPEN.value,
            )
            .group_by(TgRequest.chat_ref_id)
        )
        return {r[0]: int(r[1]) for r in rows}

    def request_check(self, chat: TgChat) -> None:
        self.require_admin()
        chat.check_requested = True

    def request_invite(self, chat: TgChat) -> None:
        if not self.may_post(chat):
            raise PermissionDenied(f"{RESOURCE}.update")
        if chat.kind == ChatKind.CHANNEL.value and not self.is_admin:
            raise PermissionDenied(f"{RESOURCE}.admin")
        chat.invite_requested = True
        self._audit("telegram_invite_requested", "tg_chat", chat.id)

    def _audit(
        self,
        action: str,
        entity_type: str,
        entity_id: str,
        *,
        changes: dict[str, Any] | None = None,
        summary: str | None = None,
    ) -> None:
        """An entry of the change log: no text of a message, no chat id, no phone."""
        record(
            self.session,
            action,
            entity_type,
            entity_id,
            changes=changes,
            summary=summary,
            club_id=self.club_id,
        )

    def _audit_chat(self, action: str, chat: TgChat) -> None:
        record(
            self.session,
            action,
            "tg_chat",
            chat.id,
            summary=f"kind={chat.kind} chat={chat_hash(chat.chat_id)}",
            club_id=self.club_id,
        )

    def club_users(self) -> list[User]:
        stmt = (
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.club_id,
                UserClub.role.in_(STAFF_ROLES),
                User.is_active.is_(True),
                visible_users(self.ctx.actor),
            )
            .order_by(User.display_name)
        )
        return list(self.session.scalars(stmt))

    def user_names(self, ids: Iterable[str | None]) -> dict[str, str]:
        wanted = {i for i in ids if i}
        if not wanted:
            return {}
        rows = self.session.execute(select(User.id, User.display_name).where(User.id.in_(wanted)))
        return {r[0]: r[1] for r in rows}

    # ---- teams, tournaments (optional modules) ----------------------------------------

    def team_service(self) -> Any | None:
        if not self._module_on("teams"):
            return None
        from app.modules.teams.service import TEAM, TeamService

        if not self.perms.can(f"{TEAM}.read"):
            return None
        return TeamService(self.session, self.ctx, self.perms, self.t)

    def teams(self) -> list[Any]:
        svc = self.team_service()
        return svc.find() if svc is not None else []

    def tournaments(self) -> list[Any]:
        if not self._module_on("competitions") or not self.perms.can("tournament.read"):
            return []
        from app.modules.competitions.models import Tournament

        stmt = (
            select(Tournament)
            .where(Tournament.club_id == self.club_id, Tournament.deleted_at.is_(None))
            .order_by(Tournament.starts_on.desc())
            .limit(50)
        )
        return list(self.session.scalars(stmt))

    # ---- consent ----------------------------------------------------------------------

    @staticmethod
    def has_consent(athlete: Athlete) -> bool:
        """Consent to publish an athlete's name, photo or results: the consent recorded
        on the athlete (``consent_given``; for a minor it is the guardian's consent)."""
        return bool(athlete.consent_given)

    def can_see_athletes(self) -> bool:
        return self.perms.can(f"{CORE}.read")

    def consented_athletes(self, q: str = "") -> list[Athlete]:
        if not self.can_see_athletes():
            return []
        repo = AthleteRepository(self.session, self.ctx)
        stmt = repo.query().where(Athlete.consent_given.is_(True), Athlete.photo_key.is_not(None))
        if q:
            stmt = stmt.where(search(q))
        rows = self.session.scalars(stmt.order_by(Athlete.sort_name).limit(100))
        return cast(list[Athlete], list(rows))

    # ---- templates --------------------------------------------------------------------

    def template_text(self, key: str) -> str:
        row = self.session.scalar(
            select(TgTemplate).where(TgTemplate.club_id == self.club_id, TgTemplate.key == key)
        )
        return (
            row.text
            if row is not None and row.text.strip()
            else self.t.gettext(f"telegram_hub.tpl.{key}.text")
        )

    def save_template(self, key: str, text: str) -> None:
        self.require_admin()
        if key not in TEMPLATES:
            raise NotFound(f"Template {key}")
        row = self.session.scalar(
            select(TgTemplate).where(TgTemplate.club_id == self.club_id, TgTemplate.key == key)
        )
        if row is None:
            row = TgTemplate(club_id=self.club_id, key=key)
            self.session.add(row)
        row.text = _text(text, TEXT_MAX)

    def fill(self, key: str, raw: Mapping[str, Any]) -> Filled:
        """Render a template with the values of the form (all escaped for HTML)."""
        if key not in TEMPLATES:
            raise ValidationFailed({"template": "telegram_hub.error.template"})
        values: dict[str, str] = {
            k: esc(_text(raw.get(k), 300))
            for k in ("date", "time", "new_date", "new_time", "place", "note")
        }
        excluded: list[str] = []
        if key in ("competition", "results"):
            tour = self._tournament(_text(raw.get("tournament_id"), 26))
            values.update(
                name=esc(tour.name),
                dates=esc(_period(tour.starts_on, tour.ends_on)),
                place=values["place"] or esc(tour.location or ""),
                deadline=esc(tour.registration_deadline.strftime("%d.%m.%Y"))
                if tour.registration_deadline
                else "",
                url=esc(tour.url or ""),
            )
            if key == "results":
                values["results"], excluded = self._results_lines(tour.id)
        if key == "departure":
            values["team"], values["legs"], excluded = self._departure(
                _text(raw.get("team_id"), 26)
            )
        text = _Format(values).render(self.template_text(key))
        return Filled(text=re.sub(r"\n{3,}", "\n\n", text).strip(), excluded=excluded)

    def _tournament(self, tournament_id: str) -> Any:
        for t in self.tournaments():
            if t.id == tournament_id:
                return t
        raise ValidationFailed({"tournament_id": "telegram_hub.error.tournament"})

    def _results_lines(self, tournament_id: str) -> tuple[str, list[str]]:
        from app.modules.competitions.models import Result

        if not self.perms.can("athlete.results.read"):
            raise PermissionDenied("athlete.results.read")
        visible = AthleteRepository(self.session, self.ctx).query().with_only_columns(Athlete.id)
        rows = self.session.execute(
            select(Result, Athlete)
            .join(Athlete, Athlete.id == Result.athlete_id)
            .where(
                Result.club_id == self.club_id,
                Result.deleted_at.is_(None),
                Result.tournament_id == tournament_id,
                Result.athlete_id.in_(visible),
            )
            .order_by(Result.place == 0, Result.place, Athlete.sort_name)
        ).all()
        lines: list[str] = []
        excluded: list[str] = []
        for result, athlete in rows:
            if not self.has_consent(athlete):
                excluded.append(athlete.short_name)
                continue
            medal = MEDALS.get(result.place, "•")
            extra = " · ".join(x for x in (result.weight_class, result.age_category) if x)
            line = f"{medal} {esc(athlete.short_name)}" + (f" ({esc(extra)})" if extra else "")
            lines.append(line)
        return "\n".join(lines), excluded

    def _departure(self, team_id: str) -> tuple[str, str, list[str]]:
        svc = self.team_service()
        if svc is None:
            raise ValidationFailed({"team_id": "telegram_hub.error.team"})
        try:
            team = svc.get(team_id)
        except NotFound:
            raise ValidationFailed({"team_id": "telegram_hub.error.team"}) from None
        roster = svc.roster(team)
        consent = {r.name for r in roster.rows if self.has_consent(r.athlete)}
        excluded = sorted({r.name for r in roster.rows} - consent)
        lines: list[str] = []
        for row in svc.leg_view(team, roster):
            leg = row["leg"]
            who = [w for w in row["who"] if w in consent or w not in {r.name for r in roster.rows}]
            parts = [
                f"<b>{esc(row['when'])}</b>" if row["when"] else "",
                esc(row["kind"]),
                esc(leg.title or ""),
                esc(leg.place or ""),
                esc(row["transport"]),
            ]
            line = " — ".join(p for p in parts if p)
            if who and not row["everyone"]:
                line += f" ({esc(', '.join(who))})"
            lines.append(line)
        head = esc(team.name) + (
            f", {esc(_period(team.starts_on, team.ends_on))}" if team.starts_on else ""
        )
        return head, "\n".join(lines), excluded

    def roster_text(self, team_id: str) -> Filled:
        """Team roster for its group: names of athletes with consent only."""
        svc = self.team_service()
        if svc is None:
            raise NotFound(f"Team {team_id}")
        team = svc.get(team_id)
        roster = svc.roster(team)
        lines = [f"<b>{esc(team.name)}</b>"]
        if team.starts_on:
            lines.append(esc(_period(team.starts_on, team.ends_on)))
        excluded: list[str] = []
        n = 0
        for row in roster.rows:
            if not self.has_consent(row.athlete):
                excluded.append(row.name)
                continue
            n += 1
            extra = row.cells.get("weight_class")
            lines.append(f"{n}. {esc(row.name)}" + (f" ({esc(extra)})" if extra else ""))
        return Filled("\n".join(lines), excluded)

    # ---- posts ------------------------------------------------------------------------

    def posts(self, chat: TgChat | None = None, limit: int = 100) -> list[TgPost]:
        stmt = select(TgPost).where(TgPost.club_id == self.club_id)
        if chat is not None:
            stmt = stmt.where(TgPost.chat_ref_id == chat.id)
        elif not self.is_admin:
            allowed = [c.id for c in self.chats()]
            stmt = stmt.where(TgPost.chat_ref_id.in_(allowed)) if allowed else stmt.where(false())
        return list(self.session.scalars(stmt.order_by(TgPost.created_at.desc()).limit(limit)))

    def post(self, post_id: str) -> TgPost:
        post = self.session.scalar(
            select(TgPost).where(TgPost.id == post_id, TgPost.club_id == self.club_id)
        )
        if post is None:
            raise NotFound(f"Post {post_id}")
        chat = self.session.get(TgChat, post.chat_ref_id)
        if chat is None or (not self.is_admin and not self.may_post(chat)):
            raise NotFound(f"Post {post_id}")
        return post

    def create_post(
        self,
        chat: TgChat,
        raw: Mapping[str, Any],
        storage: Storage,
        upload: Upload | None = None,
    ) -> TgPost:
        if not self.may_post(chat):
            raise PermissionDenied(f"{RESOURCE}.update")
        if not chat.can_post and chat.checked_at is not None:
            raise ValidationFailed({"chat": "telegram_hub.error.cannot_post"})
        errors: dict[str, str] = {}
        text = clean_html(_text(raw.get("text"), TEXT_MAX + 500))
        athlete_id = _text(raw.get("athlete_photo"), 26)
        media = upload is not None or bool(athlete_id)
        limit = CAPTION_MAX if media else TEXT_MAX
        if not plain(text).strip() and not media:
            errors["text"] = "telegram_hub.error.text_required"
        elif len(text) > limit:
            errors["text"] = "telegram_hub.error.text_long"
        scheduled = self._schedule(raw.get("scheduled_at"), errors)
        req: TgRequest | None = None
        request_id = _text(raw.get("request_id"), 26)
        if request_id:
            req = self.request(request_id)
            if req.chat_ref_id != chat.id:
                raise NotFound(f"Telegram request {request_id}")
        post = TgPost(
            club_id=self.club_id,
            chat_ref_id=chat.id,
            author_user_id=self.me,
            template=_text(raw.get("template"), 32) or None,
            text=text,
            silent=_bool(raw.get("silent")),
            pin=_bool(raw.get("pin")),
            excluded=min(max(int(str(raw.get("excluded") or 0) or 0), 0), 1000),
            reply_to_message_id=req.tg_message_id if req is not None else None,
        )
        if upload is not None:
            self._attach_upload(post, upload, errors)
        elif athlete_id:
            self._attach_athlete_photo(post, athlete_id, errors)
        if errors:
            raise ValidationFailed(errors)
        if post.media_key is not None and upload is not None:
            put_for_row(self.session, storage, post.media_key, upload.data)
        post.status = PostStatus.SCHEDULED.value if scheduled else PostStatus.QUEUED.value
        post.scheduled_at = scheduled
        post.next_attempt_at = scheduled or utcnow()
        self.session.add(post)
        self.session.flush()
        if req is not None:
            req.status = RequestStatus.ANSWERED.value
            req.answered_by = self.me
            req.answered_at = utcnow()
            req.post_id = post.id
        record(
            self.session,
            "telegram_post_created",
            "tg_post",
            post.id,
            summary=(
                f"chat={chat_hash(chat.chat_id)} chars={len(plain(text))} "
                f"media={post.media_kind or '-'} scheduled={'yes' if scheduled else 'no'}"
            ),
            club_id=self.club_id,
        )
        return post

    def _schedule(self, raw: Any, errors: dict[str, str]) -> datetime | None:
        value = _text(raw, 20)
        if not value:
            return None
        try:
            # The time is the club's wall clock. An hour the clocks skip in spring
            # counts as the hour after it. Of an hour they repeat in autumn it is the
            # first one, unless that one is over and the second is still to come: a
            # time typed inside the repeated hour means the one that is ahead.
            zone = club_timezone(self.session, self.ctx.club_id)
            local = datetime.fromisoformat(value[:16]).replace(tzinfo=zone)
        except ValueError:
            errors["scheduled_at"] = "telegram_hub.error.when"
            return None
        soon = utcnow() + timedelta(seconds=30)
        when = local.astimezone(UTC)
        if when <= soon:
            when = local.replace(fold=1).astimezone(UTC)  # the same moment on other nights
        if when <= soon:
            return None  # "now" or in the past: send at once
        if when > utcnow() + timedelta(days=365):
            errors["scheduled_at"] = "telegram_hub.error.when"
        return when

    def _attach_upload(self, post: TgPost, upload: Upload, errors: dict[str, str]) -> None:
        max_bytes = hub_settings().max_upload_mb * 1024 * 1024
        if not upload.data:
            errors["file"] = "telegram_hub.error.file_empty"
            return
        if len(upload.data) > max_bytes:
            errors["file"] = "telegram_hub.error.file_large"
            return
        name = clean_name(upload.filename)
        is_photo = upload.content_type in PHOTO_TYPES and len(upload.data) <= 10 * 1024 * 1024
        ext = PHOTO_TYPES.get(upload.content_type) or storage_ext(name)
        post.media_kind = "photo" if is_photo else "document"
        post.media_name = name
        post.media_key = new_key(self.club_id, "telegram", ext)

    def _attach_athlete_photo(self, post: TgPost, athlete_id: str, errors: dict[str, str]) -> None:
        athlete: Athlete | None = None
        if self.can_see_athletes():
            athlete = self.session.scalar(  # type: ignore[assignment]
                AthleteRepository(self.session, self.ctx).query().where(Athlete.id == athlete_id)
            )
        if athlete is None or not athlete.photo_key:
            errors["athlete_photo"] = "telegram_hub.error.photo"
            return
        if not self.has_consent(athlete):
            errors["athlete_photo"] = "telegram_hub.error.no_consent"
            return
        post.media_kind = "photo"
        post.media_key = athlete.photo_key  # the athlete's own file: never deleted by the hub
        post.media_name = "photo.jpg"

    def edit_post(self, post: TgPost, raw: Mapping[str, Any]) -> TgPost:
        chat = self.chat(post.chat_ref_id)
        if not self.may_post(chat) or not (self.is_admin or post.author_user_id == self.me):
            raise PermissionDenied(f"{RESOURCE}.update")
        text = clean_html(_text(raw.get("text"), TEXT_MAX + 500))
        limit = CAPTION_MAX if post.media_kind else TEXT_MAX
        if not plain(text).strip() and not post.media_kind:
            raise ValidationFailed({"text": "telegram_hub.error.text_required"})
        if len(text) > limit:
            raise ValidationFailed({"text": "telegram_hub.error.text_long"})
        post.text = text
        if post.status == PostStatus.SENT.value:
            post.pending_action = PendingAction.EDIT.value
            post.next_attempt_at = utcnow()
            post.attempts = 0
        elif post.status not in (
            PostStatus.SCHEDULED.value,
            PostStatus.QUEUED.value,
            PostStatus.FAILED.value,
        ):
            raise ValidationFailed({"text": "telegram_hub.error.not_editable"})
        record(
            self.session,
            "telegram_post_edited",
            "tg_post",
            post.id,
            summary=f"chat={chat_hash(chat.chat_id)} chars={len(plain(text))}",
            club_id=self.club_id,
        )
        return post

    def delete_post(self, post: TgPost) -> TgPost:
        self.perms.require(f"{RESOURCE}.delete")  # admin-only action: coaches never delete
        chat = self.session.get(TgChat, post.chat_ref_id)
        if post.status == PostStatus.SENT.value and post.message_id is not None:
            post.pending_action = PendingAction.DELETE.value
            post.next_attempt_at = utcnow()
            post.attempts = 0
        elif post.status in (
            PostStatus.SCHEDULED.value,
            PostStatus.QUEUED.value,
            PostStatus.FAILED.value,
            PostStatus.ERROR.value,
        ):
            post.status = PostStatus.CANCELLED.value
        record(
            self.session,
            "telegram_post_deleted",
            "tg_post",
            post.id,
            summary=f"chat={chat_hash(chat.chat_id) if chat else '-'}",
            club_id=self.club_id,
        )
        return post

    def retry_post(self, post: TgPost) -> None:
        self.chat(post.chat_ref_id)
        if not self.can_write:
            raise PermissionDenied(f"{RESOURCE}.update")
        if post.status in (PostStatus.FAILED.value, PostStatus.ERROR.value):
            post.status = PostStatus.QUEUED.value
            post.attempts = 0
            post.next_attempt_at = utcnow()
            self._audit("telegram_post_retried", "tg_post", post.id)

    # ---- conversations ----------------------------------------------------------------

    def found(self, q: str = "", *, unread: bool = False, unlinked: bool = False) -> list[str]:
        """The conversations of the viewer that answer the search, the latest first: by
        the name, the nickname, the person they are linked with and the last message."""
        stmt = (
            select(TgConversation.id)
            .where(TgConversation.club_id == self.club_id, self._conversation_scope())
            .order_by(TgConversation.last_message_at.desc().nulls_last(), TgConversation.id)
        )
        if unread:
            stmt = stmt.where(TgConversation.unread > 0)
        if unlinked:
            stmt = stmt.where(TgConversation.entity_type.is_(None))
        if not q.strip():
            return list(self.session.scalars(stmt))
        terms = words(q)
        if not terms:
            return []
        rows = self.session.execute(
            stmt.add_columns(
                TgConversation.name,
                TgConversation.username,
                TgConversation.last_text,
                TgConversation.entity_type,
                TgConversation.entity_id,
            )
        ).all()
        labels = self.labels(rows)
        return [
            r.id
            for r in rows
            if matches(terms, r.name, r.username, r.last_text, labels.get(r.id, ""))
        ]

    def conversations(self, ids: Sequence[str]) -> list[TgConversation]:
        """These conversations of ``found``, in the same order."""
        rows: dict[str, TgConversation] = {}
        for i in range(0, len(ids), CHUNK):
            stmt = select(TgConversation).where(
                TgConversation.club_id == self.club_id, TgConversation.id.in_(ids[i : i + CHUNK])
            )
            rows |= {c.id: c for c in self.session.scalars(stmt)}
        return [rows[i] for i in ids if i in rows]

    def unread_total(self) -> int:
        return int(
            self.session.scalar(
                select(func.coalesce(func.sum(TgConversation.unread), 0)).where(
                    TgConversation.club_id == self.club_id, self._conversation_scope()
                )
            )
            or 0
        )

    def conversation(self, conv_id: str) -> TgConversation:
        conv = self.session.scalar(
            select(TgConversation).where(
                TgConversation.id == conv_id,
                TgConversation.club_id == self.club_id,
                self._conversation_scope(),
            )
        )
        if conv is None:
            raise NotFound(f"Conversation {conv_id}")
        return conv

    def messages(self, conv: TgConversation, limit: int = 200) -> list[TgMessage]:
        rows = self.session.scalars(
            select(TgMessage)
            .where(TgMessage.conversation_id == conv.id)
            .order_by(TgMessage.created_at.desc())
            .limit(limit)
        )
        return list(reversed(list(rows)))

    def mark_read(self, conv: TgConversation) -> None:
        """The number of unread messages is one for everybody who answers people. Whoever
        only reads leaves it as it is: the messages still wait for an answer."""
        if self.can_write:
            conv.unread = 0

    def reply(self, conv: TgConversation, raw: Mapping[str, Any]) -> TgMessage:
        self.require_write()
        text = clean_html(_text(raw.get("text"), TEXT_MAX + 500))
        if not plain(text).strip():
            raise ValidationFailed({"text": "telegram_hub.error.text_required"})
        if len(text) > TEXT_MAX:
            raise ValidationFailed({"text": "telegram_hub.error.text_long"})
        now = utcnow()
        msg = TgMessage(
            club_id=self.club_id,
            conversation_id=conv.id,
            direction=Direction.OUT.value,
            created_at=now,
            author_user_id=self.me,
            sender_name=self.ctx.actor.display_name or "",
            text=text,
            status=PostStatus.QUEUED.value,
            next_attempt_at=now,
        )
        self.session.add(msg)
        conv.last_message_at = now
        conv.last_text = plain(text)[:200]
        conv.unread = 0
        self.session.flush()
        self._audit(
            "telegram_reply_sent", "tg_conversation", conv.id, summary=f"chars={len(plain(text))}"
        )
        return msg

    def retry_message(self, msg: TgMessage) -> None:
        self.require_write()
        if msg.conversation_id is None:
            raise NotFound(f"Message {msg.id}")
        self.conversation(msg.conversation_id)
        if msg.status in (PostStatus.FAILED.value, PostStatus.ERROR.value):
            msg.status = PostStatus.QUEUED.value
            msg.attempts = 0
            msg.next_attempt_at = utcnow()
            self._audit("telegram_reply_retried", "tg_conversation", msg.conversation_id)

    def message(self, message_id: str) -> TgMessage:
        msg = self.session.scalar(
            select(TgMessage).where(TgMessage.id == message_id, TgMessage.club_id == self.club_id)
        )
        if msg is None:
            raise NotFound(f"Message {message_id}")
        if msg.conversation_id is not None:
            self.conversation(msg.conversation_id)
        elif msg.chat_ref_id is not None:
            self.chat(msg.chat_ref_id)
        return msg

    # ---- links to people ----------------------------------------------------------------

    def labels(self, convs: Sequence[Any]) -> dict[str, str]:
        return {i: target.label for i, target in self.targets(convs).items()}

    def link_target(self, conv: TgConversation) -> LinkTarget | None:
        return self.targets([conv]).get(conv.id)

    def targets(self, convs: Sequence[Any]) -> dict[str, LinkTarget]:
        """Who the conversations are linked with, of those the viewer may see, by the id
        of the conversation. ``convs``: records, or rows with ``id``, ``entity_type`` and
        ``entity_id``. One query per kind of person, however many conversations."""
        wanted: dict[str, set[str]] = {}
        for c in convs:
            if c.entity_type and c.entity_id:
                wanted.setdefault(c.entity_type, set()).add(c.entity_id)
        people = wanted.get(EntityType.ATHLETE.value, set()) | wanted.get(
            EntityType.GUARDIAN.value, set()
        )
        athletes = self._names(Athlete, people & self.visible_athlete_ids()) if people else {}
        helpers: dict[str, tuple[str, str]] = {}
        if contacts := wanted.get(EntityType.HELPER.value):
            from app.modules.helpers.models import Helper

            helpers = self._names(Helper, contacts & self.visible_helper_ids())
        users = self.user_names(wanted.get(EntityType.USER.value, ())) if self.is_admin else {}

        out: dict[str, LinkTarget] = {}
        for c in convs:
            et, eid = c.entity_type, c.entity_id
            if et in (EntityType.ATHLETE.value, EntityType.GUARDIAN.value) and eid in athletes:
                first, last = athletes[eid]
                label = f"{last} {first}"
                if et == EntityType.GUARDIAN.value:
                    label = self.t.gettext("telegram_hub.link.guardian_of", name=label)
                out[c.id] = LinkTarget(et, eid, label, f"/athletes/{eid}")
            elif et == EntityType.HELPER.value and eid in helpers:
                name = " ".join(x for x in helpers[eid] if x)
                out[c.id] = LinkTarget(et, eid, name, f"/helpers/{eid}")
            elif et == EntityType.USER.value and eid and self.is_admin:
                out[c.id] = LinkTarget(et, eid, users.get(eid, "?"), None)
        return out

    def _names(self, model: Any, ids: Iterable[str]) -> dict[str, tuple[str, str]]:
        """The first and the last name of these people, by id."""
        wanted = sorted(ids)
        out: dict[str, tuple[str, str]] = {}
        for i in range(0, len(wanted), CHUNK):
            stmt = select(model.id, model.first_name, model.last_name).where(
                model.id.in_(wanted[i : i + CHUNK])
            )
            out |= {r[0]: (r[1], r[2]) for r in self.session.execute(stmt)}
        return out

    def link(self, conv: TgConversation, raw: Mapping[str, Any]) -> TgConversation:
        self.require_write()
        et = _text(raw.get("entity_type"), 16)
        eid = _text(raw.get("entity_id"), 26)
        if et in (EntityType.ATHLETE.value, EntityType.GUARDIAN.value):
            ok = eid in self.visible_athlete_ids()
        elif et == EntityType.HELPER.value:
            ok = eid in self.visible_helper_ids()
        elif et == EntityType.USER.value:
            ok = self.is_admin and eid in {u.id for u in self.club_users()}
        else:
            ok = False
        if not ok:
            raise ValidationFailed({"entity_id": "telegram_hub.error.person"})
        conv.entity_type, conv.entity_id = et, eid
        conv.link_source = LinkSource.MANUAL.value
        conv.linked_by = self.me
        record(
            self.session,
            "telegram_conversation_linked",
            "tg_conversation",
            conv.id,
            summary=f"entity={et} source=manual",
            club_id=self.club_id,
        )
        return conv

    def unlink(self, conv: TgConversation) -> None:
        self.require_write()
        record(
            self.session,
            "telegram_conversation_unlinked",
            "tg_conversation",
            conv.id,
            summary=f"entity={conv.entity_type or '-'}",
            club_id=self.club_id,
        )
        conv.entity_type = conv.entity_id = conv.link_source = None

    def person_options(self, q: str) -> list[dict[str, str]]:
        """Athletes and helpers the actor may link to (search, at most 20)."""
        needle = q.strip().casefold()
        out: list[dict[str, str]] = []
        if self.visible_athlete_ids() and needle:
            stmt = (
                AthleteRepository(self.session, self.ctx)
                .query()
                .where(search(q))
                .order_by(Athlete.sort_name)
                .limit(10)
            )
            for a in cast(list[Athlete], list(self.session.scalars(stmt))):
                out.append({"type": "athlete", "id": a.id, "label": a.short_name})
                out.append(
                    {
                        "type": "guardian",
                        "id": a.id,
                        "label": self.t.gettext("telegram_hub.link.guardian_of", name=a.short_name),
                    }
                )
        svc = self.helper_service()
        if svc is not None and needle:
            for h in self.session.scalars(svc.query()):
                name = " ".join(x for x in (h.first_name, h.last_name) if x)
                if needle in name.casefold():
                    out.append({"type": "helper", "id": h.id, "label": name})
                if len(out) >= 20:
                    break
        return out[:20]

    def link_code(self, entity_type: str, entity_id: str) -> TgLinkCode:
        """A code the person sends to the bot (``/start CODE``) to link their chat."""
        self.require_write()
        if entity_type in (EntityType.ATHLETE.value, EntityType.GUARDIAN.value):
            ok = entity_id in self.visible_athlete_ids()
        elif entity_type == EntityType.HELPER.value:
            ok = entity_id in self.visible_helper_ids()
        else:
            ok = False
        if not ok:
            raise NotFound(f"{entity_type} {entity_id}")
        code = "T" + secrets.token_hex(4).upper()
        row = TgLinkCode(
            club_id=self.club_id,
            code=code,
            entity_type=entity_type,
            entity_id=entity_id,
            created_by=self.me,
            expires_at=utcnow() + timedelta(hours=hub_settings().link_code_hours),
        )
        self.session.add(row)
        self.session.flush()
        about = "helper" if entity_type == EntityType.HELPER.value else "athlete"
        self._audit("telegram_link_code_created", about, entity_id)
        return row

    def conversations_for_athlete(self, athlete_id: str) -> list[TgConversation]:
        if athlete_id not in self.visible_athlete_ids():
            return []
        return list(
            self.session.scalars(
                select(TgConversation).where(
                    TgConversation.club_id == self.club_id,
                    TgConversation.entity_type.in_(
                        (EntityType.ATHLETE.value, EntityType.GUARDIAN.value)
                    ),
                    TgConversation.entity_id == athlete_id,
                )
            )
        )

    # ---- broadcasts -------------------------------------------------------------------

    def selection_options(self) -> dict[str, list[tuple[str, str]]]:
        out: dict[str, list[tuple[str, str]]] = {}
        if self.visible_athlete_ids():
            from app.modules.athletes.service import MemberClubService

            out["member_club"] = [
                (c.id, c.name) for c in MemberClubService(self.session, self.ctx).visible()
            ]
            out["discipline"] = [
                (d.id, d.name)
                for d in self.session.scalars(
                    select(Discipline)
                    .where(Discipline.club_id == self.club_id, Discipline.deleted_at.is_(None))
                    .order_by(Discipline.sort_order)
                )
            ]
            out["team"] = [(t.id, t.name) for t in self.teams()]
        svc = self.helper_service()
        if svc is not None:
            lists = [(self.me, self.t.gettext("telegram_hub.selection.my_helpers"))]
            lists += [(s.owner_user_id, s.owner_name) for s in svc.shared_with_me()]
            out["helpers"] = lists
        if self.is_admin:
            out["users"] = [("all", self.t.gettext("telegram_hub.selection.all_users"))]
        return out

    def preview(self, kind: str, ref: str) -> Preview:
        options = self.selection_options()
        if kind not in SELECTIONS or ref not in {i for i, _ in options.get(kind, [])}:
            raise ValidationFailed({"selection": "telegram_hub.error.selection"})
        label = dict(options[kind])[ref]
        if kind == "helpers":
            people, without = self._helper_people(ref)
        elif kind == "users":
            people, without = self._user_people()
        else:
            people, without = self._athlete_people(self._athletes_for(kind, ref))
        return Preview(len(people) + len(without), people, without, label)

    def _athletes_for(self, kind: str, ref: str) -> list[Athlete]:
        stmt = AthleteRepository(self.session, self.ctx).query().where(Athlete.status == "active")
        if kind == "member_club":
            stmt = stmt.where(Athlete.member_club_id == ref)
        elif kind == "discipline":
            stmt = stmt.where(
                Athlete.id.in_(
                    select(athlete_discipline.c.athlete_id).where(
                        athlete_discipline.c.discipline_id == ref
                    )
                )
            )
        elif kind == "team":
            svc = self.team_service()
            if svc is None:
                return []
            team = svc.get(ref)
            ids = [m.athlete_id for m in svc.member_rows(team)]
            stmt = AthleteRepository(self.session, self.ctx).query().where(Athlete.id.in_(ids))
        return cast(list[Athlete], list(self.session.scalars(stmt.order_by(Athlete.sort_name))))

    def _athlete_people(self, athletes: Sequence[Athlete]) -> tuple[list[Person], list[str]]:
        ids = [a.id for a in athletes]
        convs: dict[str, list[TgConversation]] = {}
        if ids:
            for c in self.session.scalars(
                select(TgConversation).where(
                    TgConversation.club_id == self.club_id,
                    TgConversation.entity_type.in_(
                        (EntityType.ATHLETE.value, EntityType.GUARDIAN.value)
                    ),
                    TgConversation.entity_id.in_(ids),
                    TgConversation.opted_out.is_(False),
                    TgConversation.blocked.is_(False),
                )
            ):
                convs.setdefault(c.entity_id or "", []).append(c)
        people: list[Person] = []
        without: list[str] = []
        for a in athletes:
            chats = convs.get(a.id, [])
            if not chats:
                without.append(a.short_name)
            for c in chats:
                name = a.short_name
                if c.entity_type == EntityType.GUARDIAN.value:
                    name = self.t.gettext("telegram_hub.link.guardian_of", name=a.short_name)
                people.append(Person(name, c.chat_id, conversation_id=c.id))
        return people, without

    def _helper_people(self, owner_id: str) -> tuple[list[Person], list[str]]:
        svc = self.helper_service()
        if svc is None:
            return [], []
        from app.modules.helpers.models import Helper

        helpers = list(self.session.scalars(svc.query().where(Helper.owner_user_id == owner_id)))
        convs = {
            c.entity_id: c
            for c in self.session.scalars(
                select(TgConversation).where(
                    TgConversation.club_id == self.club_id,
                    TgConversation.entity_type == EntityType.HELPER.value,
                    TgConversation.entity_id.in_([h.id for h in helpers] or [""]),
                    TgConversation.opted_out.is_(False),
                    TgConversation.blocked.is_(False),
                )
            )
        }
        people: list[Person] = []
        without: list[str] = []
        for h in helpers:
            name = " ".join(x for x in (h.first_name, h.last_name) if x)
            c = convs.get(h.id)
            if c is None:
                without.append(name)
            else:
                people.append(Person(name, c.chat_id, conversation_id=c.id))
        return people, without

    def _user_people(self) -> tuple[list[Person], list[str]]:
        prefs = {
            p.user_id: p
            for p in self.session.scalars(
                select(NotificationPref).where(NotificationPref.telegram_chat_id.is_not(None))
            )
        }
        people: list[Person] = []
        without: list[str] = []
        for u in self.club_users():
            p = prefs.get(u.id)
            # Opt-out: the user switched the Telegram channel off in notification settings.
            if p is None or Channel.TELEGRAM.value not in (p.channels or []):
                without.append(u.display_name)
            else:
                people.append(Person(u.display_name, p.telegram_chat_id, user_id=u.id))
        return people, without

    def create_broadcast(self, raw: Mapping[str, Any]) -> TgBroadcast:
        self.require_write()
        kind, ref = _text(raw.get("kind"), 16), _text(raw.get("ref"), 26)
        text = clean_html(_text(raw.get("text"), TEXT_MAX + 500))
        errors: dict[str, str] = {}
        if not plain(text).strip():
            errors["text"] = "telegram_hub.error.broadcast_text_required"
        elif len(text) > TEXT_MAX:
            errors["text"] = "telegram_hub.error.text_long"
        try:
            pv = self.preview(kind, ref)
        except ValidationFailed as e:
            errors.update(e.errors)
            pv = None
        if errors or pv is None:
            raise ValidationFailed(errors)
        if not pv.recipients:
            raise ValidationFailed({"selection": "telegram_hub.error.no_recipients"})
        b = TgBroadcast(
            club_id=self.club_id,
            author_user_id=self.me,
            text=text,
            selection={"kind": kind, "ref": ref, "label": pv.label},
            total=len(pv.recipients),
            without_telegram=len(pv.without),
        )
        self.session.add(b)
        self.session.flush()
        seen: set[str] = set()
        now = utcnow()
        for p in pv.recipients:
            if not p.chat_id or p.chat_id in seen:
                continue
            seen.add(p.chat_id)
            self.session.add(
                TgBroadcastRecipient(
                    club_id=self.club_id,
                    broadcast_id=b.id,
                    chat_id=p.chat_id,
                    conversation_id=p.conversation_id,
                    user_id=p.user_id,
                    name=p.name[:200],
                    next_attempt_at=now,
                )
            )
        b.total = len(seen)
        record(
            self.session,
            "telegram_broadcast_created",
            "tg_broadcast",
            b.id,
            summary=f"selection={kind} recipients={b.total} without={b.without_telegram}",
            club_id=self.club_id,
        )
        return b

    def broadcasts(self) -> list[TgBroadcast]:
        stmt = select(TgBroadcast).where(TgBroadcast.club_id == self.club_id)
        if not self.is_admin:
            stmt = stmt.where(TgBroadcast.author_user_id == self.me)
        return list(self.session.scalars(stmt.order_by(TgBroadcast.created_at.desc()).limit(100)))

    def broadcast(self, broadcast_id: str) -> TgBroadcast:
        b = self.session.scalar(
            select(TgBroadcast).where(
                TgBroadcast.id == broadcast_id, TgBroadcast.club_id == self.club_id
            )
        )
        if b is None or (not self.is_admin and b.author_user_id != self.ctx.actor.user_id):
            raise NotFound(f"Broadcast {broadcast_id}")
        return b

    def recipients(self, b: TgBroadcast) -> list[TgBroadcastRecipient]:
        """Per-recipient rows. A helpers list is private to its owner: for a broadcast to
        helpers only the author sees who received it; others (admins) see the counts."""
        if (b.selection or {}).get("kind") == "helpers" and b.author_user_id != self.me:
            return []
        return list(
            self.session.scalars(
                select(TgBroadcastRecipient)
                .where(TgBroadcastRecipient.broadcast_id == b.id)
                .order_by(TgBroadcastRecipient.name)
            )
        )

    def cancel_broadcast(self, b: TgBroadcast) -> None:
        self.require_write()
        if b.status in (BroadcastStatus.DONE.value, BroadcastStatus.CANCELLED.value):
            return
        for r in self.session.scalars(
            select(TgBroadcastRecipient).where(
                TgBroadcastRecipient.broadcast_id == b.id,
                TgBroadcastRecipient.status.in_(
                    (RecipientStatus.QUEUED.value, RecipientStatus.FAILED.value)
                ),
            )
        ):
            r.status = RecipientStatus.CANCELLED.value
        b.status = BroadcastStatus.CANCELLED.value
        b.finished_at = utcnow()
        self._audit("telegram_broadcast_cancelled", "tg_broadcast", b.id)

    # ---- settings -----------------------------------------------------------------------

    def set_unlinked_viewers(self, user_ids: Iterable[str]) -> None:
        self.require_admin()
        users = {u.id for u in self.club_users()}
        row = self.club_settings()
        hidden = kept_hidden(self.session, self.ctx.actor, row.unlinked_user_ids or [])
        row.unlinked_user_ids = [u for u in user_ids if u in users] + hidden


def _period(start: date | None, end: date | None) -> str:
    if start is None:
        return ""
    text = start.strftime("%d.%m.%Y")
    if end and end != start:
        text += " \u2013 " + end.strftime("%d.%m.%Y")
    return text


class _Format:
    """``{name}`` placeholders; unknown ones stay as they are, ``{{`` is a brace.
    Lines whose placeholders are all empty are dropped."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self.values = values

    def render(self, template: str) -> str:
        out: list[str] = []
        for line in template.splitlines():
            keys = re.findall(r"\{([a-z_]+)\}", line)
            if (
                keys
                and all(not self.values.get(k) for k in keys if k in self.values)
                and any(k in self.values for k in keys)
            ):
                continue
            out.append(
                re.sub(
                    r"\{([a-z_]+)\}",
                    lambda m: self.values.get(m.group(1), m.group(0)),
                    clean_html(line),
                )
            )
        return "\n".join(out)
