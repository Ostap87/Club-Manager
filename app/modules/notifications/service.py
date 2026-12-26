"""Services behind the notification pages and API: reminder rules, destinations, the
user's own preferences and inbox, and the admin delivery log."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, false, func, or_, select, true, update
from sqlalchemy.orm import Session

from app.core.auth.account_lock import hold_own_account, let_go
from app.core.auth.service import AuthService
from app.core.auth.sign_in_changes import note
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import read_once, utcnow
from app.core.errors import NeedsConfirmation, ValidationFailed
from app.core.filters import FilterBar
from app.core.models import STAFF_ROLES, User, UserClub, UserSession
from app.core.rbac.admin_rights import kept_hidden, visible_users
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.search import matches, words
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import shown
from app.modules.athletes.domain import normalize_email
from app.modules.athletes.models import Discipline, MemberClub
from app.modules.athletes.service import MemberClubService
from app.modules.notifications.cabinet import RULE_KINDS as CABINET_KINDS
from app.modules.notifications.codes import new_code
from app.modules.notifications.delivery import (
    Recipient,
    cancel_resets,
    coach_clubs,
    dedup_key,
    missed_debts,
    queue,
    retry_now,
    rule_owner_ok,
)
from app.modules.notifications.messages import render
from app.modules.notifications.models import (
    Channel,
    Delivery,
    DeliveryStatus,
    DestinationKind,
    Notification,
    NotificationDestination,
    NotificationPref,
    ReminderRule,
    RuleKind,
)
from app.modules.notifications.rules import (
    KIND_RESOURCES,
    KIND_UI,
    KINDS,
    MAX_DAYS,
    PROGRAM_TROUBLE,
)

NOTIFICATION = "notification"
CHANNELS = tuple(c.value for c in Channel)
LINK_CODE_TTL = timedelta(minutes=15)
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CHAT = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$")
MAX_RECIPIENTS = 50


def _text(raw: Any, limit: int) -> str | None:
    value = " ".join(str(raw or "").split())
    return value[:limit] or None


def _list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = re.split(r"[\s,;]+", raw)
    return [str(v).strip() for v in raw if str(v).strip()]


# ---- reminder rules ---------------------------------------------------------------------


class MissedDebts(NeedsConfirmation):
    """A rule about debts is being switched on together with the missed ones: the person
    sees how many people would hear at once, and confirms that number (without the accounts
    he may not see: at least so many)."""

    def __init__(self, people: int, reminders: int) -> None:
        super().__init__(
            "missed_debts",
            {"people": people, "reminders": reminders},
            token=f"{people}-{reminders}",
            template="",
            errors={"include_missed": "notifications.error.missed"},
        )


def _reminds_of_debts(kind: str, enabled: bool) -> bool:
    return enabled and kind == RuleKind.MEMBERSHIP_DEBT


class RuleRepository(TenantRepository[ReminderRule]):
    model = ReminderRule


class RuleService:
    """Admins manage every rule; a coach with ``notification`` write manages rules of
    his own member clubs only, choosing among recipients he may see. Only admins
    delete (soft) and restore."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.repo = RuleRepository(session, ctx)

    @property
    def is_admin(self) -> bool:
        return self.ctx.actor.is_admin

    def my_clubs(self) -> set[str]:
        if self.is_admin:
            return {c.id for c in MemberClubService(self.session, self.ctx).list()}
        return set(coach_clubs(self.session, self.ctx.actor.user_id or ""))

    def _scope(self, stmt: Any) -> Any:
        if self.is_admin:
            return stmt
        return stmt.where(ReminderRule.member_club_id.in_(self.my_clubs() or {""}))

    def list(self, *, include_deleted: bool = False) -> Sequence[ReminderRule]:
        self.perms.require(f"{NOTIFICATION}.read")
        stmt = self._scope(self.repo.query(include_deleted=include_deleted))
        return self.repo.list(stmt.order_by(ReminderRule.kind, ReminderRule.name))

    def get(self, id_: str, *, include_deleted: bool = False) -> ReminderRule:
        self.perms.require(f"{NOTIFICATION}.read")
        rule: ReminderRule | None = self.session.scalar(
            self._scope(self.repo.query(include_deleted=include_deleted)).where(
                ReminderRule.id == id_
            )
        )
        if rule is None:
            raise NotFound(id_)
        return rule

    @property
    def can_write(self) -> bool:
        return self.perms.decision(f"{NOTIFICATION}.create") == Decision.ALLOW

    def allowed_kinds(self) -> list[str]:
        """Kinds whose data the actor may read under the permission matrix and which are not
        hidden from this coach with their page."""
        return [
            k
            for k in KINDS
            if all(self.perms.can_read(r) for r in KIND_RESOURCES.get(k, ()))
            and (k not in KIND_UI or shown(self.session, self.ctx.actor, KIND_UI[k]))
        ]

    def silent(self, rules: Sequence[ReminderRule]) -> set[str]:
        """Ids of the enabled rules that send nothing: whoever saved them last may not see
        or send this any more (``delivery.rule_owner_ok``)."""
        return {
            r.id
            for r in rules
            if r.enabled and r.deleted_at is None and not rule_owner_ok(self.session, r)
        }

    # choices offered in the form (also the allowed values)
    def destinations(self) -> Sequence[NotificationDestination]:
        stmt = select(NotificationDestination).where(
            NotificationDestination.club_id == self.ctx.club_id,
            NotificationDestination.deleted_at.is_(None),
            NotificationDestination.is_active.is_(True),
        )
        if not self.is_admin:
            stmt = stmt.where(NotificationDestination.member_club_id.in_(self.my_clubs() or {""}))
        return self.session.scalars(stmt.order_by(NotificationDestination.name)).all()

    def users(self) -> Sequence[User]:
        return self.session.scalars(
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.ctx.club_id,
                UserClub.role.in_(STAFF_ROLES),
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                visible_users(self.ctx.actor),
            )
            .order_by(User.display_name)
        ).all()

    def clubs(self) -> Sequence[MemberClub]:
        return MemberClubService(self.session, self.ctx).visible()

    def disciplines(self) -> Sequence[Discipline]:
        return self.session.scalars(
            select(Discipline)
            .where(Discipline.club_id == self.ctx.club_id, Discipline.deleted_at.is_(None))
            .order_by(Discipline.sort_order, Discipline.name)
        ).all()

    def clean(self, raw: dict[str, Any], existing: ReminderRule | None = None) -> dict[str, Any]:
        errors: dict[str, str] = {}
        v: dict[str, Any] = {}

        def get(key: str, default: Any = None) -> Any:
            if key in raw:
                return raw[key]
            return getattr(existing, key) if existing is not None else default

        v["name"] = _text(get("name"), 120)
        if not v["name"]:
            errors["name"] = "notifications.error.required"
        kind = str(get("kind") or "")
        if kind not in KINDS:
            errors["kind"] = "notifications.error.choice"
        elif kind not in self.allowed_kinds():
            errors["kind"] = "notifications.error.kind_forbidden"
        v["kind"] = kind
        try:
            days = int(str(get("days_before", 0) or 0))
            if not 0 <= days <= MAX_DAYS:
                raise ValueError
            v["days_before"] = days
        except ValueError:
            errors["days_before"] = "notifications.error.days"
        send_time = str(get("send_time") or "09:00").strip()
        if not _TIME.match(send_time):
            errors["send_time"] = "notifications.error.time"
        v["send_time"] = send_time
        enabled = get("enabled", True)
        v["enabled"] = enabled if isinstance(enabled, bool) else str(enabled) in ("1", "true", "on")

        club = str(get("member_club_id") or "").strip() or None
        allowed_clubs = self.my_clubs()
        # A rule keeps the member club it has while that club lies in the trash (the
        # rule is silent meanwhile, see .clubs): its other fields stay editable, and
        # saving the form does not quietly turn it into a rule for all clubs.
        kept = existing is not None and club == existing.member_club_id
        if club is not None and club not in allowed_clubs and not kept:
            errors["member_club_id"] = "notifications.error.choice"
        if club is None and not self.is_admin:
            errors["member_club_id"] = "notifications.error.coach_club"
        v["member_club_id"] = club
        disc = str(get("discipline_id") or "").strip() or None
        if disc is not None and disc not in {d.id for d in self.disciplines()}:
            errors["discipline_id"] = "notifications.error.choice"
        v["discipline_id"] = disc

        v["custom_text"] = _text(get("custom_text"), 500)
        try:
            raw_date = get("custom_date")
            v["custom_date"] = (
                raw_date
                if isinstance(raw_date, date) or raw_date is None
                else (date.fromisoformat(str(raw_date)) if str(raw_date).strip() else None)
            )
        except ValueError:
            errors["custom_date"] = "notifications.error.date"
            v["custom_date"] = None
        if kind == RuleKind.CUSTOM and not errors.get("custom_date"):
            if v["custom_date"] is None:
                errors["custom_date"] = "notifications.error.required"
            if not v["custom_text"]:
                errors["custom_text"] = "notifications.error.required"

        dest_ids = _list(get("destination_ids"))
        allowed_dest = {d.id for d in self.destinations()}
        if any(d not in allowed_dest for d in dest_ids):
            errors["destination_ids"] = "notifications.error.choice"
        v["destination_ids"] = list(dict.fromkeys(dest_ids))
        user_ids = _list(get("user_ids"))
        allowed_users = {u.id for u in self.users()}
        if any(u not in allowed_users for u in user_ids):
            errors["user_ids"] = "notifications.error.choice"
        if existing is not None:
            user_ids += kept_hidden(self.session, self.ctx.actor, existing.user_ids or [])
        v["user_ids"] = list(dict.fromkeys(user_ids))
        emails = []
        for e in _list(get("emails")):
            try:
                norm = normalize_email(e)
            except ValueError:
                errors["emails"] = "notifications.error.email"
                continue
            if norm and norm not in emails:
                emails.append(norm)
        v["emails"] = emails
        # Also the personal cabinets of the athletes (only kinds that concern an athlete).
        to_cabinets = get("to_cabinets", False)
        if not isinstance(to_cabinets, bool):
            to_cabinets = str(to_cabinets) in ("1", "true", "on")
        v["to_cabinets"] = to_cabinets and kind in CABINET_KINDS
        total = len(v["destination_ids"]) + len(v["user_ids"]) + len(emails)
        if total == 0 and not v["to_cabinets"]:
            errors["recipients"] = "notifications.error.no_recipients"
        elif total > MAX_RECIPIENTS:
            errors["recipients"] = "notifications.error.too_many"
        if errors:
            raise ValidationFailed(errors)
        return v

    def _first_day(
        self, raw: dict[str, Any], v: dict[str, Any], existing: ReminderRule | None = None
    ) -> dict[str, Any]:
        """``effective_from`` of a rule about debts that is being switched on by this change:
        today, or none when the person wants the missed debts too (``include_missed``) and
        has seen how many people would hear (``confirm``). Of the other changes only the
        number of days moves it, by as much: who was new stays new, who was missed, missed."""
        if not _reminds_of_debts(v["kind"], v["enabled"]):
            return {}
        if existing is not None and _reminds_of_debts(existing.kind, existing.enabled):
            if existing.effective_from is None:
                return {}
            moved = timedelta(days=v["days_before"] - existing.days_before)
            return {"effective_from": existing.effective_from + moved}
        wanted = raw.get("include_missed")
        if wanted is not True and str(wanted or "") not in ("1", "true", "on"):
            return {"effective_from": self.ctx.today()}
        draft = ReminderRule(
            **v,
            id=existing.id if existing is not None else "",
            club_id=self.ctx.club_id,
            updated_by=self.ctx.actor.user_id,
        )
        unseen = kept_hidden(self.session, self.ctx.actor, v["user_ids"])
        people, reminders = missed_debts(self.session, draft, self.ctx.today(), unseen)
        question = MissedDebts(people, reminders)
        if people and not question.accepts(raw.get("confirm") or ""):
            raise question
        return {"effective_from": None}

    def create(self, raw: dict[str, Any]) -> ReminderRule:
        self.perms.require(f"{NOTIFICATION}.create")
        values = self.clean(raw)
        rule = self.repo.add(ReminderRule(**values, **self._first_day(raw, values)))
        self.session.flush()
        return rule

    def update(self, rule: ReminderRule, raw: dict[str, Any]) -> ReminderRule:
        self.perms.require(f"{NOTIFICATION}.update")
        values = self.clean(raw, rule)
        for k, v in {**values, **self._first_day(raw, values, rule)}.items():
            if getattr(rule, k) != v:
                setattr(rule, k, v)
        self.session.flush()
        return rule

    def delete(self, rule: ReminderRule) -> None:
        self.repo.soft_delete(rule)

    def restore(self, rule: ReminderRule) -> None:
        if rule.deleted_at is not None and _reminds_of_debts(rule.kind, rule.enabled):
            rule.effective_from = self.ctx.today()  # it was silent: as if switched on
        self.repo.restore(rule)


