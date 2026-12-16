"""the text search of athletes holds the names only

Phones and e-mails are matched apart, only for viewers who may read contacts, so the
stored text drops them.

Revision ID: athletes_0006
Revises: athletes_0005
Create Date: 2026-12-14 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "athletes_0006"
down_revision: str | Sequence[str] | None = "athletes_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _fold(*parts: str | None) -> str:
    return " ".join(" ".join(p or "" for p in parts).casefold().split())[:800]


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, last_name, first_name, patronymic, nickname FROM athlete")
    ).all()
    for row in rows:
        bind.execute(
            sa.text("UPDATE athlete SET search_text = :t WHERE id = :id"),
            {"t": _fold(row.last_name, row.first_name, row.patronymic, row.nickname), "id": row.id},
        )


def downgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, last_name, first_name, patronymic, nickname, email, phone FROM athlete")
    ).all()
    for row in rows:
        text = _fold(row.last_name, row.first_name, row.patronymic, row.nickname, row.email)
        phone = (row.phone or "").lstrip("+")
        bind.execute(
            sa.text("UPDATE athlete SET search_text = :t WHERE id = :id"),
            {"t": _fold(text, phone), "id": row.id},
        )
