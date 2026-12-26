"""The hub's handler for bot updates (extension point ``telegram.update_handler``).

The notifications module owns the single ``getUpdates`` loop and calls :func:`handle` for
every update. Here:

* ``my_chat_member``: the bot was added to (or removed from) a channel or group. A new
  chat is stored as *pending* in the club of the person who added the bot (their
  Telegram linked in notification settings) or, with a single club, in that club; an
  admin confirms it in the UI. Unconfirmed chats are never posted to.
* private messages: stored in the person's conversation (text, photo, document, voice;
  files are downloaded later by the job, within the size limit). From a chat linked to
  nobody at most ``UNLINKED_PER_DAY`` messages a day are kept, and its files are
  downloaded only once the chat is linked. ``/start CODE`` with a
  hub link code links the chat to an athlete, guardian or helper; a shared contact whose
  phone matches exactly one person links the chat too; ``/stop`` opts out of broadcasts.
  A chat linked to a guardian that way loses the link when the athlete's contacts no
  longer have that phone (``AthleteUpdated``).
* group messages: stored only when an admin enabled it for that group. ``/events``
  answers with the club's coming competitions and ``/ask TEXT`` stores a request for the
  people who may post to the chat; both only when an admin enabled them for that group.

Nothing is sent here except one-line service replies.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.clock import club_today
from app.core.db import get_db, lately
from app.core.events.bus import bus
from app.core.models import Club
from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.models import Athlete, AthleteParent
from app.modules.athletes.service import AthleteUpdated
from app.modules.notifications.codes import read_code
from app.modules.notifications.telegram import TelegramUpdate, UpdateHandler, linked_pref
from app.modules.telegram_hub.models import (
    ChatStatus,
    Direction,
    EntityType,
    LinkSource,
    MediaKind,
    MediaState,
    RequestStatus,
    ScheduleMode,
    TgChat,
    TgConversation,
    TgLinkCode,
    TgMessage,
    TgRequest,
)
from app.modules.telegram_hub.schedule import events_text, months_arg
from app.modules.telegram_hub.service import MODULE, digits
from app.modules.telegram_hub.settings import hub_settings

NOTIFICATIONS = "notifications"
GROUP_COMMANDS = ("/events", "/ask")
REQUEST_MAX = 2000
REQUESTS_PER_DAY = 30  # per group: more are refused until the club answers
UNLINKED_PER_DAY = 30  # messages kept from a chat that is not linked to anybody

log = logging.getLogger("scm.telegram_hub")


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def module_on(session: Session, club_id: str) -> bool:
    """The hub works for a club only together with notifications (its bot and poller)."""
    access = ModuleAccess(session, club_id)
    return (
        NOTIFICATIONS in registry and access.is_enabled(MODULE) and access.is_enabled(NOTIFICATIONS)
    )


def _single_club(session: Session) -> str | None:
    ids = list(session.scalars(select(Club.id).limit(2)))
    return ids[0] if len(ids) == 1 else None


def resolve_club(session: Session, telegram_user_id: Any) -> str | None:
    """The club of a Telegram user: through their linked notification settings, or the
    only club of the installation."""
    if telegram_user_id is not None:
        pref = linked_pref(session, telegram_user_id)
        if pref is not None and pref.club_id:
            return pref.club_id
    return _single_club(session)


def _name(user: dict[str, Any] | None) -> str:
    user = user or {}
    return " ".join(str(user.get(k) or "") for k in ("first_name", "last_name")).strip()[:200]


def handle(upd: TelegramUpdate) -> None:
    raw = upd.raw
    if isinstance(raw.get("my_chat_member"), dict):
        _my_chat_member(upd, raw["my_chat_member"])
        return
    if upd.handled:
        return  # e.g. notifications linked the chat with its own /start code, or /chatid
    msg = upd.message
    chat = upd.chat
    if not msg or not chat or upd.chat_id is None:
        return
    kind = chat.get("type")
    if kind == "private":
        _private(upd, msg)
    elif kind in ("group", "supergroup"):
        _group(upd, msg)


HANDLER = UpdateHandler("telegram_hub", handle, update_types=("my_chat_member",), order=50)


# ---- channels and groups ----------------------------------------------------------------


def _rights(kind: str, member: dict[str, Any]) -> tuple[bool, bool, bool]:
    status = member.get("status")
    admin = status in ("administrator", "creator")
    if kind == "channel":
        can_post = admin and bool(member.get("can_post_messages", True))
    else:
        can_post = admin or (status == "member") or bool(member.get("can_send_messages"))
    can_pin = admin and bool(member.get("can_pin_messages", kind == "channel"))
    can_invite = admin and bool(member.get("can_invite_users"))
    return can_post, can_pin, can_invite


def chat_blocked(session: Session, chat_id: str) -> bool:
    """The person of this chat has blocked the bot (``telegram.chat_closed``)."""
    return (
        session.scalar(
            select(TgConversation.id)
            .where(TgConversation.chat_id == chat_id, TgConversation.blocked.is_(True))
            .limit(1)
        )
        is not None
    )


def _my_chat_member(upd: TelegramUpdate, mcm: dict[str, Any]) -> None:
    session = upd.session
    chat = mcm.get("chat") or {}
    kind = str(chat.get("type") or "")
    if kind not in ("channel", "group", "supergroup") or chat.get("id") is None:
        return
    member = mcm.get("new_chat_member") or {}
    status = str(member.get("status") or "")
    present = status in ("administrator", "creator", "member", "restricted")
    can_post, can_pin, can_invite = _rights(kind, member)
    chat_id = str(chat["id"])
    rows = list(session.scalars(select(TgChat).where(TgChat.chat_id == chat_id)))
    if not rows and present:
        club_id = resolve_club(session, (mcm.get("from") or {}).get("id"))
        if club_id is None or not module_on(session, club_id):
            log.info("Telegram: the bot was added to a chat of an unknown club; ignored")
            return
        rows = [TgChat(club_id=club_id, chat_id=chat_id, kind=kind)]
        session.add(rows[0])
    for row in rows:
        row.kind = kind
        row.title = str(chat.get("title") or row.title or "")[:255]
        row.username = chat.get("username") or row.username
        row.bot_status = status
        row.can_post, row.can_pin, row.can_invite = can_post, can_pin, can_invite
        row.checked_at = upd.now
        row.last_error = None
        if not present:
            row.status = ChatStatus.REMOVED.value
        elif row.status == ChatStatus.REMOVED.value or row.deleted_at is not None:
            row.status = ChatStatus.PENDING.value  # added again: the admin confirms again
            row.deleted_at = None
    session.commit()


def _group(upd: TelegramUpdate, msg: dict[str, Any]) -> None:
    session = upd.session
    chat_id = str(upd.chat_id)
    new_id = msg.get("migrate_to_chat_id")
    rows = list(
        session.scalars(
            select(TgChat).where(TgChat.chat_id == chat_id, TgChat.deleted_at.is_(None))
        )
    )
    if new_id is not None:  # a group became a supergroup: it has a new id
        for row in rows:
            row.chat_id = str(new_id)
            row.kind = "supergroup"
        session.commit()
        return
    cmd = upd.command()
    if cmd is not None and cmd[0] in GROUP_COMMANDS:
        _group_command(upd, msg, rows, cmd)
        return
    stored = False
    for row in rows:
        if row.status != ChatStatus.ACTIVE.value or not row.store_messages:
            continue
        if not module_on(session, row.club_id):
            continue
        session.add(_message_row(msg, row.club_id, upd.now, chat_ref_id=row.id))
        stored = True
    if stored:
        session.commit()


def _group_command(
    upd: TelegramUpdate, msg: dict[str, Any], rows: list[TgChat], cmd: tuple[str, str]
) -> None:
    """``/events`` and ``/ask`` in a confirmed group. A group where the admin did not
    switch the feature on gets no answer at all."""
    session = upd.session
    row = next(
        (
            r
            for r in rows
            if r.status == ChatStatus.ACTIVE.value
            and r.kind != "channel"
            and module_on(session, r.club_id)
        ),
        None,
    )
    if row is None:
        return
    chat_id = str(upd.chat_id)
    t = upd.t
    if cmd[0] == "/events":
        if row.schedule_mode == ScheduleMode.OFF.value:
            return
        upd.handled = True
        text = events_text(
            session,
            row.club_id,
            row.schedule_mode,
            t,
            club_today(session, row.club_id),
            months_arg(cmd[1]),
        )
        session.commit()  # no open transaction while Telegram is being called
        upd.telegram.send_plain(chat_id, text)
        return
    if not row.allow_requests:
        return
    upd.handled = True
    text = cmd[1].strip()[:REQUEST_MAX]
    if not text:
        session.commit()
        upd.telegram.send_plain(chat_id, t.gettext("telegram_hub.bot.ask_empty"))
        return
    recent = session.scalar(
        select(func.count())
        .select_from(TgRequest)
        .where(
            TgRequest.chat_ref_id == row.id,
            TgRequest.status == RequestStatus.OPEN.value,
            lately(TgRequest.created_at, timedelta(days=1), upd.now),
        )
    )
    if (recent or 0) >= REQUESTS_PER_DAY:
        session.commit()
        upd.telegram.send_plain(chat_id, t.gettext("telegram_hub.bot.ask_many"))
        return
    session.add(
        TgRequest(
            club_id=row.club_id,
            chat_ref_id=row.id,
            tg_message_id=msg.get("message_id"),
            sender_name=_name(msg.get("from")),
            text=text,
        )
    )
    session.commit()
    upd.telegram.send_plain(chat_id, t.gettext("telegram_hub.bot.ask_saved"))


# ---- private chats ----------------------------------------------------------------------


def _private(upd: TelegramUpdate, msg: dict[str, Any]) -> None:
    session = upd.session
    chat_id = str(upd.chat_id)
    sender = msg.get("from") or {}
    cmd = upd.command()
    convs = [
        c
        for c in session.scalars(select(TgConversation).where(TgConversation.chat_id == chat_id))
        if module_on(session, c.club_id)
    ]
    if cmd is not None and cmd[0] == "/start" and cmd[1]:
        code = session.scalar(
            select(TgLinkCode).where(
                TgLinkCode.code == read_code(cmd[1]), TgLinkCode.used_at.is_(None)
            )
        )
        expires = _aware(code.expires_at) if code is not None else None
        if (
            code is None
            or expires is None
            or expires < upd.now
            or not module_on(session, code.club_id)
        ):
            return  # notifications' code, unknown or expired: the poll loop answers
        upd.handled = True
        conv = _conversation(session, code.club_id, chat_id, sender, convs)
        conv.entity_type, conv.entity_id = code.entity_type, code.entity_id
        conv.link_source = LinkSource.CODE.value
        conv.linked_by = code.created_by
        conv.opted_out = False
        code.used_at = upd.now
        record(
            session,
            "telegram_conversation_linked",
            "tg_conversation",
            conv.id,
            summary=f"entity={code.entity_type} source=code",
            club_id=code.club_id,
        )
        session.commit()
        upd.telegram.send_plain(chat_id, upd.t.gettext("telegram_hub.bot.linked"))
        return
    if not convs:
        club_id = resolve_club(session, sender.get("id"))
        if club_id is None or not module_on(session, club_id):
            if cmd is None:
                upd.telegram.send_plain(chat_id, upd.t.gettext("telegram_hub.bot.unknown"))
            return
        convs = [_conversation(session, club_id, chat_id, sender, [])]
    if cmd is None and len(convs) > 1:
        # The person is known in several clubs. A message goes to one inbox only, the
        # club they talked to last; commands (/stop, /start) apply everywhere.
        convs = [max(convs, key=lambda c: (_aware(c.updated_at) or upd.now, c.id))]
    for conv in convs:
        _receive(upd, conv, msg, sender, cmd)
    session.commit()


def _conversation(
    session: Session,
    club_id: str,
    chat_id: str,
    sender: dict[str, Any],
    existing: list[TgConversation],
) -> TgConversation:
    for c in existing:
        if c.club_id == club_id:
            return c
    conv = TgConversation(club_id=club_id, chat_id=chat_id, name=_name(sender) or chat_id)
    conv.username = sender.get("username")
    session.add(conv)
    session.flush()
    return conv


def _receive(
    upd: TelegramUpdate,
    conv: TgConversation,
    msg: dict[str, Any],
    sender: dict[str, Any],
    cmd: tuple[str, str] | None,
) -> None:
    session = upd.session
    conv.name = _name(sender) or conv.name
    conv.username = sender.get("username") or conv.username
    conv.blocked = False
    if conv.entity_type is None:
        pref = linked_pref(session, conv.chat_id)
        if pref is not None and pref.club_id == conv.club_id:
            conv.entity_type, conv.entity_id = EntityType.USER.value, pref.user_id
            conv.link_source = LinkSource.NOTIFICATIONS.value
    if cmd is not None:
        # Save first: no database lock while Telegram is being called.
        if cmd[0] == "/stop":
            conv.opted_out = True
            session.commit()
            upd.telegram.send_plain(conv.chat_id, upd.t.gettext("telegram_hub.bot.stopped"))
        elif cmd[0] == "/start":
            conv.opted_out = False
            session.commit()
            upd.telegram.send_plain(conv.chat_id, upd.t.gettext("telegram_hub.bot.welcome"))
        elif cmd[0] == "/events":
            # A person the club knows gets the list of competitions, never the names.
            if conv.entity_type is None:
                text = upd.t.gettext("telegram_hub.bot.events_link")
            else:
                text = events_text(
                    session,
                    conv.club_id,
                    ScheduleMode.EVENTS.value,
                    upd.t,
                    club_today(session, conv.club_id),
                    months_arg(cmd[1]),
                )
            session.commit()
            upd.telegram.send_plain(conv.chat_id, text)
        return
    contact = msg.get("contact")
    if isinstance(contact, dict) and contact.get("user_id") == sender.get("id"):
        conv.phone = str(contact.get("phone_number") or "")[:32] or None
        if conv.entity_type is None:
            _link_by_phone(session, conv)
    unlinked = conv.entity_type is None
    kept = _kept_today(session, conv, upd.now) if unlinked else 0
    if unlinked and kept >= UNLINKED_PER_DAY:
        _tell_limit(session, conv, upd)
        return
    row = _message_row(msg, conv.club_id, upd.now, conversation_id=conv.id)
    if unlinked and row.media_state == MediaState.PENDING.value:
        row.media_state = MediaState.WAITING.value
    session.add(row)
    conv.unread = (conv.unread or 0) + 1
    conv.last_message_at = upd.now
    conv.last_text = (row.text or row.media_name or row.media_kind or "")[:200]
    if unlinked and kept + 1 == UNLINKED_PER_DAY:
        _tell_limit(session, conv, upd)


# When each chat was told of the limit. In memory: after a restart it may be told once more.
_told: dict[int, datetime] = {}


def _tell_limit(session: Session, conv: TgConversation, upd: TelegramUpdate) -> None:
    """Say, once a day, that further messages are not kept."""
    for chat, told in list(_told.items()):
        if upd.now - told >= timedelta(days=1):
            del _told[chat]
    if conv.chat_id in _told:
        return
    _told[conv.chat_id] = upd.now
    session.commit()  # no database lock while Telegram is being called
    upd.telegram.send_plain(conv.chat_id, upd.t.gettext("telegram_hub.bot.many_messages"))


def _kept_today(session: Session, conv: TgConversation, now: datetime) -> int:
    """Messages of the chat stored in the last 24 hours."""
    return int(
        session.scalar(
            select(func.count())
            .select_from(TgMessage)
            .where(
                TgMessage.conversation_id == conv.id,
                TgMessage.direction == Direction.IN.value,
                lately(TgMessage.created_at, timedelta(days=1), now),
            )
        )
        or 0
    )


def _link_by_phone(session: Session, conv: TgConversation) -> None:
    """A shared contact links the chat only when its phone matches exactly one person."""
    tail = digits(conv.phone)
    if not tail:
        return
    matches: list[tuple[str, str]] = []
    athletes = session.execute(
        select(Athlete.id, Athlete.phone, Athlete.emergency_phone).where(
            Athlete.club_id == conv.club_id,
            Athlete.deleted_at.is_(None),
            or_(Athlete.phone.like(f"%{tail}"), Athlete.emergency_phone.like(f"%{tail}")),
        )
    ).all()
    for aid, phone, emergency in athletes:
        if digits(phone) == tail:
            matches.append((EntityType.ATHLETE.value, aid))
        if digits(emergency) == tail:
            matches.append((EntityType.GUARDIAN.value, aid))
    # A parent's / guardian's number from the athlete's contacts is the guardian too.
    for aid, phone in session.execute(
        select(AthleteParent.athlete_id, AthleteParent.phone)
        .join(Athlete, Athlete.id == AthleteParent.athlete_id)
        .where(
            AthleteParent.club_id == conv.club_id,
            AthleteParent.deleted_at.is_(None),
            Athlete.deleted_at.is_(None),
            AthleteParent.phone.like(f"%{tail}"),
        )
    ):
        guardian = (EntityType.GUARDIAN.value, aid)
        if digits(phone) == tail and guardian not in matches:
            matches.append(guardian)
    if module_enabled_helpers(session, conv.club_id):
        from app.modules.helpers.models import Helper

        for hid, phone in session.execute(
            select(Helper.id, Helper.phone).where(
                Helper.club_id == conv.club_id,
                Helper.deleted_at.is_(None),
                Helper.phone.like(f"%{tail}"),
            )
        ):
            if digits(phone) == tail:
                matches.append((EntityType.HELPER.value, hid))
    if len(matches) == 1:
        conv.entity_type, conv.entity_id = matches[0]
        conv.link_source = LinkSource.PHONE.value
        record(
            session,
            "telegram_conversation_linked",
            "tg_conversation",
            conv.id,
            summary=f"entity={matches[0][0]} source=phone",
            club_id=conv.club_id,
        )


def guardian_phones(athlete: Athlete | None) -> set[str]:
    """The guardian's numbers of the athlete (emergency contact and parent entries), as
    :func:`digits` tails."""
    if athlete is None or athlete.deleted_at is not None:
        return set()
    phones = [athlete.emergency_phone, *(p.phone for p in athlete.parents)]
    return {d for d in map(digits, phones) if d}


def unlink_stale_guardians(session: Session, club_id: str, athlete_id: str) -> int:
    """Chats linked to the athlete's guardian through a shared contact whose phone is no
    longer one of the guardian's numbers (an entry removed or its phone changed) lose
    the link. Chats linked by a code or by hand stay: a person chose them."""
    convs = session.scalars(
        select(TgConversation).where(
            TgConversation.club_id == club_id,
            TgConversation.entity_type == EntityType.GUARDIAN.value,
            TgConversation.entity_id == athlete_id,
            TgConversation.link_source == LinkSource.PHONE.value,
        )
    ).all()
    if not convs:
        return 0
    phones = guardian_phones(session.get(Athlete, athlete_id))
    n = 0
    for conv in convs:
        if digits(conv.phone) in phones:
            continue
        record(
            session,
            "telegram_conversation_unlinked",
            "tg_conversation",
            conv.id,
            summary="entity=guardian source=phone",
            club_id=club_id,
        )
        conv.entity_type = conv.entity_id = conv.link_source = None
        n += 1
    return n


def _on_athlete_updated(evt: AthleteUpdated) -> None:
    if not {"parents", "emergency_phone"} & set(evt.fields):
        return
    with get_db().session() as session:
        if unlink_stale_guardians(session, evt.club_id, evt.athlete_id):
            session.commit()


def on_startup() -> None:
    bus.subscribe(AthleteUpdated, _on_athlete_updated)


def module_enabled_helpers(session: Session, club_id: str) -> bool:
    from app.core.modules.registry import registry

    return "helpers" in registry and ModuleAccess(session, club_id).is_enabled("helpers")


def _message_row(
    msg: dict[str, Any],
    club_id: str,
    now: datetime,
    *,
    conversation_id: str | None = None,
    chat_ref_id: str | None = None,
) -> TgMessage:
    text = str(msg.get("text") or msg.get("caption") or "")[:4096]
    row = TgMessage(
        club_id=club_id,
        conversation_id=conversation_id,
        chat_ref_id=chat_ref_id,
        direction=Direction.IN.value,
        created_at=now,
        sender_name=_name(msg.get("from")),
        tg_message_id=msg.get("message_id"),
        text=text,
    )
    media: dict[str, Any] | None = None
    if isinstance(msg.get("photo"), list) and msg["photo"]:
        media = msg["photo"][-1]  # the largest size
        row.media_kind, row.media_name, row.media_mime = (
            MediaKind.PHOTO.value,
            "photo.jpg",
            "image/jpeg",
        )
    elif isinstance(msg.get("document"), dict):
        media = msg["document"]
        row.media_kind = MediaKind.DOCUMENT.value
        row.media_name = str(media.get("file_name") or "document")[:255]
        row.media_mime = str(media.get("mime_type") or "")[:100] or None
    elif isinstance(msg.get("voice"), dict):
        media = msg["voice"]
        row.media_kind, row.media_name = MediaKind.VOICE.value, "voice.ogg"
        row.media_mime = str(media.get("mime_type") or "audio/ogg")[:100]
    if media is not None:
        row.media_file_id = str(media.get("file_id") or "")[:255] or None
        row.media_size = int(media.get("file_size") or 0) or None
        too_large = (row.media_size or 0) > hub_settings().max_media_mb * 1024 * 1024
        row.media_state = (MediaState.TOO_LARGE if too_large else MediaState.PENDING).value
    return row


def pending_chats(session: Session, club_id: str) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(TgChat)
            .where(
                TgChat.club_id == club_id,
                TgChat.status == ChatStatus.PENDING.value,
                TgChat.deleted_at.is_(None),
            )
        )
        or 0
    )