# ---- destinations (admin) -----------------------------------------------------------------


class DestinationRepository(TenantRepository[NotificationDestination]):
    model = NotificationDestination


class DestinationService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        if not ctx.actor.is_admin:
            raise PermissionDenied("admin")
        self.session = session
        self.ctx = ctx
        self.repo = DestinationRepository(session, ctx)

    def list(self, *, include_deleted: bool = True) -> Sequence[NotificationDestination]:
        stmt = self.repo.query(include_deleted=include_deleted)
        return self.repo.list(stmt.order_by(NotificationDestination.name))

    def get(self, id_: str, *, include_deleted: bool = False) -> NotificationDestination:
        return self.repo.get(id_, include_deleted=include_deleted)

    def clean(
        self, raw: dict[str, Any], existing: NotificationDestination | None = None
    ) -> dict[str, Any]:
        errors: dict[str, str] = {}

        def get(key: str, default: Any = None) -> Any:
            if key in raw:
                return raw[key]
            return getattr(existing, key) if existing is not None else default

        v: dict[str, Any] = {"name": _text(get("name"), 120)}
        if not v["name"]:
            errors["name"] = "notifications.error.required"
        kind = str(get("kind") or "")
        if kind not in {k.value for k in DestinationKind}:
            errors["kind"] = "notifications.error.choice"
        v["kind"] = kind
        address = str(get("address") or "").strip()
        if kind == DestinationKind.EMAIL:
            try:
                address = normalize_email(address) or ""
            except ValueError:
                address = ""
            if not address:
                errors["address"] = "notifications.error.email"
        elif kind == DestinationKind.TELEGRAM and not _CHAT.match(address):
            errors["address"] = "notifications.error.chat_id"
        v["address"] = address
        club = str(get("member_club_id") or "").strip() or None
        # The member club it already has may lie in the trash (see RuleService.clean).
        kept = existing is not None and club == existing.member_club_id
        if club and not kept and MemberClubService(self.session, self.ctx).find(club) is None:
            errors["member_club_id"] = "notifications.error.choice"
        v["member_club_id"] = club
        active = get("is_active", True)
        v["is_active"] = active if isinstance(active, bool) else str(active) in ("1", "true", "on")
        if errors:
            raise ValidationFailed(errors)
        return v

    def create(self, raw: dict[str, Any]) -> NotificationDestination:
        d = self.repo.add(NotificationDestination(**self.clean(raw)))
        self.session.flush()
        return d

    def update(self, d: NotificationDestination, raw: dict[str, Any]) -> NotificationDestination:
        for k, v in self.clean(raw, d).items():
            if getattr(d, k) != v:
                setattr(d, k, v)
        self.session.flush()
        return d

    def delete(self, d: NotificationDestination) -> None:
        self.repo.soft_delete(d)

    def restore(self, d: NotificationDestination) -> None:
        self.repo.restore(d)

    def queue_test(self, d: NotificationDestination) -> Delivery | None:
        """Queue a test message (sent by the dispatch job, never inside the request)."""
        club = self.ctx.club_id
        rendered = render("test", sent_by=self.ctx.actor.display_name or "", name=d.name)
        channel = Channel.TELEGRAM if d.kind == DestinationKind.TELEGRAM else Channel.EMAIL
        return queue(
            self.session,
            club_id=club,
            kind="test",
            recipient=Recipient(channel, d.address, destination_id=d.id, broadcast=True),
            rendered=rendered,
            key=dedup_key("test", d.id, utcnow().isoformat()),
            # The person waits for it now; tomorrow only so that midnight does not stop it.
            last_day=self.ctx.today() + timedelta(days=1),
        )


