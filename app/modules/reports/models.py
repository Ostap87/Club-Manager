"""Reports module tables."""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class ReportTemplate(BusinessModel, Base):
    """A saved report definition (dataset + filters + columns + sort), shared within a club."""

    __tablename__ = "report_template"
    __table_args__ = (Index("ix_report_template_club_dataset", "club_id", "dataset"),)

    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    dataset: Mapped[str] = mapped_column(String(64))
    # ReportState.to_dict(): {"filters": {...}, "columns": [...], "sort": str, "desc": bool}
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
