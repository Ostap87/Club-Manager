"""The "athletes" report dataset (M2 filters). Other modules extend it through the
``report.extension`` point (belts, results, documents...)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.filters import day, ends_of
from app.core.i18n import Translator
from app.core.reports import Chip, Dataset, Link, ReportColumn, ReportFilter, ReportKind, RunContext
from app.modules.athletes import queries
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.domain import age_group, age_on, format_phone, is_minor
from app.modules.athletes.models import Athlete, AthleteStatus, Attire, Sex
from app.modules.athletes.service import (
    CONTACTS,
    CORE,
    DOCUMENTS,
    IDENTITY,
    NOTES,
    WEIGHT,
    AgeGroupService,
    DisciplineService,
    MemberClubService,
)

G_PROFILE = "athletes.report.group.profile"
G_TRAINING = "athletes.report.group.training"


def _query(_session: Session, ctx: ClubContext) -> Select[Any]:
    stmt = (
        select(Athlete)
        .where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None))
        .order_by(Athlete.sort_name)
    )
    return queries.scoped(stmt, ctx)


def _club_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    opts = [(c.id, c.label) for c in MemberClubService(session, ctx).visible()]
    return [*opts, (queries.NO_CLUB, t.gettext("athletes.clubs.none"))]


def _id_doc_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [
        ("missing", t.gettext("athletes.report.id_doc_missing")),
        ("expired", t.gettext("athletes.report.id_doc_expired")),
        ("no_sport_passport", t.gettext("athletes.report.no_sport_passport")),
    ]


def _id_doc(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    if value == "missing":
        return stmt.where(Athlete.id_doc_number.is_(None), Athlete.birth_cert_number.is_(None))
    if value == "expired":
        return stmt.where(Athlete.id_doc_valid_until < rc.today)
    if value == "no_sport_passport":
        return stmt.where(Athlete.sport_passport_number.is_(None))
    return stmt


def _discipline_options(
    session: Session, ctx: ClubContext, _t: Translator
) -> list[tuple[str, str]]:
    return [(d.id, d.name) for d in DisciplineService(session, ctx).list(active_only=True)]


def _attire_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [(a.value, t.gettext(f"athletes.attire.{a.value}")) for a in Attire]


def _age_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [
        (g.key, g.name or t.gettext(g.label_key)) for g in AgeGroupService(session, ctx).groups()
    ]


def _age_label(a: Athlete, rc: RunContext) -> str:
    g = age_group(a.birth_date, rc.today, AgeGroupService(rc.session, rc.ctx).groups())
    return "" if g is None else (g.name or rc.t.gettext(g.label_key))


def _parents_phones(a: Athlete) -> str | None:
    """The parents' phones in the order of the entries, an empty place for an entry
    without one (so that the import matches each phone to its name)."""
    phones = [format_phone(p.phone) if p.phone else "" for p in a.parents]
    return ", ".join(phones) if any(phones) else None


def _parents_names(a: Athlete, rc: RunContext) -> str:
    """The parents / guardians: "Name (relation)", joined with "; "."""
    out = []
    for p in a.parents:
        relation = rc.t.gettext(f"athletes.parents.relation.{p.relation}") if p.relation else ""
        out.append(" ".join(x for x in (p.name or "", f"({relation})" if relation else "") if x))
    return "; ".join(x for x in out if x)


def _status_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [(s.value, t.gettext(f"athletes.status.{s.value}")) for s in AthleteStatus]


def _minor(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    cond = queries.minor_cond(rc.today)
    return stmt.where(cond if value == "yes" else ~cond)


def _consent(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    return stmt.where(queries.minor_cond(rc.today), Athlete.consent_given.is_(False))


def _consent_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [("missing", t.gettext("athletes.consent_missing"))]


def _weight(stmt: Select[Any], value: Any, _rc: RunContext) -> Select[Any]:
    lo, hi = value
    if lo is not None:
        stmt = stmt.where(Athlete.current_weight_kg >= lo)
    if hi is not None:
        stmt = stmt.where(Athlete.current_weight_kg <= hi)
    return stmt


def _years(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    return stmt.where(queries.aged(*value, rc.today))


def _born(stmt: Select[Any], value: Any, _rc: RunContext) -> Select[Any]:
    first, last = (day(v) if v else None for v in ends_of(value))
    return stmt.where(queries.born_between(first, last))


def _birthday_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [(k, t.gettext(f"athletes.filter.birthday.{k}")) for k in queries.BIRTHDAYS]


def _sex_options(_s: Session, _c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    return [(s.value, t.gettext(f"athletes.sex.{s.value}")) for s in Sex]


def _sex_list_options(s: Session, c: ClubContext, t: Translator) -> list[tuple[str, str]]:
    """Not offered while nobody's card says it."""
    known = s.scalar(
        queries.scoped(
            select(Athlete.id).where(
                Athlete.club_id == c.club_id, Athlete.deleted_at.is_(None), Athlete.sex.is_not(None)
            ),
            c,
        ).limit(1)
    )
    return _sex_options(s, c, t) if known else []


