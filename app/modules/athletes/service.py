"""Athlete business logic.

Fields are grouped by permission resource (see ``FIELD_GROUPS``). On save every changed
field is routed by the actor's decision for its group: ALLOW applies directly, PROPOSE
goes into one change request for admin approval, DENY rejects the request. The minor
rule (emergency contact required under 18) is validated on the merged state, and again
when an admin approves a proposal.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import Select, delete, insert, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.changes.service import ChangeRequestService
from app.core.contact_ways import FIELD as WAYS_FIELD
from app.core.contact_ways import (
    FORM_FIELD,
    WAYS_ERROR,
    clean_ways,
    left_out,
    usable_ways,
    ways_from_form,
)
from app.core.context import ClubContext
from app.core.db import read_once, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.models import ChangeRequest
from app.core.modules.registry import registry
from app.core.names import fold_name, sort_key
from app.core.purge import PurgeKept
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.retention import KEEP_EXTENSION_POINT
from app.core.storage import Storage, delete_after_commit, new_key, put_for_row
from app.core.storage.images import CropBox, document, square_photo
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes import duplicates
from app.modules.athletes.disciplines import VARIANT_PARENTS
from app.modules.athletes.domain import (
    AGE_GROUPS,
    AgeGroup,
    is_minor,
    normalize_email,
    normalize_phone,
)
from app.modules.athletes.extensions import ATHLETE_FILES, MEMBER_CLUB_DATA, AthleteDocuments
from app.modules.athletes.models import (
    MAX_PARENTS,
    AgeGroupDef,
    Athlete,
    AthleteParent,
    AthleteStatus,
    Attire,
    Discipline,
    IdDocType,
    MemberClub,
    ParentRelation,
    Sex,
    WeightEntry,
    member_club_coach,
)
from app.modules.athletes.queries import scoped

CORE = "athlete.core"
CONTACTS = "athlete.contacts"
WEIGHT = "athlete.weight"
NOTES = "athlete.notes"
DOCUMENTS = "athlete.documents"
IDENTITY = "athlete.identity"

FIELD_GROUPS: dict[str, tuple[str, ...]] = {
    CORE: (
        "last_name",
        "first_name",
        "patronymic",
        "nickname",
        "birth_date",
        "sex",
        "status",
        "joined_date",
        "disciplines",
        "weight_class_target",
        "member_club",
        "photo",
    ),
    CONTACTS: (
        "phone",
        "email",
        "contact_ways",
        "address",
        "emergency_name",
        "emergency_relationship",
        "emergency_phone",
        "parents",
    ),
    NOTES: ("notes",),
    DOCUMENTS: ("consent_given", "consent_date", "consent_doc"),
    IDENTITY: (
        "id_doc_type",
        "id_doc_series",
        "id_doc_number",
        "id_doc_issued_by",
        "id_doc_issued_on",
        "id_doc_valid_until",
        "id_doc_record_no",
        "tax_number",
        "birth_cert_series",
        "birth_cert_number",
        "birth_cert_issued_by",
        "birth_cert_issued_on",
        "sport_passport_number",
        "sport_passport_issued_on",
    ),
    # Only used on create: the first weight entry.
    WEIGHT: ("weight_kg",),
}
GROUP_OF = {f: g for g, fs in FIELD_GROUPS.items() for f in fs}
FILE_FIELDS = frozenset({"photo", "consent_doc"})
DATE_FIELDS = frozenset(
    {
        "birth_date",
        "joined_date",
        "consent_date",
        "id_doc_issued_on",
        "id_doc_valid_until",
        "birth_cert_issued_on",
        "sport_passport_issued_on",
    }
)
# Document codes: uppercase without inner spaces (search and compare friendly).
CODE_FIELDS = frozenset(
    {
        "id_doc_series",
        "id_doc_number",
        "id_doc_record_no",
        "tax_number",
        "birth_cert_series",
        "birth_cert_number",
        "sport_passport_number",
    }
)
MAX_LEN = {
    "last_name": 100,
    "first_name": 100,
    "patronymic": 100,
    "nickname": 100,
    "weight_class_target": 32,
    "address": 500,
    "emergency_name": 200,
    "emergency_relationship": 100,
    "notes": 10000,
    "id_doc_series": 16,
    "id_doc_number": 32,
    "id_doc_record_no": 32,
    "tax_number": 16,
    "birth_cert_series": 16,
    "birth_cert_number": 32,
    "sport_passport_number": 32,
    "id_doc_issued_by": 300,
    "birth_cert_issued_by": 300,
}
MIN_KG, MAX_KG = Decimal("10"), Decimal("300")


# ---- events ---------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class AthleteCreated(DomainEvent):
    athlete_id: str


@dataclass(frozen=True, kw_only=True)
class AthleteUpdated(DomainEvent):
    athlete_id: str
    fields: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class AthleteDeleted(DomainEvent):
    athlete_id: str


@dataclass(frozen=True, kw_only=True)
class AthleteRestored(DomainEvent):
    athlete_id: str


@dataclass(frozen=True, kw_only=True)
class WeightRecorded(DomainEvent):
    athlete_id: str
    weight_kg: str
    measured_on: str


# ---- helpers --------------------------------------------------------------------------


def parse_kg(raw: Any) -> Decimal:
    try:
        kg = Decimal(str(raw).strip().replace(",", ".")).quantize(Decimal("0.1"))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(raw) from exc
    if not MIN_KG <= kg <= MAX_KG:
        raise ValueError(raw)
    return kg


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def _parse_date(raw: Any) -> date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(str(raw).strip())


def snapshot(a: Athlete | None) -> dict[str, Any]:
    """JSON-safe canonical values of all editable fields (defaults for a new athlete)."""
    if a is None:
        return {
            "status": AthleteStatus.ACTIVE.value,
            "consent_given": False,
            "disciplines": [],
            "parents": [],
        }
    return {
        "last_name": a.last_name,
        "first_name": a.first_name,
        "patronymic": a.patronymic,
        "nickname": a.nickname,
        "birth_date": _iso(a.birth_date),
        "sex": a.sex,
        "status": a.status,
        "joined_date": _iso(a.joined_date),
        # Switched-off disciplines stay linked but are not part of what forms edit.
        "disciplines": sorted(d.id for d in a.disciplines if d.is_active),
        "weight_class_target": a.weight_class_target,
        # A deleted club counts as none; a form that posts "no club" then changes nothing,
        # and the athlete comes back with the club when it is restored.
        "member_club": a.live_club.id if a.live_club is not None else None,
        "photo": {"full": a.photo_key, "thumb": a.photo_thumb_key} if a.photo_key else None,
        "phone": a.phone,
        "email": a.email,
        "contact_ways": list(a.contact_ways) if a.contact_ways else None,
        "address": a.address,
        "emergency_name": a.emergency_name,
        "emergency_relationship": a.emergency_relationship,
        "emergency_phone": a.emergency_phone,
        "parents": [parent_values(p) for p in a.parents],
        "notes": a.notes,
        "consent_given": bool(a.consent_given),
        "consent_date": _iso(a.consent_date),
        "consent_doc": a.consent_doc_key,
        **{
            f: _iso(v) if isinstance(v, date) else v
            for f in FIELD_GROUPS[IDENTITY]
            for v in (getattr(a, f),)
        },
    }


def validate_state(state: Mapping[str, Any], today: date) -> dict[str, str]:
    """Whole-record rules on canonical values. Returns field -> error key."""
    errors: dict[str, str] = {}
    for f in ("last_name", "first_name", "birth_date"):
        if not state.get(f):
            errors[f] = "athletes.error.required"
    birth = _parse_date(state.get("birth_date")) if state.get("birth_date") else None
    if is_minor(birth, today):
        for f in ("emergency_name", "emergency_phone"):
            if not state.get(f):
                errors[f] = "athletes.error.emergency_required"
        # At least one parent's phone. With no entries at all the emergency phone serves
        # (it becomes the first entry); entries without a phone must get one.
        parents = state.get("parents") or []
        if not any(p.get("phone") for p in parents):
            if parents:
                errors["parent_0_phone"] = "athletes.error.parent_phone_required"
            elif not state.get("emergency_phone"):
                errors["parents"] = "athletes.error.parent_phone_required"
    return errors


# ---- parents / guardians --------------------------------------------------------------

PARENT_KEYS = ("name", "relation", "phone", "email", "telegram", WAYS_FIELD)
# Fields whose change may make the emergency contact the first parent entry.
PARENT_SOURCES = frozenset(
    {"birth_date", "emergency_name", "emergency_relationship", "emergency_phone", "parents"}
)
RELATIONS = tuple(r.value for r in ParentRelation)
_RELATION_PREFIXES: dict[str, tuple[str, ...]] = {
    ParentRelation.MOTHER: ("мат", "мам", "неньк", "mother", "mom", "mum", "mam"),
    ParentRelation.FATHER: ("бат", "тат", "пап", "father", "dad"),
    ParentRelation.GUARDIAN: ("опік", "піклув", "guardian"),
}
TELEGRAM_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")


def parent_values(p: AthleteParent) -> dict[str, Any]:
    """Canonical values of a parent entry. The coach's mark is not among them: no input
    (form, API, self-edit, proposal) can set it."""
    return {k: getattr(p, k) for k in PARENT_KEYS if k != WAYS_FIELD} | {
        WAYS_FIELD: list(p.contact_ways) if p.contact_ways else None
    }


def relation_of(text: str | None) -> str | None:
    """mother / father / guardian / other of a free-text relationship (None: empty)."""
    word = (text or "").strip().casefold()
    if not word:
        return None
    for relation, prefixes in _RELATION_PREFIXES.items():
        if word.startswith(prefixes):
            return str(relation)
    return ParentRelation.OTHER.value


def normalize_telegram(raw: str | None) -> str | None:
    """A Telegram username without "@" or the t.me link around it."""
    text = (raw or "").strip()
    for prefix in ("https://", "http://", "t.me/", "telegram.me/", "@"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
    text = text.strip("/")
    if not text:
        return None
    if not TELEGRAM_RE.match(text):
        raise ValueError(raw)
    return text


def clean_parents(value: Any, errors: dict[str, str]) -> list[dict[str, Any]]:
    """Up to two entries of PARENT_KEYS; empty entries are dropped. Errors go under
    ``parent_<n>_<key>`` (the form's field names) or ``parents``. An entry that says nothing
    about the ways to reach the parent has no such key (``keep_parent_ways``)."""
    if value is None:
        return []
    if not isinstance(value, list | tuple):
        errors["parents"] = "athletes.error.choice"
        return []
    out: list[dict[str, Any]] = []
    for n, item in enumerate(value):
        if not isinstance(item, Mapping):
            errors["parents"] = "athletes.error.choice"
            continue
        entry: dict[str, Any] = {}
        for key in PARENT_KEYS:
            if key == WAYS_FIELD:
                continue
            raw = item.get(key)
            text = " ".join(str(raw).split()) if raw is not None else ""
            err = f"parent_{n}_{key}"
            try:
                if key == "phone":
                    entry[key] = normalize_phone(text or None)
                elif key == "email":
                    entry[key] = normalize_email(text or None)
                elif key == "telegram":
                    entry[key] = normalize_telegram(text or None)
                elif key == "relation":
                    entry[key] = text or None
                    if text and text not in RELATIONS:
                        errors[err] = "athletes.error.choice"
                else:
                    entry[key] = text or None
                    if len(text) > 200:
                        errors[err] = "athletes.error.too_long"
            except ValueError:
                errors[err] = {
                    "phone": "athletes.error.phone",
                    "email": "athletes.error.email",
                }.get(key, "athletes.error.telegram")
                entry[key] = text or None
        if not any(entry.values()):
            continue
        if not entry["name"]:
            errors[f"parent_{n}_name"] = "athletes.error.required"
        if WAYS_FIELD in item:
            try:
                entry[WAYS_FIELD] = _reachable(clean_ways(item[WAYS_FIELD]), entry)
            except ValueError:
                errors[f"parent_{n}_{WAYS_FIELD}"] = WAYS_ERROR
        out.append(entry)
    if len(out) > MAX_PARENTS:
        errors["parents"] = "athletes.error.parents_max"
    return out


def _reachable(ways: list[str] | None, contacts: Mapping[str, Any]) -> list[str] | None:
    """The ways these contacts allow (``usable_ways``) of an athlete's or a parent's values."""
    return usable_ways(
        ways,
        phone=contacts.get("phone"),
        email=contacts.get("email"),
        telegram=contacts.get("telegram"),
    )


def keep_parent_ways(
    entries: Sequence[Mapping[str, Any]], current: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Entries that say nothing about the ways (a request or a file made before there were
    any, a program that does not know them) keep those of the parent with the same phone."""
    out = []
    for entry in entries:
        if WAYS_FIELD not in entry:
            same = next(
                (p for p in current if entry.get("phone") and p.get("phone") == entry["phone"]), {}
            )
            entry = {**entry, WAYS_FIELD: _reachable(same.get(WAYS_FIELD), entry)}
        out.append(dict(entry))
    return out


def parents_from_form(get: Callable[[str], Any]) -> list[dict[str, Any]]:
    """The parents block of a submitted form (fields ``parent_<n>_<key>``)."""
    found: list[dict[str, Any]] = []
    for n in range(MAX_PARENTS):
        prefix = f"parent_{n}_"
        entry: dict[str, Any] = {
            key: str(get(prefix + key) or "") for key in PARENT_KEYS if key != WAYS_FIELD
        }
        if get(f"{prefix}{FORM_FIELD}1") is not None:
            entry[WAYS_FIELD] = ways_from_form(get, prefix)
        found.append(entry)
    return found


def form_parents(values: Mapping[str, Any]) -> dict[str, Any]:
    """Form field values (``parent_<n>_<key>``) of the canonical parents list."""
    out: dict[str, Any] = {}
    for n, entry in enumerate(values.get("parents") or []):
        for key in PARENT_KEYS:
            out[f"parent_{n}_{key}"] = entry.get(key)
    return out


def messenger_left_out(raw: Mapping[str, Any]) -> bool:
    """The submitted form chose a messenger for a number that is not a mobile one: the way is
    not kept, and the answer has to say so."""
    return left_out(raw.get(WAYS_FIELD), phone=raw.get("phone")) or any(
        left_out(p.get(WAYS_FIELD), phone=p.get("phone"), telegram=p.get("telegram"))
        for p in raw.get("parents") or ()
    )


def settle_ways(values: dict[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """Cleaned values with the ways to reach people as they can be kept: without those whose
    number or address the record does not have (or loses now)."""
    if "parents" in values:
        values["parents"] = keep_parent_ways(values["parents"], current.get("parents") or [])
    if WAYS_FIELD in values:
        values[WAYS_FIELD] = _reachable(values[WAYS_FIELD], {**current, **values})
    return values


def with_emergency_parent(state: Mapping[str, Any], today: date) -> list[dict[str, Any]] | None:
    """The emergency contact as the only parent entry of a minor who has no entries yet
    and whose emergency contact has a phone (the emergency contact "can be one of
    them"). None when nothing is to be added."""
    birth = _parse_date(state.get("birth_date")) if state.get("birth_date") else None
    if not is_minor(birth, today) or state.get("parents"):
        return None
    if not state.get("emergency_phone"):
        return None
    first = {
        "name": state.get("emergency_name"),
        "relation": relation_of(state.get("emergency_relationship")),
        "phone": state.get("emergency_phone"),
        "email": None,
        "telegram": None,
        WAYS_FIELD: None,
    }
    return [first]


def search_names(
    last: str | None, first: str | None, patronymic: str | None, nickname: str | None
) -> str:
    """What the text search looks in: the names only. Phones and e-mails are matched
    apart, for viewers who may read contacts (``queries.search``)."""
    return fold_name(" ".join(p or "" for p in (last, first, patronymic, nickname)))[:800]


def rebuild_search(a: Athlete) -> None:
    a.search_text = search_names(a.last_name, a.first_name, a.patronymic, a.nickname)
    a.sort_name = sort_key(f"{a.last_name} {a.first_name} {a.patronymic or ''}")[:300]


@dataclass
class PhotoUpload:
    data: bytes
    crop: CropBox | None = None


@dataclass
class SaveResult:
    athlete: Athlete | None
    change: ChangeRequest | None = None
    applied: list[str] = field(default_factory=list)
    proposed: list[str] = field(default_factory=list)


class AthleteRepository(TenantRepository[Athlete]):
    """Athletes visible to the actor: tenant, soft delete and the coach member-club scope."""

    model = Athlete

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[Athlete]]:
        return scoped(super().query(include_deleted=include_deleted), self.ctx)


class WeightRepository(TenantRepository[WeightEntry]):
    model = WeightEntry


class DisciplineRepository(TenantRepository[Discipline]):
    model = Discipline


class MemberClubRepository(TenantRepository[MemberClub]):
    model = MemberClub


class AgeGroupRepository(TenantRepository[AgeGroupDef]):
    model = AgeGroupDef


_AGE_CACHE = "athletes.age_groups"


class AgeGroupService:
    """Age groups of the club. The built-in groups are created lazily as defaults; the
    administrator renames, re-limits, disables or adds groups."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = AgeGroupRepository(session, ctx)

    def ensure_defaults(self) -> None:
        have = set(
            self.session.scalars(
                select(AgeGroupDef.code).where(AgeGroupDef.club_id == self.ctx.club_id)
            )
        )
        missing = [g for g in AGE_GROUPS if g.key not in have]
        for i, g in enumerate(AGE_GROUPS):
            if g in missing:
                self.repo.add(
                    AgeGroupDef(
                        code=g.key, min_age=g.min_age, max_age=g.max_age, sort_order=(i + 1) * 10
                    )
                )
        if missing:
            self.session.flush()
            self.session.info.pop(_AGE_CACHE, None)

    def list(self, *, active_only: bool = False) -> Sequence[AgeGroupDef]:
        self.ensure_defaults()
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(AgeGroupDef.is_active.is_(True))
        return self.repo.list(stmt.order_by(AgeGroupDef.sort_order, AgeGroupDef.min_age))

    def groups(self) -> tuple[AgeGroup, ...]:
        """Active groups in order, as used by filters, badges and reports (cached per
        request on the database session)."""
        cache: dict[str, tuple[AgeGroup, ...]] = self.session.info.setdefault(_AGE_CACHE, {})
        if self.ctx.club_id not in cache:
            # Read only: a club that has not opened Settings -> Age groups yet has
            # no rows and uses the built-in groups. Rows are created on that admin page,
            # never while an ordinary page is being rendered.
            rows = self.repo.list(
                self.repo.query().order_by(AgeGroupDef.sort_order, AgeGroupDef.min_age)
            )
            cache[self.ctx.club_id] = (
                tuple(
                    AgeGroup(r.code or r.id, r.min_age, r.max_age, r.name)
                    for r in rows
                    if r.is_active
                )
                if rows
                else AGE_GROUPS
            )
        return cache[self.ctx.club_id]

    def clean(self, raw: Mapping[str, Any], *, builtin: bool) -> dict[str, Any]:
        errors: dict[str, str] = {}
        name = " ".join(str(raw.get("name") or "").split()) or None
        if name is None and not builtin:
            errors["name"] = "athletes.error.required"
        elif name is not None and len(name) > 60:
            errors["name"] = "athletes.error.too_long"

        def age(key: str, required: bool) -> int | None:
            text = str(raw.get(key) or "").strip()
            if not text:
                if required:
                    errors[key] = "athletes.error.required"
                return None
            try:
                value = int(text)
            except ValueError:
                errors[key] = "athletes.error.number"
                return None
            if not 0 <= value <= 120:
                errors[key] = "athletes.error.number"
            return value

        min_age, max_age = age("min_age", True), age("max_age", False)
        if min_age is not None and max_age is not None and max_age < min_age:
            errors["max_age"] = "athletes.age_groups.error.range"
        try:
            order = int(str(raw.get("sort_order") or 100))
        except ValueError:
            errors["sort_order"] = "athletes.error.number"
            order = 100
        if errors:
            raise ValidationFailed(errors)
        return {"name": name, "min_age": min_age, "max_age": max_age, "sort_order": order}

    def create(self, raw: Mapping[str, Any]) -> AgeGroupDef:
        self._require_admin()
        g = self.repo.add(AgeGroupDef(**self.clean(raw, builtin=False)))
        self.session.flush()
        self.session.info.pop(_AGE_CACHE, None)
        return g

    def update(self, g: AgeGroupDef, raw: Mapping[str, Any], *, active: bool) -> AgeGroupDef:
        self._require_admin()
        self.repo.update(g, {**self.clean(raw, builtin=g.code is not None), "is_active": active})
        self.session.info.pop(_AGE_CACHE, None)
        return g

    def _require_admin(self) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied("athlete.age_group.update")


# Built-in names are data (the club may rename them); Ukrainian, written as escapes.
_GRAPPLING = "\u0413\u0440\u0435\u043f\u043b\u0456\u043d\u0433"
_PANKRATION = "\u041f\u0430\u043d\u043a\u0440\u0430\u0442\u0456\u043e\u043d"
# code, name, attire, colour, order; the variants' parents are in ``VARIANT_PARENTS``.
DEFAULT_DISCIPLINES = (
    ("mma", "MMA", None, "red", 10),
    ("grappling", _GRAPPLING, None, "emerald", 20),
    ("grappling_gi", f"{_GRAPPLING} Gi", Attire.GI.value, "teal", 22),
    ("grappling_nogi", f"{_GRAPPLING} No-Gi", Attire.NOGI.value, "orange", 24),
    ("bjj_gi", "BJJ Gi", Attire.GI.value, "blue", 30),
    ("bjj_nogi", "BJJ No-Gi", Attire.NOGI.value, "violet", 40),
    ("pankration", _PANKRATION, None, "amber", 50),
)
DISCIPLINE_COLORS = (
    "red",
    "orange",
    "amber",
    "emerald",
    "teal",
    "sky",
    "blue",
    "indigo",
    "violet",
    "fuchsia",
    "pink",
    "slate",
)


class DisciplineService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = DisciplineRepository(session, ctx)

    def ensure_defaults(self) -> None:
        """Missing built-in disciplines are created lazily per club (data, not code).

        Matched by code, including soft-deleted rows, so a retired built-in discipline is
        never re-created. A created variant points to its general discipline.
        """
        rows = self.session.scalars(
            select(Discipline).where(
                Discipline.club_id == self.ctx.club_id, Discipline.code.is_not(None)
            )
        )
        by_code: dict[str, Discipline] = {}
        for row in rows:
            by_code.setdefault(str(row.code), row)
        missing = [d for d in DEFAULT_DISCIPLINES if d[0] not in by_code]
        for code, name, attire, color, order in missing:
            by_code[code] = self.repo.add(
                Discipline(code=code, name=name, attire=attire, color=color, sort_order=order)
            )
        for code, *_ in missing:
            if code in VARIANT_PARENTS:
                by_code[code].parent = by_code.get(VARIANT_PARENTS[code])
        if missing:
            self.session.flush()

    def list(self, *, active_only: bool = False) -> Sequence[Discipline]:
        self.ensure_defaults()
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(Discipline.is_active.is_(True))
        return self.repo.list(stmt.order_by(Discipline.sort_order, Discipline.name))

    def by_ids(self, ids: Iterable[str]) -> list[Discipline]:
        ids = list(ids)
        if not ids:
            return []
        return list(self.repo.list(self.repo.query().where(Discipline.id.in_(ids))))

    def clean(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        errors: dict[str, str] = {}
        name = " ".join(str(raw.get("name") or "").split())
        if not name:
            errors["name"] = "athletes.error.required"
        elif len(name) > 100:
            errors["name"] = "athletes.error.too_long"
        attire = str(raw.get("attire") or "") or None
        if attire is not None and attire not in {a.value for a in Attire}:
            errors["attire"] = "athletes.error.choice"
        color = str(raw.get("color") or "slate")
        if color not in DISCIPLINE_COLORS:
            errors["color"] = "athletes.error.choice"
        try:
            order = int(str(raw.get("sort_order") or 100))
        except ValueError:
            errors["sort_order"] = "athletes.error.number"
            order = 100
        if errors:
            raise ValidationFailed(errors)
        return {"name": name, "attire": attire, "color": color, "sort_order": order}

    def create(self, raw: Mapping[str, Any]) -> Discipline:
        self._require_admin()
        d = self.repo.add(Discipline(**self.clean(raw)))
        self.session.flush()
        return d

    def update(self, d: Discipline, raw: Mapping[str, Any], *, active: bool) -> Discipline:
        self._require_admin()
        self.repo.update(d, {**self.clean(raw), "is_active": active})
        return d

    def _require_admin(self) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied("athlete.discipline.update")


def club_switched(session: Session, ctx: ClubContext, c: MemberClub, *, live: bool) -> None:
    """A member club was deleted or is back: the modules that keep something about it are
    asked to say so (``athletes.member_club``)."""
    for _module, data in registry.extensions(MEMBER_CLUB_DATA):
        if data.switched is not None:
            data.switched(session, ctx, c, live)


class MemberClubService:
    """Admin-managed list of member clubs and the coaches limited to each of them."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = MemberClubRepository(session, ctx)

    def list(self, *, active_only: bool = False) -> Sequence[MemberClub]:
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(MemberClub.is_active.is_(True))
        return self.repo.list(stmt.order_by(MemberClub.sort_order, MemberClub.name))

    def visible(self) -> Sequence[MemberClub]:
        """Active clubs the actor may see (coach scope applies). Every block of a page asks
        for them: read once a request."""

        def read() -> list[MemberClub]:
            clubs = self.list(active_only=True)
            if self.ctx.actor.is_admin:
                return [*clubs]
            allowed = self.coach_clubs(self.ctx.actor.user_id)
            return [c for c in clubs if c.id in allowed]

        key = ("member_clubs", self.ctx.club_id, self.ctx.actor, self.ctx.include_deleted)
        return [*read_once(self.session, key, read)]

    def find(self, id_: str) -> MemberClub | None:
        return self.session.scalar(self.repo.query().where(MemberClub.id == id_))

    def coach_clubs(self, user_id: str | None) -> set[str]:
        """Member clubs the coach is assigned to; a deleted club is nobody's."""
        if not user_id:
            return set()
        live = select(MemberClub.id).where(MemberClub.deleted_at.is_(None))
        return set(
            self.session.scalars(
                select(member_club_coach.c.member_club_id).where(
                    member_club_coach.c.user_id == user_id,
                    member_club_coach.c.member_club_id.in_(live),
                )
            )
        )

    def coaches_of(self, club: MemberClub) -> set[str]:
        return set(
            self.session.scalars(
                select(member_club_coach.c.user_id).where(
                    member_club_coach.c.member_club_id == club.id
                )
            )
        )

    def coaches(self) -> list[tuple[str, str]]:
        """(user id, display name) of active coaches of the tenant club."""
        from app.core.models import User, UserClub

        rows = self.session.execute(
            select(User.id, User.display_name)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.ctx.club_id,
                UserClub.role == "coach",
                User.deleted_at.is_(None),
                User.is_active.is_(True),
            )
            .order_by(User.display_name)
        )
        return [(r[0], r[1]) for r in rows]

    def clean(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        errors: dict[str, str] = {}

        def text(k: str, n: int) -> str | None:
            v = " ".join(str(raw.get(k) or "").split())
            if len(v) > n:
                errors[k] = "athletes.error.too_long"
            return v or None

        name = text("name", 120)
        if not name:
            errors["name"] = "athletes.error.required"
        color = str(raw.get("color") or "blue")
        if color not in DISCIPLINE_COLORS:
            errors["color"] = "athletes.error.choice"
        try:
            order = int(str(raw.get("sort_order") or 100))
        except ValueError:
            errors["sort_order"] = "athletes.error.number"
            order = 100
        out = {
            "name": name,
            "short_name": text("short_name", 40),
            "city": text("city", 100),
            "notes": text("notes", 1000),
            "color": color,
            "sort_order": order,
        }
        if errors:
            raise ValidationFailed(errors)
        return out

    def create(self, raw: Mapping[str, Any], coach_ids: Iterable[str] = ()) -> MemberClub:
        self._require_admin()
        c = self.repo.add(MemberClub(**self.clean(raw)))
        self.session.flush()
        self.set_coaches(c, coach_ids)
        return c

    def update(
        self, c: MemberClub, raw: Mapping[str, Any], *, active: bool, coach_ids: Iterable[str]
    ) -> MemberClub:
        self._require_admin()
        self.repo.update(c, {**self.clean(raw), "is_active": active})
        self.set_coaches(c, coach_ids)
        return c

    def set_coaches(self, c: MemberClub, coach_ids: Iterable[str]) -> None:
        self._require_admin()
        valid = {uid for uid, _ in self.coaches()}
        new = {i for i in coach_ids if i in valid}
        old = self.coaches_of(c)
        if new == old:
            return
        self.session.execute(
            delete(member_club_coach).where(member_club_coach.c.member_club_id == c.id)
        )
        if new:
            self.session.execute(
                insert(member_club_coach),
                [{"member_club_id": c.id, "user_id": uid} for uid in sorted(new)],
            )
        record(
            self.session,
            "update",
            "member_club",
            c.id,
            changes={"coaches": [sorted(old), sorted(new)]},
        )

    def delete(self, c: MemberClub) -> None:
        """Soft delete; athletes keep the reference and can be reassigned."""
        self.repo.soft_delete(c)
        club_switched(self.session, self.ctx, c, live=False)

    def _require_admin(self) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied("athlete.member_club.update")


def kept_athletes(session: Session, club_id: str, ids: Sequence[str]) -> dict[str, str]:
    """Those of the athletes ``ids`` whose card must not be removed for good, each with
    the reason (a locale key): the ``retention.keep`` providers that also hold «Особисті
    дані» (payments and memberships, paid fees, a thing of the club or its deposit, an
    order that is not finished or not paid). Every module's, switched on or not: its
    records are there either way."""
    reasons: dict[str, str] = {}
    if not ids:
        return reasons
    for _module, keep in registry.extensions(KEEP_EXTENSION_POINT):
        if not keep.for_good:
            continue
        for athlete_id in keep.athletes(session, club_id, ids):
            reasons.setdefault(athlete_id, keep.reason_key)
    return reasons


class AthleteService:
    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        perms: PermissionService,
        storage: Storage,
        *,
        max_upload_mb: int = 15,
        today: Callable[[], date] | None = None,
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.storage = storage
        self.max_upload_mb = max_upload_mb
        # Which day it is in the club; tests pass their own.
        self.today = today or ctx.today
        self.repo = AthleteRepository(session, ctx)
        self.weights = WeightRepository(session, ctx)
        self.disciplines = DisciplineService(session, ctx)

    # ---- permissions ------------------------------------------------------------------

    def decisions(self, *, create: bool) -> dict[str, Decision]:
        action = "create" if create else "update"
        out = {}
        for group in FIELD_GROUPS:
            if group == WEIGHT and not create:
                continue
            out[group] = self.perms.decision(f"{group}.{action}")
        return out

    def editable_fields(self, *, create: bool) -> set[str]:
        return {
            f
            for g, d in self.decisions(create=create).items()
            if d != Decision.DENY
            for f in FIELD_GROUPS[g]
        }

    def can_edit(self) -> bool:
        return any(d != Decision.DENY for d in self.decisions(create=False).values())

    # ---- input cleaning ---------------------------------------------------------------

    def clean(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """Parse raw input (form strings or API JSON) into canonical JSON-safe values."""
        out: dict[str, Any] = {}
        errors: dict[str, str] = {}
        today = self.today()
        for f, value in raw.items():
            if f in FILE_FIELDS or f not in GROUP_OF:
                continue
            try:
                if f in DATE_FIELDS:
                    d = _parse_date(value)
                    if f == "birth_date" and d and (d > today or d.year < 1900):
                        errors[f] = "athletes.error.birth_date"
                        continue
                    out[f] = _iso(d)
                elif f == "disciplines":
                    ids = sorted({str(v) for v in (value or []) if v})
                    valid = {d.id for d in self.disciplines.by_ids(ids)}
                    if set(ids) - valid:
                        errors[f] = "athletes.error.choice"
                    out[f] = ids
                elif f == "sex":
                    v = str(value or "") or None
                    if v is not None and v not in {s.value for s in Sex}:
                        errors[f] = "athletes.error.choice"
                    out[f] = v
                elif f == "status":
                    v = str(value or AthleteStatus.ACTIVE.value)
                    if v not in {s.value for s in AthleteStatus}:
                        errors[f] = "athletes.error.choice"
                    out[f] = v
                elif f in ("phone", "emergency_phone"):
                    out[f] = normalize_phone(None if value is None else str(value))
                elif f == "member_club":
                    v = str(value or "") or None
                    clubs = MemberClubService(self.session, self.ctx)
                    allowed = (
                        set()
                        if self.ctx.actor.is_admin
                        else clubs.coach_clubs(self.ctx.actor.user_id)
                    )
                    if v is not None and clubs.find(v) is None:
                        errors[f] = "athletes.error.choice"
                    elif not self.ctx.actor.is_admin and v not in allowed:
                        # Coaches may only file athletes under their own clubs; an
                        # athlete without a club would be invisible to them.
                        errors[f] = "athletes.error.club_scope"
                    out[f] = v
                elif f == "id_doc_type":
                    v = str(value or "") or None
                    if v is not None and v not in {t.value for t in IdDocType}:
                        errors[f] = "athletes.error.choice"
                    out[f] = v
                elif f in CODE_FIELDS:
                    v = "".join(str(value or "").split()).upper() or None
                    if v is not None and len(v) > MAX_LEN[f]:
                        errors[f] = "athletes.error.too_long"
                    elif f == "tax_number" and v is not None and not (v.isdigit() and len(v) == 10):
                        errors[f] = "athletes.error.tax_number"
                    out[f] = v
                elif f == "email":
                    out[f] = normalize_email(None if value is None else str(value))
                elif f == "consent_given":
                    out[f] = value in (True, "true", "on", "1", "yes")
                elif f == "parents":
                    if value is None:  # no change; [] clears the entries
                        continue
                    out[f] = clean_parents(value, errors)
                elif f == WAYS_FIELD:
                    out[f] = clean_ways(value)
                elif f == "weight_kg":
                    out[f] = str(parse_kg(value)) if value not in (None, "") else None
                else:
                    text = str(value or "").strip()
                    if f != "notes":
                        text = " ".join(text.split())
                    if len(text) > MAX_LEN.get(f, 200):
                        errors[f] = "athletes.error.too_long"
                    out[f] = text or None
            except ValueError:
                errors[f] = {
                    "phone": "athletes.error.phone",
                    "emergency_phone": "athletes.error.phone",
                    "email": "athletes.error.email",
                    "weight_kg": "athletes.error.weight",
                    WAYS_FIELD: WAYS_ERROR,
                }.get(f, "athletes.error.date")
        if errors:
            raise ValidationFailed(errors)
        return out

    # ---- save (create / update / propose) ---------------------------------------------

    def save(
        self,
        athlete: Athlete | None,
        raw: Mapping[str, Any],
        *,
        photo: PhotoUpload | None = None,
        remove_photo: bool = False,
        consent_doc: bytes | None = None,
        confirm_duplicate: bool | str = False,
        look_for_duplicates: bool = True,
    ) -> SaveResult:
        """Raises ``duplicates.PossibleDuplicates`` when the record looks like another one
        of the club. ``confirm_duplicate``: True, or the token of the warning a person was
        shown: "it is somebody else"; the log then says so. ``look_for_duplicates=False``:
        the caller has just looked, and there are none."""
        create = athlete is None
        decisions = self.decisions(create=create)
        if create and decisions[CORE] == Decision.DENY:
            raise PermissionDenied(f"{CORE}.create")
        current = snapshot(athlete)
        values = settle_ways(self.clean(raw), current)

        if photo is not None:
            values["photo"] = "__photo__"  # placeholder; processed after validation
        elif remove_photo:
            values["photo"] = None
        if consent_doc is not None:
            values["consent_doc"] = "__doc__"

        if create:
            changes = {k: v for k, v in values.items() if v not in (None, "", [], False)}
        else:
            changes = {k: v for k, v in values.items() if v != current.get(k)}
        if create or changes.keys() & PARENT_SOURCES:
            # A derived change of the parents group: it is permitted, applied or proposed
            # like any other parents change, and shows in the diff.
            filled = with_emergency_parent({**current, **changes}, self.today())
            if filled is not None and filled != current.get("parents"):
                changes["parents"] = filled
        for f in changes:
            if decisions.get(GROUP_OF[f], Decision.DENY) == Decision.DENY:
                raise PermissionDenied(f"{GROUP_OF[f]}.{'create' if create else 'update'}")

        merged = {**current, **changes}
        errors = validate_state(merged, self.today())
        if create and not self.ctx.actor.is_admin and not merged.get("member_club"):
            errors["member_club"] = "athletes.error.club_scope"
        if errors:
            raise ValidationFailed(errors)

        found = self.possible_duplicates(athlete, changes) if look_for_duplicates else None
        if found is not None:
            warning = duplicates.PossibleDuplicates(found)
            if not warning.accepts(confirm_duplicate):
                raise warning

        if create:
            used = {GROUP_OF[f] for f in changes} | {CORE}
            if all(decisions[g] == Decision.ALLOW for g in used):
                direct, proposed = changes, {}
            else:
                direct, proposed = {}, changes
        else:
            direct = {f: v for f, v in changes.items() if decisions[GROUP_OF[f]] == Decision.ALLOW}
            proposed = {f: v for f, v in changes.items() if f not in direct}
            if proposed and direct and validate_state({**current, **direct}, self.today()):
                # The direct part alone would leave the record invalid (e.g. a new minor
                # birth date without the proposed emergency contact): propose it all.
                direct, proposed = {}, {**direct, **proposed}

        # Files are processed only now, after everything else validated.
        if photo is not None:
            processed = square_photo(photo.data, crop=photo.crop, max_mb=self.max_upload_mb)
            club = self.ctx.club_id
            full, thumb = new_key(club, "athletes", "jpg"), new_key(club, "athletes", "jpg")
            put_for_row(self.session, self.storage, full, processed.full)
            put_for_row(self.session, self.storage, thumb, processed.thumb)
            self._replace(direct, proposed, "photo", {"full": full, "thumb": thumb})
        if consent_doc is not None:
            data, ext = document(consent_doc, max_mb=self.max_upload_mb, field="consent_doc")
            key = new_key(self.ctx.club_id, "consents", ext)
            put_for_row(self.session, self.storage, key, data)
            self._replace(direct, proposed, "consent_doc", key)

        result = SaveResult(athlete, applied=sorted(direct), proposed=sorted(proposed))
        if direct:
            if create:
                result.athlete = self.create_from(direct)
            else:
                assert athlete is not None
                self.update_from(athlete, direct)
        if proposed:
            result.change = ChangeRequestService(self.session, self.ctx).propose(
                "athlete",
                "create" if create else "update",
                proposed,
                before={f: current.get(f) for f in proposed},
                entity_id=None if create else athlete.id if athlete else None,
            )
        if found is not None:
            self.log_confirmed(found, result.athlete, None if direct else result.change)
        return result

    # ---- possible duplicates ----------------------------------------------------------

    def possible_duplicates(
        self, athlete: Athlete | None, changes: Mapping[str, Any]
    ) -> duplicates.Duplicates | None:
        """Other athletes who share the phone, the e-mail or the name with the birth date
        that ``changes`` would give the record, as the actor may see them. What the record
        keeps as it was is not looked at."""
        return duplicates.find(
            self.session,
            self.ctx,
            self.perms,
            self.match_keys(athlete, changes),
            exclude=athlete.id if athlete is not None else None,
        )

    @staticmethod
    def match_keys(athlete: Athlete | None, changes: Mapping[str, Any]) -> duplicates.MatchKeys:
        """What ``changes`` would give the record to be compared by, if it is new to it."""
        current = snapshot(athlete)
        keys = duplicates.MatchKeys.of({**current, **changes})
        if athlete is None:
            return keys
        return keys.changed_from(duplicates.MatchKeys.of(current))

    def log_confirmed(
        self,
        found: duplicates.Duplicates,
        athlete: Athlete | None,
        change: ChangeRequest | None = None,
    ) -> None:
        """The change log: the actor saw the warning and said it is somebody else. Only
        the ids of the matches and what they share, no values."""
        record(
            self.session,
            "duplicate_confirmed",
            "athlete",
            athlete.id if athlete is not None else None,
            summary=f"change_request:{change.id}" if change is not None else None,
            changes={
                "duplicate_of": [h.athlete_id for h in found.hits],
                "duplicate_by": sorted({r for h in found.hits for r in h.reasons}),
            },
        )

    @staticmethod
    def _replace(direct: dict[str, Any], proposed: dict[str, Any], f: str, value: Any) -> None:
        (direct if f in direct else proposed)[f] = value

    # ---- applying canonical values ----------------------------------------------------

    def create_from(self, values: Mapping[str, Any]) -> Athlete:
        errors = validate_state({**snapshot(None), **values}, self.today())
        if errors:
            raise ValidationFailed(errors)
        a = Athlete(status=AthleteStatus.ACTIVE.value, consent_given=False)
        a.disciplines = []
        self._assign(a, values)
        if a.joined_date is None:
            a.joined_date = self.today()
        self.repo.add(a)
        self.session.flush()
        if values.get("weight_kg"):
            self.add_weight_entry(a, self.today(), parse_kg(values["weight_kg"]), None)
        bus.publish(
            self.session,
            AthleteCreated(
                club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, athlete_id=a.id
            ),
        )
        return a

    def update_from(self, a: Athlete, values: Mapping[str, Any]) -> Athlete:
        errors = validate_state({**snapshot(a), **values}, self.today())
        if errors:
            raise ValidationFailed(errors)
        old_files = []
        if "photo" in values:
            old_files += [a.photo_key, a.photo_thumb_key]
        if "consent_doc" in values:
            old_files.append(a.consent_doc_key)
        self._assign(a, values)
        delete_after_commit(self.session, self.storage, old_files)
        bus.publish(
            self.session,
            AthleteUpdated(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=a.id,
                fields=tuple(sorted(values)),
            ),
        )
        return a

    def _assign_parents(self, a: Athlete, entries: Sequence[Mapping[str, Any]]) -> None:
        """Make the live entries match `entries`: a row keeps its identity (and the
        coach's mark) when the same phone comes back, otherwise rows are reused in order;
        what is left over is removed (soft delete)."""
        live = list(a.parents)
        matched: dict[int, AthleteParent] = {}
        for n, entry in enumerate(entries):
            same = next((p for p in live if entry.get("phone") and p.phone == entry["phone"]), None)
            if same is not None:
                matched[n] = same
                live.remove(same)
        for n, entry in enumerate(entries):
            row = matched.get(n) or (live.pop(0) if live else None)
            if row is None:
                row = AthleteParent(club_id=self.ctx.club_id)
                a.parent_rows.append(row)
            row.position = n
            for key in PARENT_KEYS:
                if key != WAYS_FIELD:
                    setattr(row, key, entry.get(key))
            # A request made before there were ways says nothing about them.
            ways = entry.get(WAYS_FIELD, row.contact_ways if n in matched else None)
            row.contact_ways = _reachable(ways, entry)
        for row in live:
            row.deleted_at = utcnow()
            row.verified_at = None
            row.verified_by = None
        a.updated_at = utcnow()
        a.parent_rows.sort(key=lambda p: p.position)

    def _assign(self, a: Athlete, values: Mapping[str, Any]) -> None:
        for f, v in values.items():
            if f == "weight_kg":
                continue
            if f == "parents":
                self._assign_parents(a, v or [])
                continue
            if f == "disciplines":
                chosen = list(self.disciplines.by_ids(v or []))
                picked = {d.id for d in chosen}
                # Forms offer only active disciplines: links to switched-off ones are
                # kept, so switching a discipline on again restores them.
                kept = [d for d in a.disciplines if not d.is_active and d.id not in picked]
                a.disciplines = [*chosen, *kept]
            elif f == "photo":
                a.photo_key = v["full"] if v else None
                a.photo_thumb_key = v["thumb"] if v else None
            elif f == "consent_doc":
                a.consent_doc_key = v
            elif f == "member_club":
                a.member_club = self.session.get(MemberClub, v) if v else None
                a.member_club_id = v
            elif f in DATE_FIELDS:
                setattr(a, f, _parse_date(v))
            else:
                setattr(a, f, v)
        # Also when only the number went (by hand, by an approved request): its way goes too.
        a.contact_ways = usable_ways(a.contact_ways, phone=a.phone, email=a.email)
        rebuild_search(a)

    # ---- the coach's mark on a parent's contact ---------------------------------------

    def can_verify_parents(self) -> bool:
        """Confirming a parent's contact is a direct edit of contact data: "propose" is
        not enough, and the athlete's or a parent's own edit never sets it."""
        return self.perms.can(f"{CONTACTS}.update")

    def parent(self, a: Athlete, parent_id: str) -> AthleteParent:
        found = next((p for p in a.parents if p.id == parent_id), None)
        if found is None:
            raise NotFound(f"AthleteParent {parent_id}")
        return found

    def set_parent_verified(self, a: Athlete, parent_id: str, verified: bool) -> AthleteParent:
        if not self.can_verify_parents():
            raise PermissionDenied(f"{CONTACTS}.update")
        p = self.parent(a, parent_id)
        if verified and not p.phone:
            raise ValidationFailed({"parents": "athletes.parents.verify_no_phone"})
        if verified == (p.verified_at is not None):
            return p
        p.verified_at = utcnow() if verified else None
        p.verified_by = self.ctx.actor.user_id if verified else None
        a.updated_at = utcnow()
        self.session.flush()
        bus.publish(
            self.session,
            AthleteUpdated(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=a.id,
                fields=("parents",),
            ),
        )
        return p

    # ---- weight -----------------------------------------------------------------------

    def add_weight(
        self, a: Athlete, raw_date: Any, raw_kg: Any, note: str | None
    ) -> WeightEntry | ChangeRequest:
        decision = self.perms.require(f"{WEIGHT}.create", allow_propose=True)
        errors: dict[str, str] = {}
        try:
            measured = _parse_date(raw_date) or self.today()
            if measured > self.today():
                errors["measured_on"] = "athletes.error.future"
        except ValueError:
            errors["measured_on"] = "athletes.error.date"
            measured = self.today()
        try:
            kg = parse_kg(raw_kg)
        except ValueError:
            errors["weight_kg"] = "athletes.error.weight"
            kg = Decimal(0)
        note = " ".join((note or "").split())[:500] or None
        if errors:
            raise ValidationFailed(errors)
        if decision == Decision.PROPOSE:
            return ChangeRequestService(self.session, self.ctx).propose(
                "athlete_weight",
                "create",
                {"measured_on": measured.isoformat(), "weight_kg": str(kg), "note": note},
                entity_id=a.id,
            )
        return self.add_weight_entry(a, measured, kg, note)

    def add_weight_entry(
        self, a: Athlete, measured: date, kg: Decimal, note: str | None
    ) -> WeightEntry:
        entry = self.weights.add(
            WeightEntry(athlete_id=a.id, measured_on=measured, weight_kg=kg, note=note)
        )
        self.session.flush()
        self.refresh_current_weight(a)
        bus.publish(
            self.session,
            WeightRecorded(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=a.id,
                weight_kg=str(kg),
                measured_on=measured.isoformat(),
            ),
        )
        return entry

    def weight_history(self, a: Athlete) -> Sequence[WeightEntry]:
        return self.weights.list(
            self.weights.query()
            .where(WeightEntry.athlete_id == a.id)
            .order_by(WeightEntry.measured_on, WeightEntry.created_at)
        )

    def refresh_current_weight(self, a: Athlete) -> None:
        latest = self.session.scalar(
            self.weights.query()
            .where(WeightEntry.athlete_id == a.id)
            .order_by(WeightEntry.measured_on.desc(), WeightEntry.created_at.desc())
            .limit(1)
        )
        a.current_weight_kg = latest.weight_kg if latest else None

    def delete_weight(self, a: Athlete, entry_id: str) -> None:
        entry = self.weights.get(entry_id)
        if entry.athlete_id != a.id:
            raise PermissionDenied(f"{WEIGHT}.delete")
        self.weights.soft_delete(entry)
        self.session.flush()
        self.refresh_current_weight(a)

    # ---- lifecycle (admin only, enforced by the repository) ---------------------------

    def delete(self, a: Athlete) -> None:
        self.repo.soft_delete(a)
        bus.publish(
            self.session,
            AthleteDeleted(
                club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, athlete_id=a.id
            ),
        )

    def restore(self, a: Athlete) -> None:
        self.repo.restore(a)
        bus.publish(
            self.session,
            AthleteRestored(
                club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, athlete_id=a.id
            ),
        )

    def documents(self, a: Athlete) -> list[AthleteDocuments]:
        """The documents other modules keep for the athlete (``athlete.files``), in the
        order of the providers: what a deletion for good takes along. Read for every
        module, on or off for the club: its rows go with the athlete either way."""
        return self.documents_of([a.id])[a.id]

    def documents_of(self, athlete_ids: Sequence[str]) -> dict[str, list[AthleteDocuments]]:
        """:meth:`documents` of many athletes, each module asked once for all of them."""
        found: dict[str, list[AthleteDocuments]] = {i: [] for i in athlete_ids}
        providers = [p for _m, p in registry.extensions(ATHLETE_FILES)]
        for provider in sorted(providers, key=lambda p: (p.order, p.key)):
            kept = provider.documents(self.session, self.ctx.club_id, list(found))
            for athlete_id, docs in kept.items():
                if docs.count:
                    found[athlete_id].append(docs)
        return found

    def kept_reason(self, a: Athlete) -> str | None:
        """Why the card must not be removed for good (a locale key); None: it may."""
        return kept_athletes(self.session, self.ctx.club_id, [a.id]).get(a.id)

    def purge(self, a: Athlete) -> None:
        """Hard delete (admin, explicit confirmation in the UI). The athlete's own files
        and those of the documents other modules keep for them go after commit.

        Refused, for every caller alike (the profile, the trash by hand, «Очистити все»
        and the daily job), while a module says the athlete still holds something
        (``refusal_key``) or that something must outlive the card (``kept_athletes``):
        the database would remove the memberships, payments and fees with the row, with
        no entry in the change log."""
        kept = self.documents(a)
        for docs in kept:
            if docs.refusal_key is not None:
                raise PurgeKept({"_": docs.refusal_key})
        reason = self.kept_reason(a)
        if reason is not None:
            raise PurgeKept({"_": reason})
        files = [a.photo_key, a.photo_thumb_key, a.consent_doc_key]
        for docs in kept:
            files.extend(docs.keys)
        for w in self.session.scalars(select(WeightEntry).where(WeightEntry.athlete_id == a.id)):
            self.session.delete(w)
        self.repo.purge(a)
        delete_after_commit(self.session, self.storage, files)
