"""Pydantic schemas for the athletes JSON API.

Input is deliberately loose (strings): the service does the real validation and
normalization so the web form and the API share one set of rules.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from app.modules.athletes.history import History

WAYS_HELP = (
    "How it is convenient to reach the person, the best first, at most three of: phone, viber, "
    "whatsapp, telegram, email, in_app. A way whose number or address is empty is dropped."
)


class ParentIn(BaseModel):
    """A parent or guardian. The coach's confirmation is not input: it is set only by
    `POST /athletes/{id}/parents/{parent_id}/verify`."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    relation: str | None = Field(default=None, description="mother | father | guardian | other")
    phone: str | None = None
    email: str | None = None
    telegram: str | None = Field(default=None, description="Telegram username (without @)")
    contact_ways: list[str] | None = Field(
        default=None,
        description=WAYS_HELP + " Left out: those of the parent with the same phone stay.",
    )


class ParentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    position: int
    name: str | None = None
    relation: str | None = None
    phone: str | None = None
    email: str | None = None
    telegram: str | None = None
    contact_ways: list[str] | None = None
    verified_at: datetime | None = Field(
        default=None, description="When a coach/admin confirmed the contact"
    )
    verified_by: str | None = Field(default=None, description="User id who confirmed it")


class AthleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    last_name: str | None = None
    first_name: str | None = None
    patronymic: str | None = None
    nickname: str | None = None
    birth_date: str | None = Field(default=None, description="ISO date YYYY-MM-DD")
    sex: str | None = Field(default=None, description="male | female | empty")
    status: str | None = Field(default=None, description="active | paused | left")
    joined_date: str | None = None
    disciplines: list[str] | None = Field(default=None, description="Discipline ids")
    weight_class_target: str | None = None
    member_club: str | None = Field(default=None, description="Member club id")
    phone: str | None = None
    email: str | None = None
    contact_ways: list[str] | None = Field(default=None, description=WAYS_HELP)
    address: str | None = None
    emergency_name: str | None = None
    emergency_relationship: str | None = None
    emergency_phone: str | None = None
    parents: list[ParentIn] | None = Field(
        default=None,
        description="Parents / guardians, at most two. A list replaces the current entries; "
        "[] removes them all; null (or leaving the field out) changes nothing.",
    )
    notes: str | None = None
    consent_given: bool | None = None
    consent_date: str | None = None
    id_doc_type: str | None = Field(default=None, description="passport_book | id_card | foreign")
    id_doc_series: str | None = None
    id_doc_number: str | None = None
    id_doc_issued_by: str | None = None
    id_doc_issued_on: str | None = None
    id_doc_valid_until: str | None = None
    id_doc_record_no: str | None = Field(default=None, description="UNZR record number")
    tax_number: str | None = Field(default=None, description="RNOKPP, 10 digits")
    birth_cert_series: str | None = None
    birth_cert_number: str | None = None
    birth_cert_issued_by: str | None = None
    birth_cert_issued_on: str | None = None
    sport_passport_number: str | None = None
    sport_passport_issued_on: str | None = None
    weight_kg: str | None = Field(default=None, description="Initial weight (create only)")


class AthleteOut(BaseModel):
    """Fields the caller may not read are omitted (not null)."""

    id: str
    age: int
    minor: bool
    deleted: bool
    has_photo: bool
    updated_at: datetime | None = None
    last_name: str | None = None
    first_name: str | None = None
    patronymic: str | None = None
    nickname: str | None = None
    birth_date: str | None = None
    sex: str | None = None
    status: str | None = None
    joined_date: str | None = None
    disciplines: list[str] | None = None
    weight_class_target: str | None = None
    member_club: str | None = Field(default=None, description="Member club id")
    current_weight_kg: Decimal | None = None
    phone: str | None = None
    email: str | None = None
    contact_ways: list[str] | None = None
    address: str | None = None
    emergency_name: str | None = None
    emergency_relationship: str | None = None
    emergency_phone: str | None = None
    parents: list[ParentOut] | None = None
    notes: str | None = None
    consent_given: bool | None = None
    consent_date: str | None = None
    has_consent_doc: bool | None = None
    id_doc_type: str | None = None
    id_doc_series: str | None = None
    id_doc_number: str | None = None
    id_doc_issued_by: str | None = None
    id_doc_issued_on: str | None = None
    id_doc_valid_until: str | None = None
    id_doc_record_no: str | None = None
    tax_number: str | None = None
    birth_cert_series: str | None = None
    birth_cert_number: str | None = None
    birth_cert_issued_by: str | None = None
    birth_cert_issued_on: str | None = None
    sport_passport_number: str | None = None
    sport_passport_issued_on: str | None = None


class DuplicateOut(BaseModel):
    """An athlete the new or changed record may be a duplicate of."""

    id: str
    name: str
    birth_date: date
    member_club: str | None = Field(description="The member club's name")
    matched_by: list[str] = Field(description="phone | email | name (with the birth date)")
    deleted: bool = Field(description="Administrators only: POST /athletes/{id}/restore")
    url: str


class DuplicatesOut(BaseModel):
    detail: str = Field(examples=["possible_duplicate"])
    duplicates: list[DuplicateOut]
    hidden_match: bool = Field(
        description="There is a match the caller may not see: ask the administrator"
    )


class AthletePage(BaseModel):
    items: list[AthleteOut]
    total: int
    page: int
    size: int


class ProposalOut(BaseModel):
    """Returned with HTTP 202 when (part of) a change went to admin approval."""

    change_id: str
    status: str
    applied: list[str]
    proposed: list[str]
    athlete_id: str | None = None


class WeightIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    measured_on: str | None = None
    weight_kg: str
    note: str = ""


class WeightOut(BaseModel):
    id: str
    measured_on: date
    weight_kg: Decimal
    note: str | None = None


class DisciplineOut(BaseModel):
    id: str
    name: str
    code: str | None
    attire: str | None
    color: str
    sort_order: int
    is_active: bool
    parent_id: str | None = Field(
        default=None, description="General discipline this one is a variant of"
    )


class MemberClubOut(BaseModel):
    id: str
    name: str
    short_name: str | None
    city: str | None
    color: str
    sort_order: int
    is_active: bool


class HistoryLineOut(BaseModel):
    on: date
    kind: str
    text: str
    note: str
    href: str | None = Field(description="A page the caller can open; null: there is none")


class HistoryOut(BaseModel):
    kinds: list[str] = Field(description="What `kind` can narrow the lines to")
    kind: str
    total: int = Field(description="Lines of the chosen kind")
    parents_pay: bool = Field(description="The payments are left out: the parents see them")
    lines: list[HistoryLineOut]

    @classmethod
    def of(cls, h: History) -> HistoryOut:
        return cls(
            kinds=h.kinds,
            kind=h.kind,
            total=h.total,
            parents_pay=h.parents_pay,
            lines=[
                HistoryLineOut(on=e.on, kind=kind, text=e.title, note=e.subtitle, href=e.href)
                for kind, e in h.lines
            ],
        )
