"""The club's own page ("Про клуб"): a short description, history and how to reach the
club. One row per club; the club's name itself lives in ``club.name``."""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class ClubInfo(BusinessModel, Base):
    __tablename__ = "club_info"
    __table_args__ = (UniqueConstraint("club_id"),)

    about: Mapped[str | None] = mapped_column(Text, nullable=True)
    history: Mapped[str | None] = mapped_column(Text, nullable=True)
    address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    phone2: Mapped[str | None] = mapped_column(String(64), nullable=True)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    # Links are stored as full https:// URLs (see ``service.normalize``).
    website: Mapped[str | None] = mapped_column(String(300), nullable=True)
    telegram: Mapped[str | None] = mapped_column(String(300), nullable=True)
    instagram: Mapped[str | None] = mapped_column(String(300), nullable=True)
    facebook: Mapped[str | None] = mapped_column(String(300), nullable=True)
    youtube: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Viber works by phone number, so this is a number, not a link.
    viber: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Who to contact: [{"name": ..., "role": ..., "phone": ...}], in the order entered.
    contacts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
