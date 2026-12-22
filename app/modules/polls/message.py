"""The poll as a kind of broadcast (extension point ``broadcast.message_type``): the block
of the first step, its check, what is added to the text and the link to answer by."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.clock import club_timezone
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.i18n import get_translator
from app.modules.broadcast.message_types import MessageType
from app.modules.broadcast.models import Broadcast, BroadcastRecipient
from app.modules.polls.domain import MIN_OPEN, PollSpec, clean
from app.modules.polls.service import of_broadcast, start
from app.modules.polls.voting import aware

KEY = "poll"


def _clean(session: Session, ctx: ClubContext, raw: Mapping[str, Any]) -> dict[str, Any]:
    zone = club_timezone(session, ctx.club_id)
    t = get_translator(get_settings().default_locale)
    return clean(raw, t, zone=zone, opens=utcnow()).payload(zone)


def _check(session: Session, ctx: ClubContext, b: Broadcast) -> dict[str, str]:
    """The last step knows when the broadcast goes out: the deadline must be after it."""
    closes, now = PollSpec.from_payload(b.payload).closes_at, utcnow()
    if closes <= now:
        return {"closes_at": "polls.error.closes_passed"}
    opens = max(now, aware(b.scheduled_at)) if b.scheduled_at else now
    return {"closes_at": "polls.error.closes_soon"} if closes < opens + MIN_OPEN else {}


def _body(session: Session, b: Broadcast, r: BroadcastRecipient | None, text: str) -> str:
    t = get_translator(get_settings().default_locale)
    spec = PollSpec.from_payload(b.payload)
    until = spec.closes_at.astimezone(club_timezone(session, b.club_id))
    if r is not None and r.user_id is None:
        how = "polls.message.contact_cabinet" if spec.cabinet_only else "polls.message.contact"
    else:
        how = "polls.message.cabinet" if spec.cabinet_only else "polls.message.account"
    lines = [
        t.gettext("polls.message.question", question=spec.question),
        t.gettext(how, until=f"{until:%d.%m.%Y %H:%M}"),
    ]
    return "\n\n".join([text, "\n".join(lines)])


def _link(session: Session, b: Broadcast, r: BroadcastRecipient) -> str | None:
    """Asked for every recipient when the broadcast goes out: the poll is made here."""
    start(session, b, r.athlete_ids)
    return f"/my/polls?a={r.athlete_ids[0]}" if r.user_id and r.athlete_ids else None


def _result_url(session: Session, b: Broadcast) -> str | None:
    poll = of_broadcast(session, b.club_id, b.id)
    return f"/polls/{poll.id}" if poll is not None else None


MESSAGE_TYPES = [
    MessageType(
        KEY,
        "polls.type",
        form_template="polls/_form.html",
        clean=_clean,
        body=_body,
        link=_link,
        check=_check,
        result_url=_result_url,
    )
]
