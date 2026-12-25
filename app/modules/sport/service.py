"""Sport reference data services and federation memberships."""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.csvfile import BROKEN, csv_rows, refuse_not_csv
from app.core.db import BusinessModel
from app.core.errors import ValidationFailed
from app.core.models import ChangeRequest
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import csv_plain, csv_safe
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.disciplines import codes_with_parents
from app.modules.athletes.models import Athlete, Attire, Discipline, Sex
from app.modules.athletes.records import Cleaner, RecordChangeHandler, RecordService, Saved
from app.modules.athletes.service import DISCIPLINE_COLORS, DisciplineService
from app.modules.sport.models import (
    Federation,
    FederationMembership,
    FederationScope,
    Rank,
    WeightCategory,
)

MEMBERSHIP = "athlete.federation"
REFERENCE = "sport.reference"

BJJ = ("bjj_gi", "bjj_nogi")
INTL, NATL = FederationScope.INTERNATIONAL.value, FederationScope.NATIONAL.value
# (code, short name, full name, scope, discipline codes, url)
DEFAULT_FEDERATIONS: tuple[tuple[str, str, str, str, tuple[str, ...], str | None], ...] = (
    ("ibjjf", "IBJJF", "International Brazilian Jiu-Jitsu Federation", INTL, BJJ, None),
    ("ajp", "AJP", "Abu Dhabi Jiu-Jitsu Pro", INTL, BJJ, None),
    ("sjjif", "SJJIF", "Sport Jiu-Jitsu International Federation", INTL, BJJ, None),
    ("jjif", "JJIF", "Ju-Jitsu International Federation", INTL, BJJ, None),
    ("ufbjj", "UFBJJ", "UFBJJ (УФБДД)", NATL, BJJ, None),
    ("ubjjf", "UBJJF", "UBJJF", NATL, BJJ, None),
    ("ua_jj_league", "Ліга ДД", "Ліга Джиу-Джитсу України", NATL, BJJ, None),
    ("uww", "UWW", "United World Wrestling", INTL, ("grappling", "pankration"), None),
    ("adcc", "ADCC", "ADCC", INTL, ("grappling",), None),
    ("naga", "NAGA", "NAGA", INTL, ("grappling",), None),
    (
        "vfgu",
        "ВФГУ",
        "Всеукраїнська федерація грепплінгу України",
        NATL,
        ("grappling",),
        "https://www.grappling.org.ua/",
    ),
    ("immaf", "IMMAF", "IMMAF", INTL, ("mma",), None),
    ("gamma", "GAMMA", "GAMMA", INTL, ("mma",), None),
    ("ufc", "UFC", "UFC", INTL, ("mma",), None),
    ("pfl", "PFL", "PFL", INTL, ("mma",), None),
    (
        "ua_mma",
        "ФММА",
        "Національна федерація змішаних єдиноборств ММА України",
        NATL,
        ("mma",),
        None,
    ),
    ("wpac", "WPAC", "WPAC", INTL, ("pankration",), None),
    (
        "ua_pankration",
        "ФПУ",
        "Федерація панкратіону України",
        NATL,
        ("pankration",),
        "https://scu.org.ua/federation/federaciya-pankrationu-ukra%D1%97ni-2/",
    ),
)

