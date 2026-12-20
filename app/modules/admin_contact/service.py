"""Coaches write to the administrator of the installation (owner's decision of
19.12.2026).

Who writes: a coach-tier person of the club (head coach, coach, assistant), also one the
super-administrator gave the administrator's powers; never an administrator, an account
of an athlete or a parent, nor the super-administrator himself. Who receives: the
super-administrator, by e-mail to his account's address. The page never names him, his
role or his address: it says "the administrator".

Every message is stored (``AdminContactMessage``) before it is mailed, sent or not: a
club without mail, a super-administrator without an address or a refused delivery
leaves it ``failed`` and the coach is told so, never that it went. The letter goes
through the club's mailer (``app.core.mailer``); a ``Mailer`` takes no Reply-To, so the
coach's own address (if the account has one) is written in the letter instead.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.mailer import mailer_for
from app.core.models import COACH_CLUB_ROLES, Club, User
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound
from app.modules.admin_contact.models import FAILED, SENT, AdminContactMessage

log = logging.getLogger("scm.admin_contact")

PATH = "/contact-admin"
INBOX_PATH = f"{PATH}/inbox"
SUBJECT_MAX = 150
TEXT_MAX = 4000
# Messages a person may leave in an hour, sent or not.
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
    status: str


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

    def _recipients(self) -> list[str]:
        addresses = self.session.scalars(
            select(User.email).where(
                User.is_superadmin.is_(True),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
                User.email.is_not(None),
            )
        )
        return sorted({a for a in addresses if a})

    def _letter(self, author: User, subject: str, text: str) -> tuple[str, str]:
        t = get_translator(self.settings.default_locale)
        club = self.session.get(Club, self.ctx.club_id)
        club_name = club.name if club else ""
        name = author.display_name
        title = (
            t.gettext("admin_contact.mail.subject", subject=subject)
            if subject
            else t.gettext("admin_contact.mail.subject_empty", name=name)
        )
        lines = [t.gettext("admin_contact.mail.intro", name=name, club=club_name)]
        if author.email:
            lines.append(t.gettext("admin_contact.mail.email", email=author.email))
        else:
            lines.append(t.gettext("admin_contact.mail.no_email"))
        if subject:
            lines.append(t.gettext("admin_contact.mail.subject_line", subject=subject))
        lines += ["", text, ""]
        if self.settings.public_url:
            link = f"{self.settings.public_url.rstrip('/')}{INBOX_PATH}"
            lines.append(t.gettext("admin_contact.mail.inbox", link=link))
        return title, "\n".join(lines).rstrip() + "\n"

    def _deliver(self, author: User, subject: str, text: str) -> bool:
        """Mail the message to the super-administrator; False when it did not go. Never
        raises and never logs an address or the text."""
        try:
            mailer = mailer_for(self.session, self.settings, self.ctx.club_id)
            recipients = self._recipients()
            if mailer is None or not recipients:
                return False
            title, body = self._letter(author, subject, text)
            sent = [
                mailer.send(self.session, self.settings, self.ctx.club_id, to, title, body)
                for to in recipients
            ]
            return any(sent)
        except Exception:  # a mail problem must never surface as an error page
            log.exception("A message to the administrator could not be mailed")
            return False

    def send(self, raw: Any) -> AdminContactMessage:
        """Store the actor's message and mail it. The caller commits. Raises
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
            status=FAILED,
        )
        self.session.add(message)
        self.session.flush()
        if self._deliver(author, subject, text):
            message.status = SENT
        else:
            log.warning("A message to the administrator was kept without being mailed")
        self.session.flush()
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
        return [
            InboxRow(m.created_at, m.author_name, club, m.subject, m.text, m.status)
            for m, club in rows
        ]