# ---- the user's own preferences and inbox ---------------------------------------------------


class PrefService:
    """Every user manages only their own notification settings (audited field by field)."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        assert ctx.actor.user_id is not None
        self.user_id = ctx.actor.user_id

    def get(self) -> NotificationPref:
        pref = self.session.scalar(
            select(NotificationPref).where(NotificationPref.user_id == self.user_id)
        )
        if pref is None:
            pref = NotificationPref(
                user_id=self.user_id,
                club_id=self.ctx.club_id,
                kinds=list(KINDS),
                channels=[Channel.IN_APP.value],
            )
        return pref

    def save(self, raw: dict[str, Any]) -> NotificationPref:
        user = self.session.get(User, self.user_id)
        if user is not None:
            hold_own_account(self.session, user)
        pref = self.get()
        errors: dict[str, str] = {}
        kinds = [k for k in _list(raw.get("kinds", pref.kinds)) if k]
        if any(k not in KINDS for k in kinds):
            errors["kinds"] = "notifications.error.choice"
        channels = [c for c in _list(raw.get("channels", pref.channels)) if c]
        if any(c not in CHANNELS for c in channels):
            errors["channels"] = "notifications.error.choice"
        email_raw = raw.get("email", pref.email)
        try:
            email = normalize_email(str(email_raw or ""))
        except ValueError:
            errors["email"] = "notifications.error.email"
            email = None
        if Channel.EMAIL.value in channels and not email and "email" not in errors:
            errors["email"] = "notifications.error.email_needed"
        if Channel.TELEGRAM.value in channels and not pref.telegram_chat_id:
            errors["channels"] = "notifications.error.telegram_not_linked"
        if errors:
            let_go(self.session)
            raise ValidationFailed(errors)
        values = {
            "kinds": [k for k in KINDS if k in kinds],
            "channels": [c for c in CHANNELS if c in channels],
            "email": email,
        }
        for k, v in values.items():
            if getattr(pref, k) != v:
                setattr(pref, k, v)
        if pref not in self.session:
            self.session.add(pref)
        self.session.flush()
        return pref

    def start_link(
        self,
        current_password: str,
        *,
        settings: Settings,
        ip: str,
        session: UserSession,
        now: datetime | None = None,
    ) -> NotificationPref:
        """A one-time code for ``/start <code>`` in the bot (valid 15 minutes).

        The linked chat receives password reset links, so making a code needs the
        account's current password, like changing the address: a borrowed session must
        not add a way to take the account over. Wrong ones are counted and limited like
        there. An account without a password cannot link."""
        user = self.session.get(User, self.user_id)
        if user is None:
            raise ValidationFailed({"current_password": "auth.password.current_wrong"})
        problem = AuthService(self.session, settings).ask_password(
            user, current_password, ip, session
        )
        if problem:
            raise ValidationFailed({"current_password": problem})
        note(self.session, user, Channel.TELEGRAM.value)  # link_made: what the code did
        pref = self.get()
        pref.link_code = new_code()
        pref.link_code_expires_at = (now or utcnow()) + LINK_CODE_TTL
        if pref not in self.session:
            self.session.add(pref)
        self.session.flush()
        return pref

    def unlink(self) -> NotificationPref:
        user = self.session.get(User, self.user_id)
        if user is not None:
            hold_own_account(self.session, user)
        pref = self.get()
        if pref.telegram_chat_id:
            cancel_resets(self.session, self.user_id)
            if user is not None:
                note(self.session, user, Channel.TELEGRAM.value, pref.telegram_chat_id)
        pref.forget_telegram()
        if pref not in self.session:
            self.session.add(pref)
        self.session.flush()
        return pref


class InboxService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.user_id = ctx.actor.user_id or ""

    def _mine(self) -> Any:
        return select(Notification).where(
            Notification.user_id == self.user_id, Notification.club_id == self.ctx.club_id
        )

    def list(self, *, unread_only: bool = False, limit: int = 100) -> Sequence[Notification]:
        stmt = self._mine()
        if unread_only:
            stmt = stmt.where(Notification.read_at.is_(None))
        return self.session.scalars(
            stmt.order_by(Notification.created_at.desc()).limit(limit)
        ).all()

    def unread_count(self) -> int:
        """Read once a request: the bell of every page and a block of the home page."""
        key = ("notifications.unread", self.ctx.club_id, self.user_id)
        return read_once(self.session, key, self._count_unread)

    def _count_unread(self) -> int:
        return int(
            self.session.scalar(
                select(func.count(Notification.id)).where(
                    Notification.user_id == self.user_id,
                    Notification.club_id == self.ctx.club_id,
                    Notification.read_at.is_(None),
                )
            )
            or 0
        )

    def get(self, id_: str) -> Notification:
        n: Notification | None = self.session.scalar(self._mine().where(Notification.id == id_))
        if n is None:
            raise NotFound(id_)
        return n

    def mark_read(self, id_: str) -> Notification:
        n = self.get(id_)
        if n.read_at is None:
            n.read_at = utcnow()
        return n

    def mark_all_read(self) -> int:
        result = self.session.execute(
            update(Notification)
            .where(
                Notification.user_id == self.user_id,
                Notification.club_id == self.ctx.club_id,
                Notification.read_at.is_(None),
            )
            .values(read_at=utcnow())
        )
        return int(getattr(result, "rowcount", 0) or 0)


# ---- delivery log (admin) -----------------------------------------------------------------


def not_the_owners(actor: Actor) -> ColumnElement[bool]:
    """The notices about the program's own failures are the super-administrator's alone: the
    club's administrators see neither them nor the address they go to."""
    return true() if actor.is_superadmin else Delivery.kind != PROGRAM_TROUBLE