# (scale, code, name, short name, color, max stripes)
DEFAULT_RANKS: tuple[tuple[str, str, str, str | None, str, int], ...] = (
    ("bjj", "white", "Білий пояс", "Білий", "white", 4),
    ("bjj", "blue", "Синій пояс", "Синій", "blue", 4),
    ("bjj", "purple", "Фіолетовий пояс", "Фіолетовий", "violet", 4),
    ("bjj", "brown", "Коричневий пояс", "Коричневий", "brown", 4),
    ("bjj", "black", "Чорний пояс", "Чорний", "black", 6),
    ("bjj_kids", "white", "Білий пояс", "Білий", "white", 4),
    ("bjj_kids", "grey_white", "Сіро-білий пояс", "Сіро-білий", "slate", 4),
    ("bjj_kids", "grey", "Сірий пояс", "Сірий", "slate", 4),
    ("bjj_kids", "grey_black", "Сіро-чорний пояс", "Сіро-чорний", "slate", 4),
    ("bjj_kids", "yellow_white", "Жовто-білий пояс", "Жовто-білий", "yellow", 4),
    ("bjj_kids", "yellow", "Жовтий пояс", "Жовтий", "yellow", 4),
    ("bjj_kids", "yellow_black", "Жовто-чорний пояс", "Жовто-чорний", "yellow", 4),
    ("bjj_kids", "orange_white", "Помаранчево-білий пояс", "Пом.-білий", "orange", 4),
    ("bjj_kids", "orange", "Помаранчевий пояс", "Помаранчевий", "orange", 4),
    ("bjj_kids", "orange_black", "Помаранчево-чорний пояс", "Пом.-чорний", "orange", 4),
    ("bjj_kids", "green_white", "Зелено-білий пояс", "Зелено-білий", "emerald", 4),
    ("bjj_kids", "green", "Зелений пояс", "Зелений", "emerald", 4),
    ("bjj_kids", "green_black", "Зелено-чорний пояс", "Зелено-чорний", "emerald", 4),
    ("sport", "zms", "Заслужений майстер спорту України", "ЗМС", "amber", 0),
    ("sport", "msmk", "Майстер спорту України міжнародного класу", "МСМК", "amber", 0),
    ("sport", "ms", "Майстер спорту України", "МС", "amber", 0),
    ("sport", "kms", "Кандидат у майстри спорту", "КМС", "orange", 0),
    ("sport", "r1", "I розряд", "I р.", "blue", 0),
    ("sport", "r2", "II розряд", "II р.", "sky", 0),
    ("sport", "r3", "III розряд", "III р.", "teal", 0),
    ("sport", "y1", "I юнацький розряд", "I юн.", "emerald", 0),
    ("sport", "y2", "II юнацький розряд", "II юн.", "emerald", 0),
    ("sport", "y3", "III юнацький розряд", "III юн.", "emerald", 0),
)
SCALES = ("bjj", "bjj_kids", "sport")
BELT_SCALES = frozenset({"bjj", "bjj_kids"})
# Rank scales of the built-in federations (by code); the others award every scale.
DEFAULT_RANK_SCALES: dict[str, str] = {
    **dict.fromkeys(
        ("ibjjf", "ajp", "sjjif", "jjif", "ufbjj", "ubjjf", "ua_jj_league"), "bjj,bjj_kids"
    ),
    **dict.fromkeys(("uww", "vfgu", "ua_mma", "ua_pankration"), "sport"),
}
RANK_COLORS = (*DISCIPLINE_COLORS, "white", "brown", "black", "yellow")


def require_admin(ctx: ClubContext, what: str) -> None:
    if not ctx.actor.is_admin:
        raise PermissionDenied(f"{REFERENCE}.{what}")


def _picked(value: Any) -> list[str]:
    """Checkbox values: a list, or a comma-separated string (JSON / change payloads)."""
    if not value:
        return []
    if isinstance(value, str):
        return [p for p in value.split(",") if p]
    return [str(p) for p in value if p]


def _repo(model: type[Any], session: Session, ctx: ClubContext) -> TenantRepository[Any]:
    class _Repo(TenantRepository[Any]):
        pass

    _Repo.model = model
    return _Repo(session, ctx)


def _ensure(
    session: Session,
    ctx: ClubContext,
    model: type[Any],
    key: Any,
    rows: Sequence[Mapping[str, Any]],
) -> None:
    """Create missing built-in rows lazily (matched by key, including soft-deleted ones,
    so a retired built-in is never re-created)."""
    have = {tuple(r) for r in session.execute(select(*key).where(model.club_id == ctx.club_id))}
    repo = _repo(model, session, ctx)
    added = False
    for row in rows:
        k = tuple(row[c.key] for c in key)
        if k not in have:
            repo.add(model(**row))
            added = True
    if added:
        session.flush()


# ---- federations ----------------------------------------------------------------------