STATUS_COLORS = {"active": "emerald", "paused": "amber", "left": "slate"}


def _age(a: Athlete, rc: RunContext) -> int:
    return age_on(a.birth_date, rc.today)


FILTERS = [
    ReportFilter(
        "club",
        "athletes.field.member_club",
        "multi",
        CORE,
        lambda s, v, rc: s.where(queries.in_clubs(v)),
        _club_options,
        G_PROFILE,
        order=5,
    ),
    ReportFilter(
        "id_doc",
        "athletes.section.identity",
        "choice",
        IDENTITY,
        _id_doc,
        _id_doc_options,
        G_PROFILE,
        order=80,
    ),
    ReportFilter(
        "q",
        "athletes.filter.search",
        "text",
        CORE,
        lambda s, v, rc: s.where(queries.search(v, contacts=rc.can_read(CONTACTS), births=True)),
        None,
        G_PROFILE,
        order=1,
    ),
    ReportFilter(
        "discipline",
        "athletes.field.disciplines",
        "multi",
        CORE,
        lambda s, v, rc: s.where(queries.has_disciplines(expand_ids(rc.session, rc.ctx, v))),
        _discipline_options,
        G_TRAINING,
        order=10,
    ),
    ReportFilter(
        "attire",
        "athletes.filter.attire",
        "choice",
        CORE,
        lambda s, v, rc: s.where(queries.has_attire(v)),
        _attire_options,
        G_TRAINING,
        order=20,
    ),
    ReportFilter(
        "weight",
        "athletes.field.current_weight",
        "range",
        WEIGHT,
        _weight,
        group=G_TRAINING,
        unit="athletes.unit.kg",
        order=30,
    ),
    ReportFilter(
        "age_group",
        "athletes.filter.age_group",
        "multi",
        CORE,
        lambda s, v, rc: s.where(
            queries.in_age_groups(v, rc.today, AgeGroupService(rc.session, rc.ctx).groups())
        ),
        _age_options,
        G_PROFILE,
        order=40,
    ),
    ReportFilter(
        "years",
        "athletes.filter.years",
        "range",
        CORE,
        _years,
        group=G_PROFILE,
        unit="athletes.unit.years",
        order=41,
        list_filter=True,
        section="person",
    ),
    ReportFilter(
        "born",
        "athletes.field.birth_date",
        "dates",
        CORE,
        _born,
        group=G_PROFILE,
        order=42,
        list_filter=True,
        section="person",
    ),
    ReportFilter(
        "birthday",
        "athletes.filter.birthday",
        "choice",
        CORE,
        lambda s, v, rc: s.where(queries.birthday(v, rc.today)),
        _birthday_options,
        G_PROFILE,
        order=43,
        list_filter=True,
        section="person",
    ),
    ReportFilter(
        "sex",
        "athletes.field.sex",
        "choice",
        CORE,
        lambda s, v, rc: s.where(Athlete.sex == v),
        _sex_options,
        G_PROFILE,
        order=44,
        list_filter=True,
        section="person",
        list_options=_sex_list_options,
    ),
    ReportFilter("minor", "athletes.filter.minor", "bool", CORE, _minor, None, G_PROFILE, order=50),
    ReportFilter(
        "consent",
        "athletes.field.consent_given",
        "choice",
        DOCUMENTS,
        _consent,
        _consent_options,
        G_PROFILE,
        order=70,
    ),
    ReportFilter(
        "status",
        "athletes.field.status",
        "multi",
        CORE,
        lambda s, v, rc: s.where(Athlete.status.in_(v)),
        _status_options,
        G_PROFILE,
        order=60,
    ),
]


