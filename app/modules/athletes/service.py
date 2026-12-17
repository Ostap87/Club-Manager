"""Athlete business logic.

Fields are grouped by permission resource (see ``FIELD_GROUPS``). On save every changed
field is routed by the actor's decision for its group: ALLOW applies directly, PROPOSE
goes into one change request for admin approval, DENY rejects the request. The minor
rule (emergency contact required under 18) is validated on the merged state, and again
when an admin approves a proposal.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import Select, delete, insert, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.models import ChangeRequest
from app.core.modules.registry import registry
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import Storage, delete_after_commit, new_key, put_for_row
from app.core.storage.images import CropBox, document, square_photo
from app.core.tenancy import TenantRepository
from app.modules.athletes.disciplines import VARIANT_PARENTS
from app.modules.athletes.domain import (
    AGE_GROUPS,
    AgeGroup,
    fold,
    is_minor,
    normalize_email,
    normalize_phone,
)
from app.modules.athletes.extensions import ATHLETE_FILES, AthleteDocuments
from app.modules.athletes.models import (
    AgeGroupDef,
    Athlete,
    AthleteStatus,
    Attire,
    Discipline,
    IdDocType,
    MemberClub,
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
        "address",
        "emergency_name",
        "emergency_relationship",
        "emergency_phone",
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
        "address": a.address,
        "emergency_name": a.emergency_name,
        "emergency_relationship": a.emergency_relationship,
        "emergency_phone": a.emergency_phone,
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
    return errors


def search_names(
    last: str | None, first: str | None, patronymic: str | None, nickname: str | None
) -> str:
    """What the text search looks in: the names only. Phones and e-mails are matched
    apart, for viewers who may read contacts (``queries.search``)."""
    return fold(" ".join(p or "" for p in (last, first, patronymic, nickname)))[:800]


def rebuild_search(a: Athlete) -> None:
    a.search_text = search_names(a.last_name, a.first_name, a.patronymic, a.nickname)
    a.sort_name = fold(f"{a.last_name} {a.first_name} {a.patronymic or ''}")[:300]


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
        """Active clubs the actor may see (coach scope applies)."""
        clubs = self.list(active_only=True)
        if self.ctx.actor.is_admin:
            return clubs
        allowed = self.coach_clubs(self.ctx.actor.user_id)
        return [c for c in clubs if c.id in allowed]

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

    def _require_admin(self) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied("athlete.member_club.update")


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
    ) -> SaveResult:
        create = athlete is None
        decisions = self.decisions(create=create)
        if create and decisions[CORE] == Decision.DENY:
            raise PermissionDenied(f"{CORE}.create")
        current = snapshot(athlete)
        values = self.clean(raw)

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
        for f in changes:
            if decisions.get(GROUP_OF[f], Decision.DENY) == Decision.DENY:
                raise PermissionDenied(f"{GROUP_OF[f]}.{'create' if create else 'update'}")

        merged = {**current, **changes}
        errors = validate_state(merged, self.today())
        if create and not self.ctx.actor.is_admin and not merged.get("member_club"):
            errors["member_club"] = "athletes.error.club_scope"
        if errors:
            raise ValidationFailed(errors)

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
        return result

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

    def _assign(self, a: Athlete, values: Mapping[str, Any]) -> None:
        for f, v in values.items():
            if f == "weight_kg":
                continue
            if f == "disciplines":
                old = sorted(d.id for d in a.disciplines if d.is_active)
                chosen = list(self.disciplines.by_ids(v or []))
                picked = {d.id for d in chosen}
                # Forms offer only active disciplines: links to switched-off ones are
                # kept, so switching a discipline on again restores them.
                kept = [d for d in a.disciplines if not d.is_active and d.id not in picked]
                a.disciplines = [*chosen, *kept]
                if a.id and old != sorted(v or []):
                    record(
                        self.session,
                        "update",
                        "athlete",
                        a.id,
                        changes={"disciplines": [old, sorted(v or [])]},
                    )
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
        rebuild_search(a)

    # ---- emergency contact verification -----------------------------------------------

    def can_verify_emergency(self) -> bool:
        """Confirming the parent contact is a direct edit of contact data."""
        return self.perms.can(f"{CONTACTS}.update")

    def set_emergency_verified(self, a: Athlete, verified: bool) -> Athlete:
        if not self.can_verify_emergency():
            raise PermissionDenied(f"{CONTACTS}.update")
        if verified and not a.emergency_phone:
            raise ValidationFailed({"emergency_phone": "athletes.emergency.verify_no_phone"})
        if verified == (a.emergency_verified_at is not None):
            return a
        a.emergency_verified_at = utcnow() if verified else None
        a.emergency_verified_by = self.ctx.actor.user_id if verified else None
        self.session.flush()
        bus.publish(
            self.session,
            AthleteUpdated(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=a.id,
                fields=("emergency_verified_at", "emergency_verified_by"),
            ),
        )
        return a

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
        found: list[AthleteDocuments] = []
        providers = [p for _m, p in registry.extensions(ATHLETE_FILES)]
        for provider in sorted(providers, key=lambda p: (p.order, p.key)):
            docs = provider.documents(self.session, self.ctx.club_id, a.id)
            if docs is not None and docs.count:
                found.append(docs)
        return found

    def purge(self, a: Athlete) -> None:
        """Hard delete (admin, explicit confirmation in the UI). The athlete's own files
        and those of the documents other modules keep for them go after commit."""
        files = [a.photo_key, a.photo_thumb_key, a.consent_doc_key]
        for docs in self.documents(a):
            files.extend(docs.keys)
        for w in self.session.scalars(select(WeightEntry).where(WeightEntry.athlete_id == a.id)):
            self.session.delete(w)
        self.repo.purge(a)
        delete_after_commit(self.session, self.storage, files)
