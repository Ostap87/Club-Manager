"""athlete: parents / guardians block (up to two), the coach's mark moves onto it

``athlete_parent`` holds up to two parents or guardians of an athlete: name, relation
(mother / father / guardian / other), phone, e-mail, Telegram and the coach's
«підтверджено» mark that ``athletes_0008`` kept on the athlete row
(``emergency_verified_at`` / ``emergency_verified_by``).

Data step: the emergency contact of an athlete becomes the first parent entry when it
is one, that is when the contact was confirmed (only a parent's number was ever
confirmed), the athlete is a minor today, or the relationship reads as a parent or a
guardian. The mark goes with it; the phone is stored in E.164 and the name with its
whitespace collapsed, as the forms do. The emergency contact itself stays as it is.

Downgrade: the mark goes back to the athlete when the first entry's phone is still the
emergency phone; an athlete without an emergency contact gets the first entry as one.
Other entries (a second parent, e-mail, Telegram) are lost.

Revision ID: athletes_0009
Revises: athletes_0008
Create Date: 2026-12-19 10:00:00
"""

from collections.abc import Sequence
from datetime import date

import phonenumbers
import sqlalchemy as sa
from alembic import op

from app.core import timezones
from app.core.clock import local_now_in
from app.core.db import utcnow
from app.core.ids import new_id

revision: str = "athletes_0009"
down_revision: str | Sequence[str] | None = "athletes_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies of the values of this revision (the code may change later).
RELATION_PREFIXES: dict[str, tuple[str, ...]] = {
    "mother": ("мат", "мам", "неньк", "mother", "mom", "mum", "mam"),
    "father": ("бат", "тат", "пап", "father", "dad"),
    "guardian": ("опік", "піклув", "guardian"),
}
RELATION_WORDS = {"mother": "мати", "father": "батько", "guardian": "опікун"}


def relation_of(text: str | None) -> str | None:
    """mother / father / guardian / other of a free-text relationship (None: empty)."""
    word = (text or "").strip().casefold()
    if not word:
        return None
    for relation, prefixes in RELATION_PREFIXES.items():
        if word.startswith(prefixes):
            return relation
    return "other"


def phone_of(raw: str | None) -> str | None:
    """E.164 of a stored phone (frozen ``normalize_phone``, region UA). A number that
    does not parse stays as it was written: a migration does not drop data."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        num = phonenumbers.parse(raw, "UA")
    except phonenumbers.NumberParseException:
        return raw[:32]
    if not phonenumbers.is_valid_number(num):
        return raw[:32]
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)


def name_of(raw: str | None) -> str | None:
    """A name with its whitespace collapsed (as the forms store it)."""
    return " ".join((raw or "").split())[:200] or None


ATHLETE = sa.table(
    "athlete",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("birth_date", sa.Date),
    sa.column("emergency_name", sa.String),
    sa.column("emergency_relationship", sa.String),
    sa.column("emergency_phone", sa.String),
    sa.column("emergency_verified_at", sa.DateTime(timezone=True)),
    sa.column("emergency_verified_by", sa.String),
)
A = ATHLETE.c
PARENT = sa.table(
    "athlete_parent",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("athlete_id", sa.String),
    sa.column("position", sa.Integer),
    sa.column("name", sa.String),
    sa.column("relation", sa.String),
    sa.column("phone", sa.String),
    sa.column("verified_at", sa.DateTime(timezone=True)),
    sa.column("verified_by", sa.String),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
P = PARENT.c


def _minor(birth: date | None, today: date) -> bool:
    if birth is None:
        return False
    age = today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))
    return age < 18


def copy_parents(bind: sa.Connection, today: date) -> None:
    """The data step of the upgrade: emergency contacts that are a parent's become the
    first parent entry. Idempotent (an athlete with an entry is skipped)."""
    now = utcnow()
    done = set(bind.scalars(sa.select(P.athlete_id).distinct()))
    # Read everything first: inserting while a cursor is open is not portable.
    rows = bind.execute(
        sa.select(ATHLETE).where(A.emergency_phone.is_not(None) | A.emergency_name.is_not(None))
    ).all()
    for row in rows:
        name, phone = name_of(row.emergency_name), phone_of(row.emergency_phone)
        if row.id in done or not (name or phone):
            continue
        relation = relation_of(row.emergency_relationship)
        verified = row.emergency_verified_at is not None
        if not (verified or _minor(row.birth_date, today) or relation in RELATION_WORDS):
            continue
        bind.execute(
            PARENT.insert().values(
                id=new_id(),
                club_id=row.club_id,
                athlete_id=row.id,
                position=0,
                name=name,
                relation=relation,
                phone=phone,
                verified_at=row.emergency_verified_at,
                verified_by=row.emergency_verified_by,
                created_at=now,
                updated_at=now,
            )
        )


def restore_marks(bind: sa.Connection) -> None:
    """The data step of the downgrade (the athlete columns are back, still empty)."""
    rows = bind.execute(
        sa.select(PARENT, A.emergency_name, A.emergency_phone)
        .join(ATHLETE, A.id == P.athlete_id)
        .where(P.deleted_at.is_(None))
        .order_by(P.athlete_id, P.position)
    ).all()
    seen: set[str] = set()
    for row in rows:
        if row.athlete_id in seen:
            continue
        seen.add(row.athlete_id)
        values: dict[str, object] = {}
        if not row.emergency_name and not row.emergency_phone:
            values = {
                "emergency_name": row.name,
                "emergency_relationship": RELATION_WORDS.get(row.relation or ""),
                "emergency_phone": row.phone,
            }
        if row.verified_at is not None and row.phone == phone_of(
            str(values.get("emergency_phone") or row.emergency_phone or "")
        ):
            values["emergency_verified_at"] = row.verified_at
            values["emergency_verified_by"] = row.verified_by
        if values:
            bind.execute(ATHLETE.update().where(A.id == row.athlete_id).values(**values))


def upgrade() -> None:
    op.create_table(
        "athlete_parent",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=True),
        sa.Column("relation", sa.String(length=16), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("telegram", sa.String(length=64), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by", sa.String(length=26), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_athlete_parent_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_athlete_parent_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_athlete_parent")),
    )
    with op.batch_alter_table("athlete_parent", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_athlete_parent_athlete_id"), ["athlete_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_athlete_parent_club_id"), ["club_id"], unique=False)
    # The installation's day: a frozen migration does not read the clubs' options.
    copy_parents(op.get_bind(), local_now_in(timezones.installation_zone()).date())
    with op.batch_alter_table("athlete", schema=None) as batch_op:
        batch_op.drop_column("emergency_verified_by")
        batch_op.drop_column("emergency_verified_at")


def downgrade() -> None:
    with op.batch_alter_table("athlete", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("emergency_verified_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("emergency_verified_by", sa.String(26), nullable=True))
    restore_marks(op.get_bind())
    with op.batch_alter_table("athlete_parent", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_athlete_parent_club_id"))
        batch_op.drop_index(batch_op.f("ix_athlete_parent_athlete_id"))
    op.drop_table("athlete_parent")
