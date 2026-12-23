"""Kinds of messages a broadcast can carry (extension point ``broadcast.message_type``).

The built-in kind is a plain text. Another module adds its own by contributing a
:class:`MessageType`: a poll, for example, brings a block for the first step of the
window (``form_template``), checks it (``clean``), and may add to the text (``body``) and
give each person a link to answer by (``link``). Everything else (the recipients, the
channels, the time, the check, the history, the repeats) is the same for every kind.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.modules.registry import ModuleAccess, registry
from app.modules.broadcast.models import Broadcast, BroadcastRecipient

MESSAGE_TYPE = "broadcast.message_type"
TEXT = "text"


@dataclass(frozen=True)
class MessageType:
    key: str
    label_key: str
    # A template for the first step, included when the kind is chosen. It sees the page's
    # context: ``payload`` (what is stored or was typed), ``errors``.
    form_template: str | None = None
    # ``clean(session, ctx, raw)``: the kind's data to store, from the form or the API's
    # ``payload`` (a field of the form sent several times is a list); raises
    # ``ValidationFailed``. None: the kind has no data of its own.
    clean: Callable[[Session, ClubContext, Mapping[str, Any]], dict[str, Any]] | None = None
    # ``body(session, broadcast, recipient, text)``: the text one person gets; without a
    # recipient it is the example on the last step.
    body: Callable[[Session, Broadcast, BroadcastRecipient | None, str], str] | None = None
    # ``link(session, broadcast, recipient)``: a path of the application for the person.
    link: Callable[[Session, Broadcast, BroadcastRecipient], str | None] | None = None
    # ``check(session, ctx, broadcast)``: errors by field (i18n keys) on the last step and
    # at the confirmation, when the time of sending is known (a deadline before it); when a
    # planned broadcast is due (an error cancels it); before it is sent again.
    check: Callable[[Session, ClubContext, Broadcast], dict[str, str]] | None = None
    # ``expired(session, broadcast)``: the message has lost its point while it waited in
    # the queue (its poll is closed): what is not sent yet is cancelled.
    expired: Callable[[Session, Broadcast], bool] | None = None
    # ``result_url(session, broadcast)``: a page with the results, linked from the
    # broadcast's own page once it was sent.
    result_url: Callable[[Session, Broadcast], str | None] | None = None


PLAIN = MessageType(TEXT, "broadcast.type.text")


def message_types(session: Session, ctx: ClubContext) -> dict[str, MessageType]:
    """The kinds of the modules that are on for the actor, the plain text first."""
    found = {TEXT: PLAIN}
    access = ModuleAccess(session, ctx.club_id)
    for module, item in registry.extensions(MESSAGE_TYPE):
        if not isinstance(item, MessageType):
            raise TypeError(f"{module}: {MESSAGE_TYPE} items must be MessageType")
        if access.is_enabled(module, ctx.actor.role):
            found[item.key] = item
    return found