def _col(
    key: str,
    label: str,
    resource: str,
    fn: Any,
    kind: Any = "text",
    default: bool = False,
    order: int = 100,
) -> ReportColumn:
    return ReportColumn(key, label, resource, fn, kind, default, order)


COLUMNS = [
    _col(
        "name",
        "athletes.field.full_name",
        CORE,
        lambda a, rc: Link(a.full_name, f"/athletes/{a.id}"),
        "link",
        True,
        1,
    ),
    _col("last_name", "athletes.field.last_name", CORE, lambda a, rc: a.last_name, order=2),
    _col("first_name", "athletes.field.first_name", CORE, lambda a, rc: a.first_name, order=3),
    _col("patronymic", "athletes.field.patronymic", CORE, lambda a, rc: a.patronymic, order=4),
    _col("nickname", "athletes.field.nickname", CORE, lambda a, rc: a.nickname, order=5),
    _col(
        "birth_date",
        "athletes.field.birth_date",
        CORE,
        lambda a, rc: a.birth_date,
        "date",
        order=10,
    ),
    _col("age", "athletes.field.age", CORE, _age, "number", True, 11),
    _col(
        "age_group",
        "athletes.filter.age_group",
        CORE,
        _age_label,
        order=12,
    ),
    _col(
        "minor",
        "athletes.filter.minor",
        CORE,
        lambda a, rc: is_minor(a.birth_date, rc.today),
        "badge",
        order=13,
    ),
    _col(
        "sex",
        "athletes.field.sex",
        CORE,
        lambda a, rc: rc.t.gettext(f"athletes.sex.{a.sex}") if a.sex else None,
        order=14,
    ),
    _col(
        "disciplines",
        "athletes.field.disciplines",
        CORE,
        lambda a, rc: [Chip(d.name, d.color) for d in a.disciplines if d.is_active],
        "chips",
        True,
        20,
    ),
    _col(
        "status",
        "athletes.field.status",
        CORE,
        lambda a, rc: Chip(
            rc.t.gettext(f"athletes.status.{a.status}"), STATUS_COLORS.get(a.status, "muted")
        ),
        "badge",
        True,
        21,
    ),
    _col(
        "weight",
        "athletes.field.current_weight",
        WEIGHT,
        lambda a, rc: a.current_weight_kg,
        "number",
        True,
        30,
    ),
    _col(
        "weight_class",
        "athletes.field.weight_class_target",
        CORE,
        lambda a, rc: a.weight_class_target,
        order=31,
    ),
    _col(
        "joined", "athletes.field.joined_date", CORE, lambda a, rc: a.joined_date, "date", order=32
    ),
    _col(
        "phone",
        "athletes.field.phone",
        CONTACTS,
        lambda a, rc: format_phone(a.phone),
        "phone",
        default=True,
        order=40,
    ),
    _col("email", "athletes.field.email", CONTACTS, lambda a, rc: a.email, order=41),
    _col("address", "athletes.field.address", CONTACTS, lambda a, rc: a.address, order=42),
    _col(
        "emergency",
        "athletes.field.emergency_name",
        CONTACTS,
        lambda a, rc: a.emergency_name,
        order=43,
    ),
    _col(
        "emergency_phone",
        "athletes.field.emergency_phone",
        CONTACTS,
        lambda a, rc: format_phone(a.emergency_phone),
        "phone",
        order=44,
    ),
    _col(
        "parents",
        "athletes.field.parents",
        CONTACTS,
        lambda a, rc: _parents_names(a, rc) or None,
        order=45,
    ),
    _col(
        "parents_phone",
        "athletes.field.parents_phone",
        CONTACTS,
        lambda a, rc: _parents_phones(a),
        "phone",
        order=46,
    ),
    _col(
        "consent",
        "athletes.field.consent_given",
        DOCUMENTS,
        lambda a, rc: a.consent_given if is_minor(a.birth_date, rc.today) else None,
        "badge",
        order=50,
    ),
    _col("notes", "athletes.field.notes", NOTES, lambda a, rc: a.notes, order=60),
    _col(
        "club",
        "athletes.field.member_club",
        CORE,
        lambda a, rc: (
            Chip(a.member_club.label, a.member_club.color)
            if a.member_club is not None and a.member_club.deleted_at is None
            else None
        ),
        "badge",
        order=6,
    ),
    _col(
        "id_doc_type",
        "athletes.field.id_doc_type",
        IDENTITY,
        lambda a, rc: (
            rc.t.gettext(f"athletes.id_doc_type.{a.id_doc_type}") if a.id_doc_type else None
        ),
        order=70,
    ),
    *[
        _col(f, f"athletes.field.{f}", IDENTITY, (lambda a, rc, f=f: getattr(a, f)), kind, order=o)
        for o, (f, kind) in enumerate(
            [
                ("id_doc_series", "text"),
                ("id_doc_number", "text"),
                ("id_doc_issued_by", "text"),
                ("id_doc_issued_on", "date"),
                ("id_doc_valid_until", "date"),
                ("id_doc_record_no", "text"),
                ("tax_number", "text"),
                ("birth_cert_series", "text"),
                ("birth_cert_number", "text"),
                ("birth_cert_issued_by", "text"),
                ("birth_cert_issued_on", "date"),
                ("sport_passport_number", "text"),
                ("sport_passport_issued_on", "date"),
            ],
            start=71,
        )
    ],
]