class DeliveryLog:
    STATUSES = tuple(s.value for s in DeliveryStatus)

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        if not ctx.actor.is_admin:
            raise PermissionDenied("admin")
        self.session = session
        self.ctx = ctx

    def _seen(self) -> ColumnElement[bool]:
        return and_(Delivery.club_id == self.ctx.club_id, not_the_owners(self.ctx.actor))

    def list(self, status: str = "", limit: int = 200) -> Sequence[Delivery]:
        stmt = select(Delivery).where(self._seen())
        if status in self.STATUSES:
            stmt = stmt.where(Delivery.status == status)
        return self.session.scalars(stmt.order_by(Delivery.created_at.desc()).limit(limit)).all()

    def found(self, bar: FilterBar) -> Select[tuple[Delivery]]:
        """The deliveries of the club that answer the filters, whatever their state."""
        stmt = select(Delivery).where(self._seen())
        if kind := bar.one("kind"):
            stmt = stmt.where(Delivery.kind == kind)
        if channel := bar.one("channel"):
            stmt = stmt.where(Delivery.channel == channel)
        return stmt.where(self._recipient(bar.q)) if bar.q else stmt

    def _recipient(self, q: str) -> ColumnElement[bool]:
        """The address or the chat, the person whose account it is, or the club's own
        recipient by its name. An account the viewer is not shown is not found by name."""
        terms = words(q)
        if not terms:
            return false()
        users = self.session.execute(
            select(User.id, User.display_name)
            .join(UserClub, UserClub.user_id == User.id)
            .where(UserClub.club_id == self.ctx.club_id, visible_users(self.ctx.actor))
        )
        places = self.session.execute(
            select(NotificationDestination.id, NotificationDestination.name).where(
                NotificationDestination.club_id == self.ctx.club_id
            )
        )
        return or_(
            and_(
                Delivery.channel != Channel.IN_APP.value,
                func.lower(Delivery.recipient).contains(q.lower(), autoescape=True),
            ),
            Delivery.recipient_user_id.in_([i for i, name in users if matches(terms, name)]),
            Delivery.destination_id.in_([i for i, name in places if matches(terms, name)]),
        )

    def page(
        self, stmt: Select[tuple[Delivery]], status: str, places: Sequence[int]
    ) -> Sequence[Delivery]:
        """The deliveries at these places of what was found, the latest first."""
        if not places:
            return []
        if status:
            stmt = stmt.where(Delivery.status == status)
        stmt = stmt.order_by(Delivery.created_at.desc(), Delivery.id.desc())
        return self.session.scalars(stmt.offset(places[0]).limit(len(places))).all()

    def names(self, rows: Sequence[Delivery]) -> dict[str, str]:
        """Whose accounts the deliveries go to, by the id of the delivery."""
        ids = {d.recipient_user_id for d in rows if d.recipient_user_id}
        if not ids:
            return {}
        names = {
            user_id: name
            for user_id, name in self.session.execute(
                select(User.id, User.display_name).where(
                    User.id.in_(ids), visible_users(self.ctx.actor)
                )
            )
        }
        return {d.id: names[d.recipient_user_id] for d in rows if d.recipient_user_id in names}

    def used(self, column: Any) -> Sequence[str]:
        """The values of a column the club's deliveries have: what there is to choose."""
        stmt = select(column).where(self._seen()).distinct()
        return sorted(self.session.scalars(stmt))

    def counts(self, stmt: Select[tuple[Delivery]] | None = None) -> dict[str, int]:
        """How many deliveries of every state: of the club, or of what was found."""
        if stmt is None:
            stmt = select(Delivery).where(self._seen())
        of_state = stmt.with_only_columns(Delivery.status, func.count(Delivery.id))
        rows = self.session.execute(of_state.group_by(Delivery.status))
        return {str(s): int(n) for s, n in rows}

    def get(self, id_: str) -> Delivery:
        d = self.session.scalar(select(Delivery).where(Delivery.id == id_, self._seen()))
        if d is None:
            raise NotFound(id_)
        return d

    def retry(self, id_: str) -> Delivery:
        d = self.get(id_)
        if d.status != DeliveryStatus.SENT.value:
            retry_now(d)
        return d


def unread_for(session: Session, ctx: ClubContext) -> int:
    """Unread in-app notifications of the current user (the top bar bell)."""
    return InboxService(session, ctx).unread_count()
