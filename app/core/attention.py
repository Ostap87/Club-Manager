"""What needs attention: the contract between the modules and the page «Потребує уваги».

A module answers "what in my records waits for somebody to act" with an
``AttentionSource`` under the extension point ``ATTENTION_EXTENSION_POINT``::

    extensions={ATTENTION_EXTENSION_POINT: [AttentionSource("medical.certificate", ...)]}

The page, the block of the home page and the API (``app/modules/attention``) collect the
sources by name; core and that module know none of the contributors, and a contributor
does not depend on the module (without it, or while it is off, nobody asks).

The rules of a source:

* **Computed, never copied.** ``items(query)`` reads the records as they are now; an item
  is gone as soon as its cause is.
* **Rights first.** ``permissions``, ``admin_right`` and ``superadmin_only`` are checked
  before ``items`` runs, and so are the module's switches and the sections hidden from the
  viewer. ``items`` itself returns only the *records* the viewer may see: it scopes by
  ``query.ctx`` exactly as the module's own pages do.
* **Few queries.** The block of the home page runs every source: no query per item. Two
  sources of one module share a computation through ``query.once``.
* **Plain words.** Texts are translated (``query.t``) and never carry a raw server error,
  an address with a token or a password.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.clock import club_context, club_timezone
from app.core.config import get_settings
from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionService

ATTENTION_EXTENSION_POINT = "attention.source"

DANGER: Literal["danger"] = "danger"
WARNING: Literal["warning"] = "warning"

# How far back a source looks for what failed and stays failed (a letter, a post): older
# ones are history nobody will send any more.
FAILURES_SHOWN = timedelta(days=30)

DEFAULT_ACTION = "attention.action.open"


class AttentionUnknown(Exception):
    """Raised by ``AttentionSource.troubles``: it cannot be said now whether there is a
    problem (the disk did not answer), so nothing is told and nothing is over."""


@dataclass(frozen=True)
class AttentionItem:
    """One thing to do.

    ``key`` names what the item is about and is unique within its source (the id of the
    membership). ``occurrence`` names the cause *as it is now*: whatever makes it another
    matter for the person belongs into it (the state "expiring" or "expired", the end
    date, the amount). An item somebody postponed or marked as solved stays aside while
    its occurrence is the same and is shown again when it changes, so leave out what
    changes by itself every day ("3 days left").
    """

    key: str
    occurrence: str
    # What happened: «Довідка закінчується».
    title: str
    # Whom or what it concerns: the athlete's name, the mailbox.
    subject: str = ""
    # One more short sentence, when the title says too little: «Борг 500 ₴».
    detail: str = ""
    # The day it is due by (or was: the past is shown as overdue).
    due: date | None = None
    # Since when it lasts, for what has no due day (a failure, an unanswered request).
    since: date | None = None
    tone: Literal["danger", "warning"] = WARNING
    # When the cause was last new, for items that stand for several events (three failed
    # notices, a conversation): a decision holds until something newer happens. One event
    # less (a notice sent again) is no news, which an ``occurrence`` could not tell.
    moment: datetime | None = None
    # The page where the person acts, and the words of the button (a locale key).
    href: str = ""
    action_key: str = DEFAULT_ACTION
    # The id of the athlete it is about, when it is about one: the page then says what
    # else waits about the same person. The viewer already sees each of those items.
    athlete_id: str = ""
    # For ``AttentionSource.troubles``. The problem is the whole installation's, not one
    # club's: it is told once and not in every club.
    installation: bool = False
    # The channel of notices that does not work ("email", "telegram"): the notice about it
    # goes by the others.
    channel: str = ""
    # The cause is there, but nothing is to be done just now (the family has written that
    # the athlete is not coming): the item is not shown, and what people decided about it
    # holds until it is shown again.
    quiet: bool = False


@dataclass
class AttentionQuery:
    """What a source answers with: the viewer, the club and the translator."""

    session: Session
    ctx: ClubContext
    perms: PermissionService
    t: Translator
    # A request nobody answered for this long waits for attention (the club's option
    # ``attention.request_hours``).
    unanswered_hours: int = 72
    _memo: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def today(self) -> date:
        return self.ctx.today()

    @property
    def unanswered_before(self) -> datetime:
        """What came before this moment and has no answer is an item."""
        return utcnow() - timedelta(hours=self.unanswered_hours)

    def day(self, moment: datetime) -> date:
        """The club's date of a stored moment, for ``since``."""
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        zone = self.ctx.zone or club_timezone(self.session, self.ctx.club_id)
        return moment.astimezone(zone).date()

    def once[T](self, key: str, make: Callable[[], T]) -> T:
        """``make()``, computed once per page for every source that asks with the same
        ``key`` (``"membership.rows"``): start the key with the module's name."""
        if key not in self._memo:
            self._memo[key] = make()
        value: T = self._memo[key]
        return value


@dataclass(frozen=True)
class AttentionSource:
    """One kind of items a module contributes."""

    # "<module>.<what>": stored with what people postponed, so it never changes.
    key: str
    # The heading of the group on the page.
    label_key: str
    items: Callable[[AttentionQuery], Iterable[AttentionItem]]
    icon: str = "alert"
    order: int = 100
    # Resources the viewer must all be able to read ("membership", "membership.payment").
    permissions: tuple[str, ...] = ()
    # Actions the viewer must all be allowed without a proposal ("tournament.update"): for
    # items that only wait for an answer, which a reader could not give.
    actions: tuple[str, ...] = ()
    # The same, but a viewer who may only propose the action is asked too.
    or_proposals: tuple[str, ...] = ()
    # The administrator's right (``app.core.rbac.admin_rights``) it needs, at "read".
    admin_right: str | None = None
    # The installation's own matters: the super-administrator's alone.
    superadmin_only: bool = False
    # What of the program itself does not work now: the owner is told by the channels he has
    # set up, once when it begins and once when it is over (``app/modules/attention/
    # troubles.py``). Same items or fewer than ``items``; their words leave the program, so
    # no names, addresses, paths or answers of a server.
    troubles: Callable[[AttentionQuery], Iterable[AttentionItem]] | None = None


def waits(source: AttentionSource) -> Callable[[Session, Actor], bool]:
    """``AdminTab.waiting`` of the page where the person acts on ``source``: whether it has
    any item now. The rights are the page's own: only a listed page is asked."""

    def ask(session: Session, actor: Actor) -> bool:
        assert actor.club_id is not None
        query = AttentionQuery(
            session,
            club_context(session, actor.club_id, actor),
            PermissionService(session, actor),
            get_translator(get_settings().default_locale),
        )
        return any(not item.quiet for item in source.items(query))

    return ask