DATASET = Dataset(
    key="athletes",
    label_key="athletes.report.dataset",
    resource=CORE,
    query=_query,
    row_id=lambda a: a.id,
    filters=FILTERS,
    columns=COLUMNS,
    row_url=lambda a: f"/athletes/{a.id}",
    icon="users",
)


KINDS = [
    ReportKind(
        "roster",
        "athletes.report.kind.roster",
        "athletes.report.kind.roster.about",
        columns=("name", "age", "club", "disciplines", "weight", "status", "joined"),
        filters=("q", "club", "discipline", "age_group", "status"),
        preset={"status": ["active", "paused"]},
        icon="users",
        order=10,
    ),
    ReportKind(
        "contacts",
        "athletes.report.kind.contacts",
        "athletes.report.kind.contacts.about",
        columns=("name", "phone", "email", "parents", "parents_phone", "emergency_phone"),
        filters=("q", "club", "minor"),
        needs=("phone",),
        preset={"status": ["active", "paused"]},
        icon="phone",
        order=20,
    ),
    ReportKind(
        "documents",
        "athletes.report.kind.documents",
        "athletes.report.kind.documents.about",
        columns=("name", "birth_date", "consent", "id_doc_type", "id_doc_valid_until"),
        filters=("consent", "id_doc", "club"),
        needs=("consent",),
        preset={"status": ["active", "paused"]},
        icon="document",
        order=60,
    ),
]


EXPORT_COLUMNS = frozenset(
    {
        "last_name",
        "first_name",
        "patronymic",
        "birth_date",
        "age",
        "disciplines",
        "status",
        "weight",
        "phone",
        "email",
        "emergency",
        "emergency_phone",
        "parents",
        "parents_phone",
        "consent",
        "joined",
        "club",
    }
)


def report_filters(f: queries.AthleteFilter) -> dict[str, Any]:
    """Translate the athletes-list filter into report-dataset filter values."""
    out: dict[str, Any] = {}
    if f.clubs:
        out["club"] = list(f.clubs)
    if f.q:
        out["q"] = f.q
    if f.disciplines:
        out["discipline"] = list(f.disciplines)
    if f.attire:
        out["attire"] = f.attire
    if f.age_groups:
        out["age_group"] = list(f.age_groups)
    if f.minor:
        out["minor"] = f.minor
    if f.statuses:
        out["status"] = list(f.statuses)
    elif f.hides_left:
        out["status"] = [s.value for s in AthleteStatus if s != AthleteStatus.LEFT]
    if f.weight_min is not None or f.weight_max is not None:
        out["weight"] = [
            None if f.weight_min is None else float(f.weight_min),
            None if f.weight_max is None else float(f.weight_max),
        ]
    if f.consent_missing:
        out["consent"] = "missing"
    out.update(f.extra)  # module filters (``list_filter``) keep their own keys
    return out
