"""Athletes module tables."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel, IdMixin, TenantMixin, utcnow


class AthleteStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    LEFT = "left"


class Sex(StrEnum):
    MALE = "male"
    FEMALE = "female"


class Attire(StrEnum):
    GI = "gi"
    NOGI = "nogi"


athlete_discipline = Table(
    "athlete_discipline",
    Base.metadata,
    Column(
        "athlete_id", String(26), ForeignKey("athlete.id", ondelete="CASCADE"), primary_key=True
    ),
    Column(
        "discipline_id",
        String(26),
        ForeignKey("discipline.id", ondelete="RESTRICT"),
        primary_key=True,
        index=True,
    ),
)


class AgeGroupDef(BusinessModel, Base):
    """Per-club age group (Settings -> Age groups). Built-ins carry a code."""

    __tablename__ = "age_group"
    # One row per built-in group and club (custom groups have no code).
    __table_args__ = (Index("uq_age_group_club_code", "club_id", "code", unique=True),)

    code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    min_age: Mapped[int] = mapped_column(Integer, default=0)
    max_age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Discipline(BusinessModel, Base):
    """Per-club reference data. Jiu-jitsu is always split into Gi and No-Gi entries.

    A discipline may be a variant of another one (``parent``), one level deep: choosing the
    general discipline in a filter also finds the athletes of its variants.
    """

    __tablename__ = "discipline"

    name: Mapped[str] = mapped_column(String(100))
    # Stable code of a built-in discipline (mma, grappling, grappling_gi, grappling_nogi,
    # bjj_gi, bjj_nogi, pankration); NULL for admin-added ones. Other modules (e.g. rank
    # scales, federations) look disciplines up by code.
    code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attire: Mapped[str | None] = mapped_column(String(8), nullable=True)
    color: Mapped[str] = mapped_column(String(16), default="slate")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Set for the built-in variants only; not editable on the reference page.
    parent_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), nullable=True, index=True
    )
    parent: Mapped[Discipline | None] = relationship(remote_side="Discipline.id")


class IdDocType(StrEnum):
    PASSPORT_BOOK = "passport_book"
    ID_CARD = "id_card"
    FOREIGN = "foreign"


member_club_coach = Table(
    "member_club_coach",
    Base.metadata,
    Column(
        "member_club_id",
        String(26),
        ForeignKey("member_club.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "user_id",
        String(26),
        ForeignKey("user.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    ),
)


class MemberClub(BusinessModel, Base):
    """A club / branch whose athletes are kept in this installation (data, not code).

    Distinct from the tenant (``club``): one installation can hold the athletes of several
    friendly clubs, shown as tabs and filters. Coaches can be limited to some of them.
    """

    __tablename__ = "member_club"

    name: Mapped[str] = mapped_column(String(120))
    short_name: Mapped[str | None] = mapped_column(String(40), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    color: Mapped[str] = mapped_column(String(16), default="blue")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)

    @property
    def label(self) -> str:
        return self.short_name or self.name


class Athlete(BusinessModel, Base):
    __tablename__ = "athlete"
    # Derived search helpers are not business data.
    __audit_exclude__ = frozenset({"search_text", "sort_name", "photo_thumb_key"})
    __audit_private__ = frozenset({"notes"})
    __table_args__ = (
        Index("ix_athlete_club_sort", "club_id", "sort_name"),
        Index("ix_athlete_club_status", "club_id", "status"),
    )

    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    patronymic: Mapped[str | None] = mapped_column(String(100), nullable=True)
    nickname: Mapped[str | None] = mapped_column(String(100), nullable=True)
    birth_date: Mapped[date] = mapped_column(Date)
    sex: Mapped[str | None] = mapped_column(String(8), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=AthleteStatus.ACTIVE.value)
    joined_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    weight_class_target: Mapped[str | None] = mapped_column(String(32), nullable=True)
    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="SET NULL"), nullable=True, index=True
    )

    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)  # E.164
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    # How the person likes to be reached, in the person's order (app/core/contact_ways.py).
    contact_ways: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    emergency_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    emergency_relationship: Mapped[str | None] = mapped_column(String(100), nullable=True)
    emergency_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)

    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    consent_given: Mapped[bool] = mapped_column(Boolean, default=False)
    consent_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    consent_doc_key: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Personal documents (own permission resource "athlete.identity").
    id_doc_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    id_doc_series: Mapped[str | None] = mapped_column(String(16), nullable=True)
    id_doc_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    id_doc_issued_by: Mapped[str | None] = mapped_column(String(300), nullable=True)
    id_doc_issued_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    id_doc_valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    id_doc_record_no: Mapped[str | None] = mapped_column(String(32), nullable=True)  # UNZR
    tax_number: Mapped[str | None] = mapped_column(String(16), nullable=True)  # RNOKPP
    birth_cert_series: Mapped[str | None] = mapped_column(String(16), nullable=True)
    birth_cert_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    birth_cert_issued_by: Mapped[str | None] = mapped_column(String(300), nullable=True)
    birth_cert_issued_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    sport_passport_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sport_passport_issued_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    photo_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    photo_thumb_key: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Cache of the latest weight entry (kept in sync by the service).
    current_weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1), nullable=True)

    # Case-folded helpers: SQLite's LIKE/ORDER BY don't fold Cyrillic.
    search_text: Mapped[str] = mapped_column(String(800), default="")
    sort_name: Mapped[str] = mapped_column(String(300), default="")

    disciplines: Mapped[list[Discipline]] = relationship(
        secondary=athlete_discipline, lazy="selectin", order_by="Discipline.sort_order"
    )
    member_club: Mapped[MemberClub | None] = relationship(lazy="selectin")
    # Every row, removed ones too (soft delete); ``parents`` gives the live ones.
    parent_rows: Mapped[list[AthleteParent]] = relationship(
        lazy="selectin",
        order_by="AthleteParent.position",
        cascade="all, delete-orphan",
        back_populates="athlete",
    )

    @property
    def parents(self) -> list[AthleteParent]:
        """The parents / guardians (at most two), in their order."""
        return [p for p in self.parent_rows if p.deleted_at is None]

    @property
    def live_club(self) -> MemberClub | None:
        """The member club the athlete is in. A deleted club counts as none: the athlete
        is "without a club" until the club is restored or another one is chosen."""
        club = self.member_club
        return club if club is not None and club.deleted_at is None else None

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.last_name, self.first_name, self.patronymic) if p)

    @property
    def short_name(self) -> str:
        return f"{self.last_name} {self.first_name}"

    @property
    def initials(self) -> str:
        return (self.first_name[:1] + self.last_name[:1]).upper()


class ParentRelation(StrEnum):
    MOTHER = "mother"
    FATHER = "father"
    GUARDIAN = "guardian"
    OTHER = "other"


MAX_PARENTS = 2


class AthleteParent(BusinessModel, Base):
    """A parent or guardian of the athlete (at most two live ones), part of the
    athlete's contacts (``athlete.contacts``). A coach or an administrator who phoned
    the number or met the parents marks it confirmed (``verified_*``)."""

    __tablename__ = "athlete_parent"

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    relation: Mapped[str | None] = mapped_column(String(16), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)  # E.164
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    telegram: Mapped[str | None] = mapped_column(String(64), nullable=True)  # without "@"
    contact_ways: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Cleared automatically when the name or phone changes (see the listener below).
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(26), nullable=True)

    athlete: Mapped[Athlete] = relationship(back_populates="parent_rows")


def _reset_parent_verification(
    target: AthleteParent, value: object, oldvalue: object, _i: object
) -> object:
    """Any change of the parent's name or phone (form, API, approved proposal, import)
    voids the confirmation: the new number has not been checked by anyone."""
    if value != oldvalue and (target.verified_at is not None or target.verified_by is not None):
        target.verified_at = None
        target.verified_by = None
    return value


for _attr in (AthleteParent.phone, AthleteParent.name):
    event.listen(_attr, "set", _reset_parent_verification, active_history=True, retval=True)


class WeightEntry(BusinessModel, Base):
    __tablename__ = "athlete_weight"
    __audit_private__ = frozenset({"note"})
    __table_args__ = (Index("ix_athlete_weight_athlete_date", "athlete_id", "measured_on"),)

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    measured_on: Mapped[date] = mapped_column(Date)
    weight_kg: Mapped[Decimal] = mapped_column(Numeric(5, 1))
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)


athlete_share_target = Table(
    "athlete_share_target",
    Base.metadata,
    Column(
        "share_id",
        String(26),
        ForeignKey("athlete_share.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "member_club_id",
        String(26),
        ForeignKey("member_club.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    ),
)

athlete_share_athlete = Table(
    "athlete_share_athlete",
    Base.metadata,
    Column(
        "share_id",
        String(26),
        ForeignKey("athlete_share.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "athlete_id",
        String(26),
        ForeignKey("athlete.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    ),
)


class AthleteShare(BusinessModel, Base):
    """A coach of one member club lets other member clubs see some of its athletes.

    Recipients get read-only access to exactly the listed ``fields`` (report column keys)
    of either every athlete of the source club or the selected ones. Athletes who move to
    another club drop out of the share automatically.
    """

    __tablename__ = "athlete_share"

    title: Mapped[str] = mapped_column(String(120))
    from_member_club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="CASCADE"), index=True
    )
    all_athletes: Mapped[bool] = mapped_column(Boolean, default=False)
    # Comma-separated report column keys.
    fields: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    from_club: Mapped[MemberClub] = relationship(lazy="selectin")
    targets: Mapped[list[MemberClub]] = relationship(
        secondary=athlete_share_target, lazy="selectin", order_by="MemberClub.sort_order"
    )
    athletes: Mapped[list[Athlete]] = relationship(
        secondary=athlete_share_athlete, lazy="selectin", order_by="Athlete.sort_name"
    )

    @property
    def field_keys(self) -> list[str]:
        return [f for f in self.fields.split(",") if f]

    def is_live(self, today: date) -> bool:
        return (
            self.is_active
            and self.deleted_at is None
            and (self.expires_on is None or self.expires_on >= today)
        )


class AthleteBasketItem(IdMixin, TenantMixin, Base):
    """An athlete a user picked for their next CSV ("the selection"). Personal: nobody
    else sees it, and it holds no data of its own."""

    __tablename__ = "athlete_basket_item"
    __table_args__ = (
        Index("uq_athlete_basket_item", "user_id", "club_id", "athlete_id", unique=True),
    )

    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
