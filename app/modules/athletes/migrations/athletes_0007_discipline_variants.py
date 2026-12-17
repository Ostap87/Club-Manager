"""disciplines get variants: general «Grappling» with «Grappling Gi» and «Grappling No-Gi»

``discipline.parent_id`` points a variant to its general discipline (one level). Per club,
touching only what the club did not edit:

1. The built-in ``grappling`` row whose attire is still No-Gi becomes ``grappling_nogi``
   (same id, so athletes, groups, rank awards and weight categories stay attached). Its
   name and order follow the new defaults only while they are still the old defaults.
2. A ``grappling`` row whose attire the club changed keeps its code: it is the general one.
3. The missing rows of the three are inserted, active only if the old row was active and
   not deleted. A live row of the club's own (no code) with the same name is adopted instead.
   A moved No-Gi row whose name the club changed to that of the general row (or Gi) gets
   the new No-Gi name, so two rows never share a name.
4. The two variants point to the general row.
5. «Pankration» under its old default name gets the Ukrainian one.

A club without discipline rows is skipped: ``DisciplineService.ensure_defaults`` creates
them on first use. Running the data step again changes nothing.

Revision ID: athletes_0007
Revises: athletes_0006
Create Date: 2026-12-17 01:30:00
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

from app.core.db import utcnow
from app.core.ids import new_id

revision: str = "athletes_0007"
down_revision: str | Sequence[str] | None = "athletes_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies of the values of this revision (the code may change later).
GRAPPLING = "\u0413\u0440\u0435\u043f\u043b\u0456\u043d\u0433"
OLD_GRAPPLING_NAME = "Grappling (No-Gi)"
NEW_NOGI_NAME = f"{GRAPPLING} No-Gi"
OLD_PANKRATION_NAME = "Pankration"
NEW_PANKRATION_NAME = "\u041f\u0430\u043d\u043a\u0440\u0430\u0442\u0456\u043e\u043d"
OLD_ORDER, NOGI_ORDER = 20, 24
# code: name, attire, colour, order
NEW_ROWS: dict[str, tuple[str, str | None, str, int]] = {
    "grappling": (GRAPPLING, None, "emerald", 20),
    "grappling_gi": (f"{GRAPPLING} Gi", "gi", "teal", 22),
    "grappling_nogi": (NEW_NOGI_NAME, "nogi", "orange", 24),
}
VARIANTS = ("grappling_gi", "grappling_nogi")

DISCIPLINE = sa.table(
    "discipline",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("code", sa.String),
    sa.column("name", sa.String),
    sa.column("attire", sa.String),
    sa.column("color", sa.String),
    sa.column("sort_order", sa.Integer),
    sa.column("is_active", sa.Boolean),
    sa.column("parent_id", sa.String),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
D = DISCIPLINE.c


def _rows(bind: sa.Connection, club_id: str) -> dict[str, Any]:
    """Built-in rows of the club by code (the first one, should a code repeat)."""
    out: dict[str, Any] = {}
    rows = bind.execute(
        sa.select(DISCIPLINE)
        .where(D.club_id == club_id, D.code.in_([*NEW_ROWS, "pankration"]))
        .order_by(D.created_at, D.id)
    )
    for row in rows:
        out.setdefault(row.code, row)
    return out


def _update(bind: sa.Connection, row_id: str, now: datetime, **values: Any) -> None:
    bind.execute(DISCIPLINE.update().where(D.id == row_id).values(updated_at=now, **values))


def _clubs(bind: sa.Connection) -> list[str]:
    return list(bind.scalars(sa.select(D.club_id).distinct().order_by(D.club_id)))


def _fold(name: str | None) -> str:
    return " ".join((name or "").split()).casefold()


def _own_by_name(bind: sa.Connection, club_id: str) -> dict[str, Any]:
    """Live disciplines of the club without a code, by folded name (the oldest one)."""
    out: dict[str, Any] = {}
    rows = bind.execute(
        sa.select(DISCIPLINE)
        .where(D.club_id == club_id, D.code.is_(None), D.deleted_at.is_(None))
        .order_by(D.created_at, D.id)
    )
    for row in rows:
        out.setdefault(_fold(row.name), row)
    return out


def add_variants(bind: sa.Connection) -> None:
    """The data step of the upgrade. Idempotent.

    A live discipline of the club's own (no code) named like a missing built-in is adopted
    instead of inserting a second one with the same name, so its athletes join the family.
    """
    now = utcnow()
    for club_id in _clubs(bind):
        rows = _rows(bind, club_id)
        old = rows.get("grappling")
        if old is not None and old.attire == "nogi" and not any(v in rows for v in VARIANTS):
            values: dict[str, Any] = {"code": "grappling_nogi"}
            others = {_fold(n) for c, (n, *_) in NEW_ROWS.items() if c != "grappling_nogi"}
            if old.name == OLD_GRAPPLING_NAME or _fold(old.name) in others:
                # The club's name would clash with the general row (or Gi) inserted below.
                values["name"] = NEW_NOGI_NAME
            if old.sort_order == OLD_ORDER:
                values["sort_order"] = NOGI_ORDER
            _update(bind, old.id, now, **values)
            rows = _rows(bind, club_id)
        source = old if old is not None else rows.get("grappling_nogi")
        if source is not None:
            active = bool(source.is_active) and source.deleted_at is None
            own = _own_by_name(bind, club_id)
            for code, (name, attire, color, order) in NEW_ROWS.items():
                if code in rows:
                    continue
                adopted = own.pop(_fold(name), None)
                if adopted is not None:
                    _update(bind, adopted.id, now, code=code)
                else:
                    bind.execute(
                        DISCIPLINE.insert().values(
                            id=new_id(),
                            club_id=club_id,
                            code=code,
                            name=name,
                            attire=attire,
                            color=color,
                            sort_order=order,
                            is_active=active,
                            created_at=now,
                            updated_at=now,
                        )
                    )
            rows = _rows(bind, club_id)
        general = rows.get("grappling")
        if general is not None:
            for code in VARIANTS:
                variant = rows.get(code)
                if variant is not None and variant.parent_id is None:
                    _update(bind, variant.id, now, parent_id=general.id)
        pankration = rows.get("pankration")
        if pankration is not None and pankration.name == OLD_PANKRATION_NAME:
            _update(bind, pankration.id, now, name=NEW_PANKRATION_NAME)


def _referenced(bind: sa.Connection, discipline_id: str) -> bool:
    """Whether any row of another table points to the discipline."""
    inspector = sa.inspect(bind)
    for table in inspector.get_table_names():
        if table == "discipline":
            continue
        for fk in inspector.get_foreign_keys(table):
            if fk["referred_table"] != "discipline":
                continue
            column = sa.column(fk["constrained_columns"][0])
            stmt = sa.select(sa.literal(1)).select_from(sa.table(table, column))
            if bind.execute(stmt.where(column == discipline_id).limit(1)).first():
                return True
    return False


def remove_variants(bind: sa.Connection) -> None:
    """The data step of the downgrade: one ``grappling`` row again, as before.

    Of the general row and the No-Gi variant the older one is the club's original row and
    takes the code ``grappling`` back. The rows the upgrade inserted are deleted, unless
    something points to them or they were edited or adopted since: then they stay as the
    club's own disciplines (no code).
    """
    now = utcnow()
    for club_id in _clubs(bind):
        rows = _rows(bind, club_id)
        general, gi, nogi = (rows.get(c) for c in NEW_ROWS)
        if nogi is not None and (general is None or nogi.created_at < general.created_at):
            keeper, extras = nogi, [general, gi]
        else:
            keeper, extras = general, [gi, nogi]
        for extra in extras:
            if extra is None:
                continue
            # Delete only what the upgrade inserted and nobody touched since: an adopted row
            # was the club's own before (its updated_at moved past created_at).
            if _referenced(bind, extra.id) or extra.updated_at != extra.created_at:
                _update(bind, extra.id, now, code=None)
            else:
                bind.execute(DISCIPLINE.delete().where(D.id == extra.id))
        if keeper is not None and keeper.code == "grappling_nogi":
            values: dict[str, Any] = {"code": "grappling"}
            if keeper.name == NEW_NOGI_NAME:
                values["name"] = OLD_GRAPPLING_NAME
            if keeper.sort_order == NOGI_ORDER:
                values["sort_order"] = OLD_ORDER
            _update(bind, keeper.id, now, **values)
        pankration = rows.get("pankration")
        if pankration is not None and pankration.name == NEW_PANKRATION_NAME:
            _update(bind, pankration.id, now, name=OLD_PANKRATION_NAME)


def upgrade() -> None:
    with op.batch_alter_table("discipline", schema=None) as batch_op:
        batch_op.add_column(sa.Column("parent_id", sa.String(length=26), nullable=True))
        batch_op.create_index(batch_op.f("ix_discipline_parent_id"), ["parent_id"], unique=False)
        batch_op.create_foreign_key(
            batch_op.f("fk_discipline_parent_id_discipline"),
            "discipline",
            ["parent_id"],
            ["id"],
            ondelete="SET NULL",
        )
    add_variants(op.get_bind())


def downgrade() -> None:
    remove_variants(op.get_bind())
    with op.batch_alter_table("discipline", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_discipline_parent_id_discipline"), type_="foreignkey"
        )
        batch_op.drop_index(batch_op.f("ix_discipline_parent_id"))
        batch_op.drop_column("parent_id")
