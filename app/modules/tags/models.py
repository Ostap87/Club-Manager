"""Tags («Мітки»): short words the club marks its athletes with («Збірна», «Новачок») to
find them in the list and to act on them together. The administrators keep the list of
tags; who may put them on athletes is the right ``athlete.tag``."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, TenantMixin, utcnow


class Tag(BusinessModel, Base):
    __tablename__ = "athlete_tag"

    name: Mapped[str] = mapped_column(String(40))
    color: Mapped[str] = mapped_column(String(16), default="slate")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    # Off: athletes keep it, it is not offered any more.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class TagLink(IdMixin, TenantMixin, Base):
    """A tag on an athlete. No history of its own: the change is written to the journal
    of the athlete, with the tags before and after (``TagService.change``)."""

    __tablename__ = "athlete_tag_link"
    __table_args__ = (Index("uq_athlete_tag_link", "athlete_id", "tag_id", unique=True),)

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    tag_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete_tag.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
