"""Coaches write to the administrator of the installation (owner's decision of
19.12.2026).

Who writes: a coach-tier person of the club (head coach, coach, assistant), also one the
super-administrator gave the administrator's powers; never an administrator, an account
of an athlete or a parent, nor the super-administrator himself. Who receives: the
super-administrator, in the program. The page never names him, his role or his address:
it says "the administrator".

Nothing is mailed (decision of 20.12.2026): the installation has no mail of its
own, and the club's mail account would keep a copy, with the super-administrator's
address, in a mailbox the club's administrator reads. Every message is stored
(``AdminContactMessage``) and read on the inbox page; ``AdminContactReceived`` lets the
notifications module, when it is on, tell the super-administrator in the application.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import COACH_CLUB_ROLES, Club, User
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound
from app.modules.admin_contact.events import AdminContactReceived
from app.modules.admin_contact.models import SENT, AdminContactMessage

PATH = "/contact-admin"
INBOX_PATH = f"{PATH}/inbox"
SUBJECT_MAX = 150
TEXT_MAX = 4000
# Messages a person may leave in an hour.
HOURLY_LIMIT = 5
INBOX_PAGE = 200
COACH_ROLES = tuple(r.value for r in COACH_CLUB_ROLES)


class TooMany(ValidationFailed):
    """The hourly limit is reached (the API answers 429)."""

    def __init__(self) -> None:
        super().__init__({"_": "admin_contact.error.too_many"})


def may_write(actor: Actor) -> bool:
    """A coach of the club, with or without the administrator's powers."""
    return (
        actor.user_id is not None
        and not actor.is_superadmin
        and actor.club_role is not None
        and actor.club_role.value in COACH_ROLES
    )


def require_writer(actor: Actor) -> None:
    if not may_write(actor):
        raise PermissionDenied("admin_contact")


def require_superadmin(actor: Actor) -> None:
    """The stored messages are the super-administrator's alone; for anybody else the
    page does not exist."""
    if not actor.is_superadmin:
        raise NotFound()


def clean(raw: Any) -> tuple[str, str]:
    """(subject, text) from the form or the API, or ``ValidationFailed``."""
    data = raw if isinstance(raw, dict) else {}
    subject = " ".join(str(data.get("subject") or "").split())
    text = str(data.get("text") or "").replace("\r\n", "\n").strip()
    errors: dict[str, str] = {}
    if len(subject) > SUBJECT_MAX:
        errors["subject"] = "admin_contact.error.subject_long"
    if not text:
        errors["text"] = "admin_contact.error.text_required"
    elif len(text) > TEXT_MAX:
        errors["text"] = "admin_contact.error.text_long"
    if errors:
        raise ValidationFailed(errors)
    return subject, text


@dataclass(frozen=True)
class InboxRow:
    created_at: datetime
    author_name: str
    club_name: str
    subject: str
    text: str


class AdminContactService:
    def __init__(self, session: Session, ctx: ClubContext, settings: Settings) -> None:
        self.session = session
        self.ctx = ctx
        self.settings = settings

    def _sent_lately(self, user_id: str) -> int:
        since = utcnow() - timedelta(hours=1)
        return int(
            self.session.scalar(
                select(func.count(AdminContactMessage.id)).where(
                    AdminContactMessage.author_user_id == user_id,
                    AdminContactMessage.created_at >= since,
                )
            )
            or 0
        )

    def send(self, raw: Any) -> AdminContactMessage:
        """Store the actor's message; after the commit ``AdminContactReceived`` is
        dispatched (the in-app notice). The caller commits. Raises
        ``PermissionDenied`` (not a coach), ``ValidationFailed`` (the form) and
        ``TooMany`` (the hourly limit)."""
        actor = self.ctx.actor
        require_writer(actor)
        assert actor.user_id is not None
        subject, text = clean(raw)
        if self._sent_lately(actor.user_id) >= HOURLY_LIMIT:
            raise TooMany()
        author = self.session.get(User, actor.user_id)
        if author is None:
            raise PermissionDenied("admin_contact")
        message = AdminContactMessage(
            club_id=self.ctx.club_id,
            author_user_id=author.id,
            author_name=author.display_name,
            subject=subject,
            text=text,
            status=SENT,
        )
        self.session.add(message)
        self.session.flush()
        bus.publish(
            self.session,
            AdminContactReceived(
                club_id=self.ctx.club_id, actor_id=author.id, message_id=message.id
            ),
        )
        return message

    def inbox(self) -> list[InboxRow]:
        """Every club's messages, newest first: the super-administrator's page only."""
        require_superadmin(self.ctx.actor)
        rows = self.session.execute(
            select(AdminContactMessage, Club.name)
            .join(Club, Club.id == AdminContactMessage.club_id)
            .where(AdminContactMessage.deleted_at.is_(None))
            .order_by(AdminContactMessage.created_at.desc(), AdminContactMessage.id.desc())
            .limit(INBOX_PAGE)
        ).all()
        return [InboxRow(m.created_at, m.author_name, club, m.subject, m.text) for m, club in rows]