class FederationService:
    FIELDS = (
        "name",
        "short_name",
        "scope",
        "disciplines",
        "rank_scales",
        "url",
        "sort_order",
        "notes",
    )

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = _repo(Federation, session, ctx)

    def ensure_defaults(self) -> None:
        rows = [
            {
                "code": code,
                "short_name": short,
                "name": name,
                "scope": scope,
                "disciplines": ",".join(codes),
                "rank_scales": DEFAULT_RANK_SCALES.get(code),
                "url": url,
                "sort_order": (i + 1) * 10,
            }
            for i, (code, short, name, scope, codes, url) in enumerate(DEFAULT_FEDERATIONS)
        ]
        _ensure(self.session, self.ctx, Federation, (Federation.code,), rows)

    def list(self, *, active_only: bool = False) -> list[Federation]:
        self.ensure_defaults()
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(Federation.is_active.is_(True))
        return list(self.repo.list(stmt.order_by(Federation.sort_order, Federation.short_name)))

    def for_discipline_codes(self, codes: set[str]) -> list[Federation]:
        return [
            f
            for f in self.list(active_only=True)
            if not f.discipline_codes or set(f.discipline_codes) & codes
        ]

    def clean(self, raw: Mapping[str, Any], disciplines: Sequence[Discipline]) -> dict[str, Any]:
        c = Cleaner(raw, "sport")
        known = {d.code for d in disciplines if d.code}
        codes = [p for p in _picked(raw.get("disciplines")) if p in known]
        scales = RankService(self.session, self.ctx).scales()
        picked_scales = set(_picked(raw.get("rank_scales")))
        rank_scales = [s for s in scales if s in picked_scales]
        url = c.text("url", 300)
        if url and not url.startswith(("http://", "https://")):
            c.error("url", "sport.error.url")
        values = {
            "name": c.text("name", 200, required=True),
            "short_name": c.text("short_name", 40, required=True),
            "scope": c.choice("scope", [s.value for s in FederationScope], required=True),
            "disciplines": ",".join(codes),
            "rank_scales": ",".join(rank_scales) or None,
            "url": url,
            "sort_order": c.integer("sort_order", 0, 9999, default=100),
            "notes": c.long_text("notes", 2000),
        }
        c.done()
        return values

    def create(self, raw: Mapping[str, Any]) -> Federation:
        require_admin(self.ctx, "create")
        values = self.clean(raw, DisciplineService(self.session, self.ctx).list())
        obj = self.repo.add(Federation(**values))
        self.session.flush()
        return obj  # type: ignore[no-any-return]

    def update(self, obj: Federation, raw: Mapping[str, Any], *, active: bool) -> Federation:
        require_admin(self.ctx, "update")
        values = self.clean(raw, DisciplineService(self.session, self.ctx).list())
        self.repo.update(obj, {**values, "is_active": active})
        return obj


# ---- ranks ----------------------------------------------------------------------------


