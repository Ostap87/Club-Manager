"""Broadcasts from the side of the one who writes them: drafts, the check, the
confirmation, the history.

Another module opens the window with people already chosen in one of three ways:

- a link ``/broadcasts/new?group=<id>`` (also ``tournament=<id>``, ``segment=<key>``);
- a form that posts ``athletes`` (ids, repeated) to ``/broadcasts/start``: the choice is
  kept in a draft, so no person's id is in an address, a browser's history or a log;
- :func:`start_draft` from its own code.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.clock import club_timezone
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import User
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.search import matches, words
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import AthleteRepository
from app.modules.broadcast import engine, sources, texts
from app.modules.broadcast.message_types import TEXT, MessageType, message_types
from app.modules.broadcast.models import (
    Audience,
    Broadcast,
    BroadcastRecipient,
    BroadcastStatus,
    RecipientStatus,
)
from app.modules.broadcast.people import CHANNELS, Person, people_of
from app.modules.broadcast.sources import ATHLETES, DEBTORS, SENSITIVE, Selection, Sources
from app.modules.notifications.cabinet import quiet_until
from app.modules.notifications.messages import Rendered
from app.modules.notifications.models import Channel, Delivery
from app.modules.notifications.settings import get_notify_settings

READ = f"{engine.RESOURCE}.read"
CREATE = engine.CREATE
TITLE_MAX = 150
TEXT_MAX = 3500  # one Telegram message, with the subject and the values filled in
PAGE_SIZE = 50
FAR = timedelta(days=365)


class ListChanged(Exception):
    """What was confirmed is not what would be sent now: the sender looks again."""


class WrongState(Exception):
    """Somebody (or the job) moved the broadcast on in the meantime."""


@dataclass
class Preview:
    """The check before the confirmation."""

    people: list[Person]
    athletes: int
    by_channel: dict[str, int]
    missing: list[Person]
    sample: Rendered | None
    sample_for: Person | None
    without_group: int
    quiet_until: datetime | None
    fingerprint: str

    @property
    def reachable(self) -> int:
        return len(self.people) - len(self.missing)


@dataclass
class Counts:
    by_status: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.by_status.values())

    def of(self, *statuses: str) -> int:
        return sum(self.by_status.get(s, 0) for s in statuses)

    @property
    def undelivered(self) -> int:
        return self.of(*(s.value for s in engine.UNDELIVERED))


@dataclass
class RecipientRow:
    recipient: BroadcastRecipient
    athletes: list[Athlete]
    # The queue goes on trying, not before this moment (the quiet hours, an error).
    next_attempt_at: datetime | None = None


class _Repo(TenantRepository[Broadcast]):
    model = Broadcast


class BroadcastService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.repo = _Repo(session, ctx)
        self.sources = Sources(session, ctx, perms)

    # ---- what the person sees -------------------------------------------------------------

    def _mine(self) -> Any:
        """An administrator sees every broadcast of the club, others their own."""
        stmt = self.repo.query()
        if not self.ctx.actor.is_admin:
            stmt = stmt.where(Broadcast.created_by == self.ctx.actor.user_id)
        return stmt

    def found(self, q: str = "", status: str = "") -> list[str]:
        """The ids of the history, the latest first: with the words in the title or in the
        text (``q``), in this state (``status``)."""
        self.perms.require(READ)
        stmt = self._mine().order_by(Broadcast.created_at.desc(), Broadcast.id.desc())
        if status:
            stmt = stmt.where(Broadcast.status == status)
        if not q.strip():
            return list(self.session.scalars(stmt.with_only_columns(Broadcast.id)))
        terms = words(q)
        rows = self.session.execute(
            stmt.with_only_columns(Broadcast.id, Broadcast.title, Broadcast.text)
        )
        return [i for i, title, text in rows if terms and matches(terms, title, text)]

    def page(self, ids: Sequence[str]) -> list[Broadcast]:
        """These broadcasts of ``found``, in the same order."""
        if not ids:
            return []
        rows = {b.id: b for b in self.repo.list(self._mine().where(Broadcast.id.in_(ids)))}
        return [rows[i] for i in ids if i in rows]

    def history(self, *, page: int = 1) -> tuple[list[Broadcast], int]:
        """A page of the history, the latest first, and how many there are."""
        ids = self.found()
        first = (max(page, 1) - 1) * PAGE_SIZE
        return self.page(ids[first : first + PAGE_SIZE]), len(ids)

    def get(self, broadcast_id: str) -> Broadcast:
        self.perms.require(READ)
        b = self.session.scalar(self._mine().where(Broadcast.id == broadcast_id))
        if b is None:
            raise NotFound(f"Broadcast {broadcast_id}")
        return b  # type: ignore[no-any-return]

    def can_send(self) -> bool:
        return self.perms.can(CREATE)

    def counts(self, broadcasts: Iterable[Broadcast]) -> dict[str, Counts]:
        """Recipients by status; none when even their number is not the person's to know."""
        rows_of = list(broadcasts)
        out = {b.id: Counts() for b in rows_of}
        wanted = [b.id for b in rows_of if self.may_see_people(b)]
        rows = self.session.execute(
            select(
                BroadcastRecipient.broadcast_id,
                BroadcastRecipient.status,
                func.count(BroadcastRecipient.id),
            )
            .where(
                BroadcastRecipient.club_id == self.ctx.club_id,
                BroadcastRecipient.broadcast_id.in_(wanted),
            )
            .group_by(BroadcastRecipient.broadcast_id, BroadcastRecipient.status)
        )
        for broadcast_id, status, n in rows:
            out[broadcast_id].by_status[status] = n
        return out

    def may_see_people(self, b: Broadcast) -> bool:
        """Who is in "debtors" is itself about money: the list is shown only to those who
        may use every such source of the broadcast today."""
        chosen = (b.selection or {}).get(sources.SEGMENTS) or []
        return all(self.sources.usable(s) for s in chosen if s in SENSITIVE)

    def shown_selection(self, b: Broadcast) -> Selection:
        """The selection without the segments the person may not know about."""
        chosen = sources.clean(b.selection or {})
        if not self.may_see_people(b):
            chosen[sources.SEGMENTS] = [s for s in chosen[sources.SEGMENTS] if s not in SENSITIVE]
        return chosen

    def recipients(self, b: Broadcast, status: str = "") -> tuple[list[RecipientRow], int]:
        """The recipients about the athletes the person sees, and how many are left out."""
        if not self.may_see_people(b):
            return [], 0
        stmt = select(BroadcastRecipient).where(
            BroadcastRecipient.club_id == self.ctx.club_id, BroadcastRecipient.broadcast_id == b.id
        )
        if status:
            stmt = stmt.where(BroadcastRecipient.status == status)
        rows = list(self.session.scalars(stmt.order_by(BroadcastRecipient.id)))
        repo = AthleteRepository(self.session, self.ctx)
        ids = self.sources.seen(i for r in rows for i in r.athlete_ids)
        athletes: dict[str, Athlete] = {}
        for i in range(0, len(ids), 500):
            stmt_a = repo.query(include_deleted=False).where(Athlete.id.in_(ids[i : i + 500]))
            athletes.update((a.id, a) for a in repo.list(stmt_a))
        out = [RecipientRow(r, [athletes[i] for i in r.athlete_ids if i in athletes]) for r in rows]
        shown = [r for r in out if r.athletes]
        shown.sort(key=lambda r: (r.athletes[0].sort_name, r.recipient.relation != "self"))
        return shown, len(out) - len(shown)

    def with_attempts(self, rows: Sequence[RecipientRow]) -> list[RecipientRow]:
        """The same rows with the moment of the next attempt of those still waiting."""
        waiting = self._next_attempts([r.recipient for r in rows])
        return [
            replace(r, next_attempt_at=waiting.get(r.recipient.delivery_id or "")) for r in rows
        ]

    def _next_attempts(self, rows: Sequence[BroadcastRecipient]) -> dict[str, datetime]:
        ids = [
            r.delivery_id
            for r in rows
            if r.delivery_id and r.status == RecipientStatus.PENDING.value
        ]
        out: dict[str, datetime] = {}
        for i in range(0, len(ids), 500):
            for delivery_id, at in self.session.execute(
                select(Delivery.id, Delivery.next_attempt_at).where(
                    Delivery.id.in_(ids[i : i + 500]), Delivery.next_attempt_at.is_not(None)
                )
            ):
                out[delivery_id] = at
        return out

    def names(self, user_ids: Iterable[str | None]) -> dict[str, str | None]:
        """Who sent: account id -> name; None for the super-administrator, who is nobody
        else's to see (the page says "administrator")."""
        ids = {i for i in user_ids if i}
        if not ids:
            return {}
        return {
            u.id: None if u.is_superadmin and not self.ctx.actor.is_superadmin else u.display_name
            for u in self.session.scalars(select(User).where(User.id.in_(ids)))
        }

    # ---- a draft ----------------------------------------------------------------------------

    def types(self) -> dict[str, MessageType]:
        return message_types(self.session, self.ctx)

    def new_draft(
        self,
        selection: Mapping[str, Any] | None = None,
        *,
        title: str = "",
        text: str = "",
        about_money: bool = False,
        audience: str = Audience.FAMILY.value,
        message_type: str = TEXT,
        payload: Mapping[str, Any] | None = None,
    ) -> Broadcast:
        """A draft with what is known already; it may be incomplete. The sender finishes
        it in the window. Athletes who left the club are not taken: a broadcast never
        reaches them. Does not commit."""
        self.perms.require(CREATE)
        kind = self.types().get(message_type)
        if kind is None:
            raise ValidationFailed({"message_type": "broadcast.error.type"})
        chosen = sources.clean(selection or {})
        self._check_selection(chosen, required=False)
        chosen[ATHLETES] = self.sources.athlete_ids({ATHLETES: chosen[ATHLETES]})
        b = Broadcast(
            title=title.strip()[:TITLE_MAX],
            text=text.strip()[:TEXT_MAX],
            message_type=kind.key,
            payload=self._payload(kind, payload or {}),
            selection=chosen,
            audience=Audience(audience).value,
            about_money=about_money or DEBTORS in chosen[sources.SEGMENTS],
            channels=list(CHANNELS),
            confirmed=[],
            status=BroadcastStatus.DRAFT.value,
        )
        self.repo.add(b)
        self.session.flush()
        return b

    def _payload(self, kind: MessageType, raw: Mapping[str, Any]) -> dict[str, Any]:
        return kind.clean(self.session, self.ctx, raw) if kind.clean is not None else {}

    def _check_selection(self, chosen: Selection, *, required: bool = True) -> None:
        if sources.empty(chosen):
            if required:
                raise ValidationFailed({"selection": "broadcast.error.selection"})
            return
        if any(len(v) > sources.MAX_IDS for v in chosen.values()):
            raise ValidationFailed({"selection": "broadcast.error.too_many"})
        if any(s not in sources.SEGMENT_KEYS for s in chosen[sources.SEGMENTS]):
            raise ValidationFailed({"selection": "broadcast.error.choice"})
        if not self.sources.allowed(chosen):
            raise PermissionDenied(CREATE, "broadcast.error.source_forbidden")
        if not self.sources.exist(chosen):
            raise ValidationFailed({"selection": "broadcast.error.gone"})

    def when(self, raw: str) -> datetime:
        """A moment of the club's wall clock. An hour the clocks skip in spring counts as
        the hour after it; of one they repeat in autumn the first that is still ahead is
        meant."""
        zone = club_timezone(self.session, self.ctx.club_id)
        try:
            local = datetime.fromisoformat(raw.strip()[:16]).replace(tzinfo=zone)
        except ValueError:
            raise ValidationFailed({"scheduled_at": "broadcast.error.when"}) from None
        now = utcnow()
        at = local.astimezone(UTC)
        if at <= now:
            at = local.replace(fold=1).astimezone(UTC)
        if at <= now:
            raise ValidationFailed({"scheduled_at": "broadcast.error.past"})
        if at - now > FAR:
            raise ValidationFailed({"scheduled_at": "broadcast.error.far"})
        return at

    def clean(self, raw: Mapping[str, Any], t: Translator) -> dict[str, Any]:
        """The window's fields as columns; raises ``ValidationFailed`` with all errors."""
        errors: dict[str, str] = {}

        def attempt(fn: Any, *args: Any) -> Any:
            try:
                return fn(*args)
            except ValidationFailed as exc:
                errors.update(exc.errors)
                return None

        title = " ".join(str(raw.get("title") or "").split())
        text = str(raw.get("text") or "").replace("\r\n", "\n").strip()
        for name, value, limit in (("title", title, TITLE_MAX), ("text", text, TEXT_MAX)):
            if not value:
                errors[name] = f"broadcast.error.{name}"
            elif len(value) > limit:
                errors[name] = f"broadcast.error.{name}_long"
            elif texts.unknown(t, value):
                errors[name] = "broadcast.error.token"
        kind = self.types().get(str(raw.get("message_type") or TEXT))
        if kind is None:
            errors["message_type"] = "broadcast.error.type"
        payload = attempt(self._payload, kind, raw.get("payload") or {}) if kind else None
        chosen = sources.clean(raw.get("selection") or {})
        attempt(self._check_selection, chosen)
        audience = str(raw.get("audience") or Audience.FAMILY.value)
        if audience not in {a.value for a in Audience}:
            errors["audience"] = "broadcast.error.choice"
        channels = [c for c in dict.fromkeys(raw.get("channels") or []) if c]
        if not channels or any(c not in CHANNELS for c in channels):
            errors["channels"] = "broadcast.error.channels"
        text_date: date | None = None
        if raw.get("text_date"):
            try:
                text_date = date.fromisoformat(str(raw["text_date"]))
            except ValueError:
                errors["text_date"] = "broadcast.error.date"
        at = str(raw.get("scheduled_at") or "")
        scheduled = attempt(self.when, at) if at else None
        if errors:
            raise ValidationFailed(errors)
        return {
            "title": title,
            "text": text,
            "message_type": kind.key if kind else TEXT,
            "payload": payload or {},
            "selection": chosen,
            "audience": audience,
            "about_money": bool(raw.get("about_money")) or DEBTORS in chosen[sources.SEGMENTS],
            "channels": channels,
            "text_date": text_date,
            "scheduled_at": scheduled,
        }

    def create(self, raw: Mapping[str, Any], t: Translator) -> Broadcast:
        self.perms.require(CREATE)
        b = self.repo.add(
            Broadcast(**self.clean(raw, t), confirmed=[], status=BroadcastStatus.DRAFT.value)
        )
        self.session.flush()
        return b

    def update(self, b: Broadcast, raw: Mapping[str, Any], t: Translator) -> Broadcast:
        self.perms.require(CREATE)
        values = self.clean(raw, t)
        self._claim(b, BroadcastStatus.DRAFT, BroadcastStatus.DRAFT)
        self.repo.update(b, values)
        self.session.flush()
        return b

    def copy(self, b: Broadcast) -> Broadcast:
        """A new draft with the same text, people and channels. Refused when the person may
        not know whom it went to: a text about a debt must not be sent on without its mark."""
        self.perms.require(CREATE)
        chosen = sources.clean(b.selection or {})
        if not self.may_see_people(b):
            raise PermissionDenied(CREATE)
        if not self.sources.allowed(chosen):
            chosen = sources.clean({})
        new = self.repo.add(
            Broadcast(
                title=b.title,
                text=b.text,
                message_type=b.message_type if b.message_type in self.types() else TEXT,
                payload=dict(b.payload or {}),
                selection=chosen,
                audience=b.audience,
                about_money=b.about_money,
                channels=list(b.channels),
                confirmed=[],
                status=BroadcastStatus.DRAFT.value,
            )
        )
        self.session.flush()
        return new

    # ---- the check and the confirmation ---------------------------------------------------

    def preview(self, b: Broadcast) -> Preview:
        """What would be sent now. Raises ``ValidationFailed`` for a draft that is not
        finished, ``PermissionDenied`` when a source is not the person's to use."""
        self.perms.require(CREATE)
        errors = {
            name: f"broadcast.error.{name}" for name in ("title", "text") if not getattr(b, name)
        }
        if sources.empty(b.selection or {}):
            errors["selection"] = "broadcast.error.selection"
        kind = self.types().get(b.message_type)
        if kind is None:
            errors["message_type"] = "broadcast.error.type"
        elif kind.check is not None:
            errors.update(kind.check(self.session, self.ctx, b))
        if errors or kind is None:
            raise ValidationFailed(errors)
        if not self.sources.allowed(b.selection):
            raise PermissionDenied(CREATE, "broadcast.error.source_forbidden")
        at = engine.aware(b.scheduled_at) or utcnow()
        zone = club_timezone(self.session, self.ctx.club_id)
        people = people_of(
            self.session,
            self.ctx.club_id,
            self.sources.athlete_ids(b.selection),
            audience=b.audience,
            about_money=b.about_money,
            today=at.astimezone(zone).date(),  # the ages are those of the day of sending
        )
        by_channel: dict[str, int] = {}
        missing = []
        for p in people:
            channel = p.first(b.channels)
            if channel is None:
                missing.append(p)
            else:
                by_channel[channel] = by_channel.get(channel, 0) + 1
        writer = engine.writer_for(self.session, b, self.sources, kind)
        sample_for = next((p for p in people if p.first(b.channels)), None)
        without_group = 0
        if writer.groups or texts.GROUP in texts.used(writer.t, f"{b.title}\n{b.text}"):
            without_group = sum(1 for p in people if not writer.group_names(p.athlete_ids))
        settings = get_notify_settings()
        quiet = None
        if set(by_channel) - {Channel.IN_APP.value}:
            quiet = quiet_until(at, zone.key, settings.quiet_from, settings.quiet_until)
        return Preview(
            people=people,
            athletes=len({i for p in people for i in p.athlete_ids}),
            by_channel={c: by_channel[c] for c in b.channels if c in by_channel},
            missing=missing,
            sample=writer.write(sample_for.athletes, None) if sample_for else None,
            sample_for=sample_for,
            without_group=without_group,
            quiet_until=quiet,
            fingerprint=_fingerprint(b, people),
        )

    def _claim(self, b: Broadcast, before: BroadcastStatus, after: BroadcastStatus) -> None:
        if not engine.claim(self.session, b, [before], after):
            raise WrongState(b.id)

    def confirm(self, b: Broadcast, fingerprint: str) -> Preview:
        """The last step: put it on the clock or start sending. Only what the sender saw
        is confirmed: with another text or other people :class:`ListChanged` is raised.
        A second press finds the draft gone (:class:`WrongState`). Commits nothing."""
        self.perms.require(CREATE)
        scheduled = engine.aware(b.scheduled_at)
        now = utcnow()
        if scheduled is not None and scheduled <= now:
            raise ValidationFailed({"scheduled_at": "broadcast.error.past"})
        self._claim(
            b,
            BroadcastStatus.DRAFT,
            BroadcastStatus.SCHEDULED if scheduled else BroadcastStatus.SENDING,
        )
        # Counted after the claim: nobody can change the draft any more.
        seen = self.preview(b)
        if seen.fingerprint != fingerprint:
            raise ListChanged(b.id)
        if not seen.reachable:
            raise ValidationFailed({"selection": "broadcast.error.nobody"})
        b.confirmed = sorted({i for p in seen.people for i in p.athlete_ids})
        b.sender_id = self.ctx.actor.user_id
        if scheduled is not None:
            record(
                self.session,
                "broadcast_scheduled",
                "broadcast",
                b.id,
                changes={
                    "scheduled_at": [None, scheduled.isoformat()],
                    "planned_count": [None, seen.reachable],
                },
            )
            self.session.flush()
            return seen
        self.session.flush()
        me = engine.Sender(self.ctx, self.perms, self.sources)
        engine.release(self.session, b, me, self.types()[b.message_type], now)
        self.session.flush()
        return seen

    # ---- after the confirmation --------------------------------------------------------------

    def reopen(self, b: Broadcast) -> None:
        """Take a scheduled broadcast back to a draft to change it."""
        self.perms.require(CREATE)
        self._claim(b, BroadcastStatus.SCHEDULED, BroadcastStatus.DRAFT)
        b.confirmed = []
        record(self.session, "broadcast_reopened", "broadcast", b.id)
        self.session.flush()

    def cancel(self, b: Broadcast) -> int:
        """Drop a draft or a scheduled broadcast, or stop one that is being sent; how
        many people were still waiting for it."""
        self.perms.require(CREATE)
        going = engine.claim(self.session, b, [BroadcastStatus.SENDING], BroadcastStatus.CANCELLED)
        if not going and not engine.claim(
            self.session,
            b,
            [BroadcastStatus.DRAFT, BroadcastStatus.SCHEDULED],
            BroadcastStatus.CANCELLED,
        ):
            raise WrongState(b.id)
        stopped = engine.stop(self.session, b) if going else 0
        b.finished_at = utcnow()
        record(
            self.session,
            "broadcast_cancelled",
            "broadcast",
            b.id,
            changes={"stopped_count": [None, stopped]} if going else None,
        )
        self.session.flush()
        return stopped

    def retry(self, b: Broadcast, *, unconfirmed: bool = False) -> int:
        """Send again to those who did not get it; how many were queued. ``unconfirmed``:
        also to those of whom it is not known. With nobody to send to (0) the caller rolls
        back: nothing happened, so the history and the change log say nothing."""
        self.perms.require(CREATE)
        kind = self.types().get(b.message_type)
        if kind is None:
            raise ValidationFailed({"message_type": "broadcast.error.type"})
        if not self.sources.allowed(b.selection or {}):
            raise PermissionDenied(CREATE, "broadcast.error.source_forbidden")
        errors = kind.check(self.session, self.ctx, b) if kind.check is not None else {}
        if errors:
            raise ValidationFailed(errors)
        if b.started_at is None or not engine.claim(
            self.session,
            b,
            [BroadcastStatus.DONE, BroadcastStatus.CANCELLED],
            BroadcastStatus.SENDING,
        ):
            raise WrongState(b.id)
        b.sender_id = self.ctx.actor.user_id
        b.reason = b.finished_at = None
        now = utcnow()
        me = engine.Sender(self.ctx, self.perms, self.sources)
        n = engine.retry(self.session, b, me, kind, unconfirmed=unconfirmed)
        engine.progress(self.session, b, now)
        return n

    def remove(self, b: Broadcast) -> None:
        """Soft delete (administrators). One that is waiting or being sent is stopped
        first, by ``cancel``."""
        if b.status in (BroadcastStatus.SCHEDULED.value, BroadcastStatus.SENDING.value):
            raise WrongState(b.id)
        self.repo.soft_delete(b)
        self.session.flush()


