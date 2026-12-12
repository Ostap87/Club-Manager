"""Athlete list filters, shared by the athletes list page and the report dataset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, false, or_, select

from app.core.context import ClubContext
from app.modules.athletes.domain import ADULT_AGE, AGE_GROUPS, fold, years_ago
from app.modules.athletes.models import Athlete, AthleteStatus, Attire, Discipline
from app.modules.athletes.models import athlete_discipline as ad
from app.modules.athletes.models import member_club_coach as mcc

NO_CLUB = "none"

SORTS = ("name", "-name", "age", "-age", "joined", "-joined", "weight", "-weight")


def _dec(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ".")) if raw else None
    except InvalidOperation:
        return None


@dataclass
class AthleteFilter:
    q: str = ""
    clubs: list[str] = field(default_factory=list)  # member club ids or NO_CLUB
    disciplines: list[str] = field(default_factory=list)
    attire: str = ""
    age_groups: list[str] = field(default_factory=list)
    minor: str = ""  # "", "yes", "no"
    statuses: list[str] = field(default_factory=list)
    weight_min: Decimal | None = None
    weight_max: Decimal | None = None
    consent_missing: bool = False
    deleted: bool = False  # admin: show the recycle bin instead
    sort: str = "name"

    @classmethod
    def from_params(cls, params: Mapping[str, Sequence[str]]) -> AthleteFilter:
        def one(k: str) -> str:
            v = params.get(k) or [""]
            return str(v[0]).strip()

        def many(k: str) -> list[str]:
            return [str(v) for v in params.get(k, []) if v]

        group_keys = {g.key for g in AGE_GROUPS}
        return cls(
            q=one("q")[:100],
            clubs=many("club")[:50],
            disciplines=many("discipline"),
            attire=one("attire") if one("attire") in {a.value for a in Attire} else "",
            age_groups=[g for g in many("age") if g in group_keys],
            minor=one("minor") if one("minor") in ("yes", "no") else "",
            statuses=[s for s in many("status") if s in {x.value for x in AthleteStatus}],
            weight_min=_dec(one("wmin")),
            weight_max=_dec(one("wmax")),
            consent_missing=one("consent") == "missing",
            deleted=one("deleted") == "1",
            sort=one("sort") if one("sort") in SORTS else "name",
        )

    @property
    def active_count(self) -> int:
        return sum(
            bool(x)
            for x in (
                self.clubs,
                self.disciplines,
                self.attire,
                self.age_groups,
                self.minor,
                self.statuses,
                self.weight_min is not None or self.weight_max is not None,
                self.consent_missing,
            )
        )

    def to_params(self, **override: Any) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if self.q:
            out.append(("q", self.q))
        out += [("club", c) for c in override.get("clubs", self.clubs)]
        out += [("discipline", d) for d in self.disciplines]
        if self.attire:
            out.append(("attire", self.attire))
        out += [("age", g) for g in self.age_groups]
        if self.minor:
            out.append(("minor", self.minor))
        out += [("status", s) for s in self.statuses]
        if self.weight_min is not None:
            out.append(("wmin", str(self.weight_min)))
        if self.weight_max is not None:
            out.append(("wmax", str(self.weight_max)))
        if self.consent_missing:
            out.append(("consent", "missing"))
        if self.deleted:
            out.append(("deleted", "1"))
        sort = override.get("sort", self.sort)
        if sort != "name":
            out.append(("sort", sort))
        return out


# ---- reusable predicates --------------------------------------------------------------


def search(q: str) -> ColumnElement[bool]:
    terms = fold(q).split()
    return and_(*(Athlete.search_text.contains(t, autoescape=True) for t in terms))


def has_disciplines(ids: Sequence[str]) -> ColumnElement[bool]:
    return Athlete.id.in_(select(ad.c.athlete_id).where(ad.c.discipline_id.in_(ids)))


def has_attire(attire: str) -> ColumnElement[bool]:
    sub = (
        select(ad.c.athlete_id)
        .join(Discipline, Discipline.id == ad.c.discipline_id)
        .where(Discipline.attire == attire)
    )
    return Athlete.id.in_(sub)


def in_age_groups(keys: Sequence[str], today: date) -> ColumnElement[bool]:
    conds = []
    for g in AGE_GROUPS:
        if g.key in keys:
            earliest, latest = g.birth_range(today)
            c = Athlete.birth_date <= latest
            if earliest is not None:
                c = and_(c, Athlete.birth_date > earliest)
            conds.append(c)
    return or_(*conds) if conds else false()


def minor_cond(today: date) -> ColumnElement[bool]:
    return Athlete.birth_date > years_ago(today, ADULT_AGE)


def in_clubs(ids: Sequence[str]) -> ColumnElement[bool]:
    real = [i for i in ids if i != NO_CLUB]
    conds: list[ColumnElement[bool]] = []
    if real:
        conds.append(Athlete.member_club_id.in_(real))
    if NO_CLUB in ids:
        conds.append(Athlete.member_club_id.is_(None))
    return or_(*conds) if conds else false()


def coach_scope(ctx: ClubContext) -> ColumnElement[bool] | None:
    """Coaches see only the athletes of the member clubs they are assigned to.

    A coach without any assignment sees nobody; admins are not limited. Data shared by
    other clubs is never mixed in here: it is only reachable through the read-only share
    views (``sharing.py``), limited to the shared fields. Applied by every athlete query
    entry point (repository, reports, dashboard widgets).
    """
    if ctx.actor.is_admin:
        return None
    if not ctx.actor.user_id:
        return false()
    assigned = select(mcc.c.member_club_id).where(mcc.c.user_id == ctx.actor.user_id)
    return Athlete.member_club_id.in_(assigned)


def scoped(stmt: Select[Any], ctx: ClubContext) -> Select[Any]:
    cond = coach_scope(ctx)
    return stmt if cond is None else stmt.where(cond)


def apply_filter(stmt: Select[Any], f: AthleteFilter, today: date) -> Select[Any]:
    if f.q:
        stmt = stmt.where(search(f.q))
    if f.clubs:
        stmt = stmt.where(in_clubs(f.clubs))
    if f.disciplines:
        stmt = stmt.where(has_disciplines(f.disciplines))
    if f.attire:
        stmt = stmt.where(has_attire(f.attire))
    if f.age_groups:
        stmt = stmt.where(in_age_groups(f.age_groups, today))
    if f.minor == "yes":
        stmt = stmt.where(minor_cond(today))
    elif f.minor == "no":
        stmt = stmt.where(~minor_cond(today))
    if f.statuses:
        stmt = stmt.where(Athlete.status.in_(f.statuses))
    if f.weight_min is not None:
        stmt = stmt.where(Athlete.current_weight_kg >= f.weight_min)
    if f.weight_max is not None:
        stmt = stmt.where(Athlete.current_weight_kg <= f.weight_max)
    if f.consent_missing:
        stmt = stmt.where(minor_cond(today), Athlete.consent_given.is_(False))
    order = {
        "name": (Athlete.sort_name,),
        "-name": (Athlete.sort_name.desc(),),
        "age": (Athlete.birth_date.desc(),),
        "-age": (Athlete.birth_date,),
        "joined": (Athlete.joined_date.desc(),),
        "-joined": (Athlete.joined_date,),
        "weight": (Athlete.current_weight_kg.is_(None), Athlete.current_weight_kg),
        "-weight": (Athlete.current_weight_kg.is_(None), Athlete.current_weight_kg.desc()),
    }[f.sort]
    return stmt.order_by(*order, Athlete.id)