class RankService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = _repo(Rank, session, ctx)

    def ensure_defaults(self) -> None:
        rows = []
        order = 0
        for scale, code, name, short, color, stripes in DEFAULT_RANKS:
            order += 10
            rows.append(
                {
                    "scale": scale,
                    "code": code,
                    "name": name,
                    "short_name": short,
                    "color": color,
                    "max_stripes": stripes,
                    "sort_order": order,
                }
            )
        _ensure(self.session, self.ctx, Rank, (Rank.scale, Rank.code), rows)

    def list(self, *, active_only: bool = False, scale: str | None = None) -> list[Rank]:
        self.ensure_defaults()
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(Rank.is_active.is_(True))
        if scale:
            stmt = stmt.where(Rank.scale == scale)
        return list(self.repo.list(stmt.order_by(Rank.scale, Rank.sort_order)))

    def scales(self) -> list[str]:
        seen = list(SCALES)
        for r in self.list():
            if r.scale not in seen:
                seen.append(r.scale)
        return seen

    def by_id(self) -> dict[str, Rank]:
        return {r.id: r for r in self.list()}

    def clean(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        c = Cleaner(raw, "sport")
        scale = (c.text("scale", 32, required=True) or "").lower().replace(" ", "_")
        if scale and not all(ch.isalnum() or ch == "_" for ch in scale):
            c.error("scale", "sport.error.scale")
        values = {
            "scale": scale,
            "name": c.text("name", 100, required=True),
            "short_name": c.text("short_name", 20),
            "color": c.choice("color", RANK_COLORS) or "slate",
            "max_stripes": c.integer("max_stripes", 0, 10, default=0),
            "sort_order": c.integer("sort_order", 0, 9999, default=100),
        }
        c.done()
        return values

    def create(self, raw: Mapping[str, Any]) -> Rank:
        require_admin(self.ctx, "create")
        obj = self.repo.add(Rank(**self.clean(raw)))
        self.session.flush()
        return obj  # type: ignore[no-any-return]

    def update(self, obj: Rank, raw: Mapping[str, Any], *, active: bool) -> Rank:
        require_admin(self.ctx, "update")
        self.repo.update(obj, {**self.clean(raw), "is_active": active})
        return obj


# ---- weight categories ----------------------------------------------------------------

CSV_COLUMNS = (
    "discipline",
    "federation",
    "sex",
    "age_group",
    "attire",
    "name",
    "min_kg",
    "max_kg",
    "sort_order",
)
MAX_CSV_BYTES = 512 * 1024


@dataclass
class ImportReport:
    created: int
    updated: int
    errors: list[tuple[int, str]]


class WeightCategoryService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = _repo(WeightCategory, session, ctx)

    def list(
        self,
        *,
        active_only: bool = False,
        discipline_id: str | None = None,
        federation_id: str | None = None,
    ) -> list[WeightCategory]:
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(WeightCategory.is_active.is_(True))
        if discipline_id:
            stmt = stmt.where(WeightCategory.discipline_id == discipline_id)
        if federation_id:
            stmt = stmt.where(WeightCategory.federation_id == federation_id)
        return list(
            self.repo.list(
                stmt.order_by(
                    WeightCategory.discipline_id.nulls_first(),
                    WeightCategory.federation_id.nulls_first(),
                    WeightCategory.sex.nulls_first(),
                    WeightCategory.age_group.nulls_first(),
                    WeightCategory.sort_order,
                    WeightCategory.max_kg.nulls_first(),
                )
            )
        )

    def names(self) -> list[str]:
        seen: dict[str, None] = {}
        for w in self.list(active_only=True):
            seen.setdefault(w.name, None)
        return list(seen)

    def clean(
        self,
        raw: Mapping[str, Any],
        disciplines: Sequence[Discipline],
        federations: Sequence[Federation],
    ) -> dict[str, Any]:
        c = Cleaner(raw, "sport")
        disc_id = None
        d_raw = str(raw.get("discipline") or "").strip()
        if d_raw:
            match = [
                d
                for d in disciplines
                if d_raw in (d.id, d.code) or d.name.casefold() == d_raw.casefold()
            ]
            if match:
                disc_id = match[0].id
            else:
                c.error("discipline", "sport.error.unknown_discipline")
        fed_id = None
        f_raw = str(raw.get("federation") or "").strip()
        if f_raw:
            fmatch = [
                f
                for f in federations
                if f_raw in (f.id, f.code)
                or f.short_name.casefold() == f_raw.casefold()
                or f.name.casefold() == f_raw.casefold()
            ]
            if fmatch:
                fed_id = fmatch[0].id
            else:
                c.error("federation", "sport.error.unknown_federation")
        lo = c.decimal("min_kg", Decimal(0), Decimal(400))
        hi = c.decimal("max_kg", Decimal(0), Decimal(400))
        if lo is not None and hi is not None and lo > hi:
            c.error("max_kg", "sport.error.kg_range")
        values = {
            "discipline_id": disc_id,
            "federation_id": fed_id,
            "name": c.text("name", 60, required=True),
            "sex": c.choice("sex", [s.value for s in Sex]),
            "age_group": c.text("age_group", 60),
            "attire": c.choice("attire", [a.value for a in Attire]),
            "min_kg": lo.quantize(Decimal("0.1")) if lo is not None else None,
            "max_kg": hi.quantize(Decimal("0.1")) if hi is not None else None,
            "sort_order": c.integer("sort_order", 0, 9999, default=100),
        }
        c.done()
        return values

    def _lookups(self) -> tuple[list[Discipline], list[Federation]]:
        return (
            list(DisciplineService(self.session, self.ctx).list()),
            FederationService(self.session, self.ctx).list(),
        )

    def create(self, raw: Mapping[str, Any]) -> WeightCategory:
        require_admin(self.ctx, "create")
        values = self.clean(raw, *self._lookups())
        obj = self.repo.add(WeightCategory(**values))
        self.session.flush()
        return obj  # type: ignore[no-any-return]

    def delete(self, obj: WeightCategory) -> None:
        require_admin(self.ctx, "delete")
        self.repo.soft_delete(obj)

    def import_csv(self, data: bytes) -> ImportReport:
        """Upsert categories from CSV (header row required; ``;`` or ``,`` separated).

        A row matching an existing category (same discipline, federation, sex, age group,
        attire and name) updates its limits; others are created. Invalid rows are
        reported and skipped; valid rows are kept.
        """
        require_admin(self.ctx, "import")
        if len(data) > MAX_CSV_BYTES:
            raise ValidationFailed({"file": "sport.error.csv_too_big"})
        refuse_not_csv(data)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValidationFailed({"file": "sport.error.csv_encoding"}) from None
        try:
            table = [(line, row) for line, row in enumerate(csv_rows(text), start=1) if any(row)]
        except csv.Error:
            raise ValidationFailed({"file": BROKEN}) from None
        header = [h.strip().lower() for h in table[0][1]] if table else []
        if "name" not in header:
            raise ValidationFailed({"file": "sport.error.csv_header"})
        disciplines, federations = self._lookups()
        existing = {self._key(w): w for w in self.list()}
        created = updated = 0
        errors: list[tuple[int, str]] = []
        for line, row in table[1:]:
            cells = zip(header, row, strict=False)
            norm = {k: csv_plain(v.strip()) for k, v in cells if k}
            if not any(norm.values()):
                continue
            try:
                values = self.clean(norm, disciplines, federations)
            except ValidationFailed as exc:
                field, key = next(iter(exc.errors.items()))
                errors.append((line, f"{field}: {key}"))
                continue
            k = self._key_values(values)
            if k in existing:
                self.repo.update(existing[k], {**values, "is_active": True})
                updated += 1
            else:
                existing[k] = self.repo.add(WeightCategory(**values))
                created += 1
        self.session.flush()
        return ImportReport(created, updated, errors)

    @staticmethod
    def _key_values(v: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            v["discipline_id"],
            v["federation_id"],
            v["sex"],
            (v["age_group"] or "").casefold(),
            v["attire"],
            v["name"].casefold(),
        )

    def _key(self, w: WeightCategory) -> tuple[Any, ...]:
        return self._key_values(
            {
                "discipline_id": w.discipline_id,
                "federation_id": w.federation_id,
                "sex": w.sex,
                "age_group": w.age_group,
                "attire": w.attire,
                "name": w.name,
            }
        )

    def export_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        writer.writerow(CSV_COLUMNS)

        def kg(value: Decimal | None) -> str:
            # A decimal comma, as in the other files: Excel makes a date of 30.10.
            return "" if value is None else str(value).replace(".", ",")

        for w in self.list():
            writer.writerow(
                csv_safe(str(cell))
                for cell in [
                    (w.discipline.code or w.discipline.name) if w.discipline else "",
                    w.federation.short_name if w.federation else "",
                    w.sex or "",
                    w.age_group or "",
                    w.attire or "",
                    w.name,
                    kg(w.min_kg),
                    kg(w.max_kg),
                    w.sort_order,
                ]
            )
        return "\ufeff" + buf.getvalue()


# ---- federation memberships (athlete records) -----------------------------------------


def fee_state(m: FederationMembership, today: date) -> str:
    """paid / unpaid / expired: drives the badge colour."""
    if m.valid_until is not None and m.valid_until < today:
        return "expired"
    if m.season < today.year and m.valid_until is None:
        return "expired"
    return "paid" if m.fee_paid else "unpaid"


FEE_COLORS = {"paid": "emerald", "unpaid": "rose", "expired": "slate"}
FEE_BADGES = {"paid": "badge-success", "unpaid": "badge-danger", "expired": "badge-muted"}


# ---- dependent fields: federation -> discipline, weight category, rank scale ----------


def _codes(d: Discipline) -> set[str]:
    return {c for c in codes_with_parents([d]) if c}


def discipline_allowed(fed: Federation | None, d: Discipline) -> bool:
    """A federation that lists disciplines holds them and their variants; one that lists
    none (or no federation) holds every discipline."""
    if fed is None or not fed.discipline_codes:
        return True
    return bool(_codes(d) & set(fed.discipline_codes))


def federation_disciplines(
    fed: Federation | None, disciplines: Sequence[Discipline], keep: str | None = None
) -> list[Discipline]:
    """Options of the discipline select; ``keep`` (a saved value) stays even if inactive."""
    return [d for d in disciplines if d.id == keep or (d.is_active and discipline_allowed(fed, d))]


def form_disciplines(
    session: Session, ctx: ClubContext, discipline_id: str | None
) -> tuple[list[Discipline], Discipline | None]:
    """The disciplines for a form select and the chosen one. A saved value whose discipline
    was deleted since is found too and stays listed (the server keeps it on save)."""
    items = list(DisciplineService(session, ctx).list())
    disc = next((d for d in items if d.id == discipline_id), None)
    if disc is None and discipline_id:
        with suppress(NotFound):
            disc = _repo(Discipline, session, ctx).get(discipline_id, include_deleted=True)
            items.append(disc)
    return items, disc


def scale_allowed(fed: Federation | None, scale: str) -> bool:
    return fed is None or not fed.scale_keys or scale in fed.scale_keys


def category_fits(w: WeightCategory, discipline: Discipline | None) -> bool:
    """A category without a discipline fits any; one with a discipline needs that
    discipline (or one of its variants)."""
    if w.discipline_id is None:
        return True
    if discipline is None:
        return False
    if w.discipline_id == discipline.id:
        return True
    code = w.discipline.code if w.discipline else None
    return bool(code and code in _codes(discipline))


def federation_categories(
    session: Session,
    ctx: ClubContext,
    fed: Federation,
    discipline: Discipline | None,
    sex: str | None,
    keep: str | None = None,
) -> list[WeightCategory]:
    out = []
    for w in WeightCategoryService(session, ctx).list(federation_id=fed.id):
        if w.id == keep or (
            w.is_active and category_fits(w, discipline) and (not sex or w.sex in (None, sex))
        ):
            out.append(w)
    if keep and all(w.id != keep for w in out):
        # A saved value: listed even if deleted or moved to another federation since.
        with suppress(NotFound):
            out.append(_repo(WeightCategory, session, ctx).get(keep, include_deleted=True))
    return out


def category_groups(items: Sequence[WeightCategory]) -> list[tuple[str, list[WeightCategory]]]:
    """Categories grouped by age group, in the order they come; "" = no age group."""
    groups: dict[str, list[WeightCategory]] = {}
    for w in items:
        groups.setdefault(w.age_group or "", []).append(w)
    return list(groups.items())


class SavedRecordService[M: BusinessModel](RecordService[M]):
    """A record service whose ``clean`` knows the record being edited (``saved``): a
    reference it already holds stays valid even if the referenced row was deleted or no
    longer fits since; a new value must be live and valid."""

    saved: M | None = None

    def update(self, obj: M, raw: Mapping[str, Any]) -> Saved[M]:
        self.saved = obj
        try:
            return super().update(obj, raw)
        finally:
            self.saved = None

    def kept(self, field: str, value: str | None) -> bool:
        """The value is the one the edited record already holds."""
        return bool(value) and self.saved is not None and getattr(self.saved, field) == value

    def with_saved[T: BusinessModel](
        self, items: dict[str, T], model: type[T], field: str
    ) -> dict[str, T]:
        """``items`` plus the row the edited record refers to by ``field``, deleted or not."""
        ref = getattr(self.saved, field) if self.saved is not None else None
        if ref and ref not in items:
            with suppress(NotFound):
                items[ref] = _repo(model, self.session, self.ctx).get(ref, include_deleted=True)
        return items


class SavedRecordChangeHandler(RecordChangeHandler):
    """Applies an update proposal with the record known to ``clean`` (see
    :class:`SavedRecordService`)."""

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = self._service(session, ctx)
        if cr.action == "create" or not isinstance(svc, SavedRecordService):
            return super().apply(session, ctx, cr)
        obj = svc.repo.get(str(cr.entity_id))
        athlete = svc.athletes.get(obj.athlete_id)
        merged = {**svc.snapshot(obj), **cr.payload}
        svc.saved = obj
        try:
            values = svc.clean(merged, athlete)
        finally:
            svc.saved = None
        svc.apply_update(obj, athlete, values)
        return str(obj.id)


class MembershipService(SavedRecordService[FederationMembership]):
    model = FederationMembership
    resource = MEMBERSHIP
    entity_type = "federation_membership"
    fields = (
        "federation_id",
        "discipline_id",
        "weight_category_id",
        "season",
        "member_number",
        "fee_paid",
        "fee_paid_on",
        "fee_amount",
        "valid_until",
        "notes",
    )
    order_by = (FederationMembership.season.desc(), FederationMembership.created_at.desc())

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        c = Cleaner(raw, "sport")
        fed_svc = FederationService(self.session, self.ctx)
        disc_svc = DisciplineService(self.session, self.ctx)
        feds = self.with_saved({f.id: f for f in fed_svc.list()}, Federation, "federation_id")
        discs = self.with_saved({d.id: d for d in disc_svc.list()}, Discipline, "discipline_id")
        today = self.ctx.today()
        fee_paid = c.flag("fee_paid")
        fed_id = c.choice("federation_id", set(feds), required=True)
        fed = feds.get(fed_id or "")
        disc_id = c.choice("discipline_id", set(discs))
        disc = discs.get(disc_id or "")
        # The saved combination stays as it is even if the references changed since.
        same = (
            self.saved is not None
            and self.saved.federation_id == fed_id
            and self.saved.discipline_id == disc_id
        )
        if fed is not None and disc is not None and not same and not discipline_allowed(fed, disc):
            c.error("discipline_id", "sport.error.discipline_federation")
        cat_id = c.text("weight_category_id", 26)
        if cat_id:
            kept = self.kept("weight_category_id", cat_id)
            try:
                cat = _repo(WeightCategory, self.session, self.ctx).get(
                    cat_id, include_deleted=kept
                )
            except NotFound:
                c.error("weight_category_id", "athletes.error.choice")
            else:
                if kept and same:
                    pass
                elif fed is not None and cat.federation_id != fed.id:
                    c.error("weight_category_id", "sport.error.category_federation")
                elif not category_fits(cat, disc):
                    c.error("weight_category_id", "sport.error.category_discipline")
        values = {
            "federation_id": fed_id,
            "discipline_id": disc_id,
            "weight_category_id": cat_id,
            "season": c.integer("season", 1990, today.year + 2, default=today.year),
            "member_number": c.text("member_number", 40),
            "fee_paid": fee_paid,
            "fee_paid_on": c.day("fee_paid_on", not_future=today),
            "fee_amount": c.decimal("fee_amount", Decimal(0), Decimal("1000000")),
            "valid_until": c.day("valid_until"),
            "notes": c.text("notes", 1000),
        }
        if values["fee_paid_on"] and not fee_paid:
            values["fee_paid"] = True
        c.done()
        return values


def membership_service(session: Session, ctx: ClubContext) -> MembershipService:
    return MembershipService(session, ctx, PermissionService(session, ctx.actor))


def federation_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    """Change-request formatter: federation id -> short name."""
    try:
        return str(_repo(Federation, session, ctx).get(str(value), include_deleted=True).short_name)
    except NotFound:
        return str(value)


def discipline_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    """Change-request formatter: discipline id -> name."""
    try:
        return str(_repo(Discipline, session, ctx).get(str(value), include_deleted=True).name)
    except NotFound:
        return str(value)


def category_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    """Change-request formatter: weight category id -> name (with the age group)."""
    try:
        w = _repo(WeightCategory, session, ctx).get(str(value), include_deleted=True)
    except NotFound:
        return str(value)
    return " · ".join(x for x in (w.age_group, w.name) if x)