def _fingerprint(b: Broadcast, people: Iterable[Person]) -> str:
    """What the sender looked at on the last step: the text and the people."""
    at = engine.aware(b.scheduled_at)
    seen = [
        b.title,
        b.text,
        b.message_type,
        b.payload,
        b.selection,
        b.audience,
        b.about_money,
        b.channels,
        b.text_date.isoformat() if b.text_date else None,
        at.isoformat() if at else None,
        [(p.key, p.athlete_ids, p.first(b.channels) is not None) for p in people],
    ]
    dumped = json.dumps(seen, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(dumped.encode()).hexdigest()


def readable(
    session: Session,
    ctx: ClubContext,
    perms: PermissionService,
    broadcast_id: str,
    *,
    write: bool = False,
) -> Broadcast:
    """For other modules: the broadcast, by the rules of its own page (``NotFound``,
    ``PermissionDenied``). ``write``: the person may also stop or repeat it. A page that
    names its people asks :meth:`BroadcastService.may_see_people` as well."""
    if write:
        perms.require(CREATE)
    return BroadcastService(session, ctx, perms).get(broadcast_id)


def start_draft(
    session: Session,
    ctx: ClubContext,
    perms: PermissionService,
    *,
    athletes: Iterable[str] = (),
    groups: Iterable[str] = (),
    tournaments: Iterable[str] = (),
    segments: Iterable[str] = (),
    **values: Any,
) -> str:
    """For other modules: make a draft with these people (and, by name, ``title``,
    ``text``, ``about_money``, ``audience``, ``message_type``, ``payload``) and give the
    address of the window that goes on with it. The caller commits."""
    chosen = {
        "athletes": list(athletes),
        "groups": list(groups),
        "tournaments": list(tournaments),
        "segments": list(segments),
    }
    b = BroadcastService(session, ctx, perms).new_draft(chosen, **values)
    return f"/broadcasts/{b.id}/edit"
