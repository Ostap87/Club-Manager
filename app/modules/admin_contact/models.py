"""A coach's message to the administrator of the installation (owner's decision of
19.12.2026). Every message is kept, sent or not, so nothing is lost when the mail does
not work."""

from __future__ import annotations

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel

SENT = "sent"
FAILED = "failed"


class AdminContactMessage(BusinessModel, Base):
    __tablename__ = "admin_contact_message"
    __table_args__ = (Index("ix_admin_contact_message_author", "author_user_id", "created_at"),)
    # Not in the club's change log at all: a coach may write about the club's own
    # administrators, who read that log. The text is free text about people, so it is
    # private there anyway, should the rule ever change.
    __audited__ = False
    __audit_private__ = frozenset({"subject", "text"})

    author_user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    # Kept as written: the account may be renamed or removed later.
    author_name: Mapped[str] = mapped_column(String(200), default="")
    subject: Mapped[str] = mapped_column(String(150), default="")
    text: Mapped[str] = mapped_column(Text)
    # SENT or FAILED (no mailer for the club, no address, or the mail server refused).
    status: Mapped[str] = mapped_column(String(16), default=FAILED)
