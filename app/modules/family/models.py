"""Relationships between athletes of the club: the code one side shows to the other, and
the relation itself. A relation is ended, never deleted."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel

# The state of a code: it waits for the other side; answered; a newer one took its place.
OPEN, AGREED, REFUSED, REPLACED = "open", "agreed", "refused", "replaced"
# The state of a relation: both sides agreed and the staff has not looked yet; confirmed;
# the staff said no; a side took it back before the answer; it was confirmed and is over.
WAITING, CONFIRMED, DECLINED, WITHDRAWN, ENDED = (
    "waiting",
    "confirmed",
    "declined",
    "withdrawn",
    "ended",
)
LIVE = (WAITING, CONFIRMED)
LIVE_SQL = "status IN ('waiting', 'confirmed') AND deleted_at IS NULL"


class FamilyInvite(BusinessModel, Base):
    """Scan this: you are my father. Lives ten minutes and works once; only the hash of
    what the QR code says is kept."""

    __tablename__ = "family_invite"
    __audit_exclude__ = frozenset({"token_hash"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    # Who the other person is to ``athlete_id`` (``rules.CHOICES``).
    choice: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12), default=OPEN)
    # Kept as written: the account may be renamed or removed later.
    author_name: Mapped[str] = mapped_column(String(200), default="")


class FamilyRelation(BusinessModel, Base):
    """One relation of two athletes. Of a parent and a child, ``athlete_id`` is always the
    child and ``other_id`` the parent, whoever asked; ``kind`` says who the other is."""

    __tablename__ = "family_relation"
    __table_args__ = (
        # Two people have one relation at most (the service says so in words first).
        Index(
            "ux_family_relation_live",
            "pair",
            unique=True,
            sqlite_where=text(LIVE_SQL),
            postgresql_where=text(LIVE_SQL),
        ),
    )
    __audit_exclude__ = frozenset({"pair", "access_link_id", "access_allowed", "child_alone"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    other_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))  # rules.KINDS
    # Both ids in order: the same two people, whichever side each is on.
    pair: Mapped[str] = mapped_column(String(53))
    status: Mapped[str] = mapped_column(String(12), default=WAITING, index=True)
    asked_name: Mapped[str] = mapped_column(String(200), default="")
    agreed_name: Mapped[str] = mapped_column(String(200), default="")
    decided_name: Mapped[str] = mapped_column(String(200), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A guardian less than 16 years older: the staff said that it is so.
    age_checked: Mapped[bool] = mapped_column(Boolean, default=False)
    # An administrator said that the documents were seen (``options.BY_ADMIN``): who and when
    # are ``decided_name`` and ``decided_at``. Nothing of the documents is kept.
    documents_seen: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # A child under 18 asked or agreed by an own account: no parent of theirs spoke.
    child_alone: Mapped[bool] = mapped_column(Boolean, default=False)
    # The staff's word on the child's cabinet: yes from whoever confirmed with the right to
    # open cabinets; no once it was closed by hand.
    access_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    # The access to the child's cabinet that this relation gave (and takes away). Empty:
    # none was given, or the parent had it already.
    access_link_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("portal_link.id", ondelete="SET NULL"), nullable=True
    )


def pair_of(one: str, two: str) -> str:
    return ":".join(sorted((one, two)))
