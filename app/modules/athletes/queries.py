"""Athlete list filters, shared by the athletes list page and the report dataset."""

from __future__ import annotations

import math
import re
from calendar import isleap, monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, extract, false, func, or_, select, true
from sqlalchemy.orm import Session, lazyload

from app.core.context import ClubContext
from app.core.filters import day, number, span
from app.core.names import fold_name
from app.modules.athletes.domain import ADULT_AGE, AGE_GROUPS, AgeGroup, years_ago
from app.modules.athletes.models import (
    Athlete,
    AthleteParent,
    AthleteStatus,
    Attire,
    Discipline,
    MemberClub,
)
from app.modules.athletes.models import athlete_discipline as ad
from app.modules.athletes.models import member_club_coach as mcc

NO_CLUB = "none"

SORTS = ("name", "-name", "age", "-age", "joined", "-joined", "weight", "-weight")


def _dec(raw: str) -> Decimal | None:
    """As the chip reads it (``filters.number``)."""
    value = number(raw)
    return None if value is None else Decimal(str(value))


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
    # The page leaves out those who left until they are asked for (``left``) or a status
    # is chosen. The API and the reports ask with their own status filter: ``by_page``
    # stays False there and nothing is left out.
    left: bool = False
    by_page: bool = False
    sort: str = "name"
    # Filters of other modules (``ReportFilter.list_filter``), in the report builder's
    # format: key -> list of values (multi), [min, max] (range) or one value.
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_params(cls, params: Mapping[str, Sequence[str]]) -> AthleteFilter:
        def one(k: str) -> str:
            v = params.get(k) or [""]
            return str(v[0]).strip()

        def many(k: str) -> list[str]:
            return [str(v) for v in params.get(k, []) if v]

        lightest, heaviest = span(_dec(one("wmin")), _dec(one("wmax")))
        return cls(
            q=one("q")[:100],
            clubs=many("club")[:50],
            disciplines=many("discipline"),
            attire=one("attire") if one("attire") in {a.value for a in Attire} else "",
            age_groups=[g[:32] for g in many("age")][:20],  # unknown keys match nobody
            minor=one("minor") if one("minor") in ("yes", "no") else "",
            statuses=[s for s in many("status") if s in {x.value for x in AthleteStatus}],
            weight_min=lightest,
            weight_max=heaviest,
            consent_missing=one("consent") == "missing",
            deleted=one("deleted") == "1",
            left=one("left") == "1",
            sort=one("sort") if one("sort") in SORTS else "name",
        )

    @property
    def hides_left(self) -> bool:
        return self.by_page and not (self.left or self.statuses or self.deleted)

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
        out += extra_params(self.extra)
        if self.deleted:
            out.append(("deleted", "1"))
        if override.get("left", self.left):
            out.append(("left", "1"))
        sort = override.get("sort", self.sort)
        if sort != "name":
            out.append(("sort", sort))
        return out


def _fmt(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def extra_params(extra: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Module filters as address parameters, in the report builder's format: ``f.<key>``
    repeated for several values, ``f.<key>.min`` / ``.max`` for a range."""
    out: list[tuple[str, str]] = []
    for key, value in extra.items():
        if isinstance(value, Mapping):  # dates
            out += [(f"f.{key}.{end}", str(day)) for end, day in value.items() if day]
        elif (
            isinstance(value, list)
            and len(value) == 2
            and any(isinstance(x, int | float) for x in value)
        ):
            if value[0] is not None:
                out.append((f"f.{key}.min", _fmt(value[0])))
            if value[1] is not None:
                out.append((f"f.{key}.max", _fmt(value[1])))
        elif isinstance(value, list):
            out += [(f"f.{key}", str(v)) for v in value]
        elif value not in (None, ""):
            out.append((f"f.{key}", str(value)))
    return out


def drop_unreadable(f: AthleteFilter, *, weight: bool, documents: bool) -> AthleteFilter:
    """A filter on data the viewer may not read filters nothing (and shows no chip)."""
    if not weight:
        f.weight_min = f.weight_max = None
        if f.sort in ("weight", "-weight"):
            f.sort = "name"
    if not documents:
        f.consent_missing = False
    return f


# ---- interface elements the administrator can hide (Settings -> Interface) -----

UI_FILTERS = "ui:athletes.filters"  # the whole filter panel
UI_CLUB_TABS = "ui:athletes.club_tabs"
# filter field -> element key; hidden filters are dropped from the list, export and API
UI_FILTER_FIELDS = {
    "disciplines": "ui:athletes.filter.discipline",
    "attire": "ui:athletes.filter.attire",
    "age_groups": "ui:athletes.filter.age",
    "minor": "ui:athletes.filter.minor",
    "statuses": "ui:athletes.filter.status",
    "weight": "ui:athletes.filter.weight",
    "consent_missing": "ui:athletes.filter.consent",
}


# The same for the filters of the report dataset a list offers (``filters.athlete_filters``).
UI_LIST_FILTERS = {
    "discipline": UI_FILTER_FIELDS["disciplines"],
    "attire": UI_FILTER_FIELDS["attire"],
    "age_group": UI_FILTER_FIELDS["age_groups"],
    "minor": UI_FILTER_FIELDS["minor"],
    "status": UI_FILTER_FIELDS["statuses"],
    "weight": UI_FILTER_FIELDS["weight"],
    "consent": UI_FILTER_FIELDS["consent_missing"],
    "years": "ui:athletes.filter.years",
    "born": "ui:athletes.filter.born",
    "birthday": "ui:athletes.filter.birthday",
    "sex": "ui:athletes.filter.sex",
}


def restrict(f: AthleteFilter, hidden: frozenset[str]) -> AthleteFilter:
    """Drop the filters the administrator hid from this user (they then filter nothing)."""
    if not hidden:
        return f
    if UI_CLUB_TABS in hidden:
        f.clubs = []
    for name, key in UI_FILTER_FIELDS.items():
        if key not in hidden:
            continue
        if name == "weight":
            f.weight_min = f.weight_max = None
        elif name == "consent_missing":
            f.consent_missing = False
        elif name in ("attire", "minor"):
            setattr(f, name, "")
        else:
            setattr(f, name, [])
    return f


# ---- reusable predicates --------------------------------------------------------------


PHONE_MIN_DIGITS = 3
# What a phone is typed or pasted with, the signs of other programs included.
_PHONE_PUNCT = str.maketrans(
    "", "", " +()-.\u00a0\u2007\u2009\u202f\u2010\u2011\u2012\u2013\u2014\u2212"
)


def phone_digits(q: str) -> str | None:
    """The digits to look for when the query is a phone, None when it is not one (fewer
    than three digits typed, or not only digits and « +()-»). Phones are stored as
    E.164, so a query with the country code ("+380 67 123") or the trunk 0 ("067 123")
    becomes the start of the stored number ("38067123") and keeps the operator code;
    anything else ("67 123") is looked for as typed."""
    raw = q.strip().translate(_PHONE_PUNCT)
    if len(raw) < PHONE_MIN_DIGITS or not raw.isdigit():
        return None
    if raw.startswith("380"):
        return raw
    if raw.startswith("0"):
        return "38" + raw
    return raw


_TYPED_DAY = re.compile(r"(?:(?:(\d{1,2})[./])?(\d{1,2})[./])?((?:19|20)\d{2})")


def typed_birth(q: str) -> tuple[date, date] | None:
    """The first and the last birth date the query means: a day (12.03.2010, 2010-03-12), a
    month (03.2010) or a year (2010); None when it is none of them."""
    if re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", q.strip()):
        found_day = day(q.strip())
        return (found_day, found_day) if found_day else None
    found = _TYPED_DAY.fullmatch(q.strip())
    if found is None:
        return None
    d, month, year = (int(x) if x else None for x in found.groups())
    assert year is not None
    try:
        if month is None:
            return date(year, 1, 1), date(year, 12, 31)
        if d is None:
            return date(year, month, 1), date(year, month, monthrange(year, month)[1])
        return date(year, month, d), date(year, month, d)
    except ValueError:
        return None


def _phone_like(column: Any, digits: str) -> ColumnElement[bool]:
    stored = func.replace(column, "+", "")
    if digits.startswith("380"):
        return stored.startswith(digits, autoescape=True)
    return stored.contains(digits, autoescape=True)


def search(q: str, *, contacts: bool = False, births: bool = False) -> ColumnElement[bool]:
    """Every word of the query, in any order, in the names (last, first, patronymic,
    nickname), or the birth date typed as a day, a month or a year (``births``: the viewer
    may read the athletes, not only see their names in a list). With ``contacts`` (the
    viewer may read contacts) the e-mail and the phone match too: the athlete's own and
    the parents'."""
    if not q.strip():
        return true()
    # «Бойко 2005»: the words of a name and a birth date stand in any order.
    words = q.split()
    born = [d for w in words if (d := typed_birth(w))] if births else []
    name = " ".join(w for w in words if not (births and typed_birth(w)))
    terms = fold_name(name).split()
    conds: list[ColumnElement[bool]] = []
    if (terms or born) and (terms or not name):  # not only signs names are compared without
        conds.append(
            and_(
                *(Athlete.search_text.contains(t, autoescape=True) for t in terms),
                *(Athlete.birth_date.between(*d) for d in born),
            )
        )
    if contacts:
        # "03.2012" is a month, not the start of a phone.
        digits = None if "." in q and typed_birth(q) else phone_digits(q)
        if digits:
            parents = select(AthleteParent.athlete_id).where(
                AthleteParent.deleted_at.is_(None),
                _phone_like(AthleteParent.phone, digits),
            )
            conds += [_phone_like(Athlete.phone, digits), Athlete.id.in_(parents)]
        mail = q.strip().lower()
        if len(mail.split()) == 1:
            conds.append(func.lower(Athlete.email).contains(mail, autoescape=True))
    return or_(false(), *conds)


def aged(lo: float | None, hi: float | None, today: date) -> ColumnElement[bool]:
    """From ``lo`` to ``hi`` full years today, both included."""
    conds: list[ColumnElement[bool]] = [true()]
    if lo is not None:
        conds.append(Athlete.birth_date <= years_ago(today, _years(math.ceil(lo))))
    if hi is not None:
        conds.append(Athlete.birth_date > years_ago(today, _years(math.floor(hi)) + 1))
    return and_(*conds)


def _years(value: int) -> int:
    return min(max(value, 0), 150)


def born_between(first: date | None, last: date | None) -> ColumnElement[bool]:
    conds: list[ColumnElement[bool]] = [true()]
    if first is not None:
        conds.append(Athlete.birth_date >= first)
    if last is not None:
        conds.append(Athlete.birth_date <= last)
    return and_(*conds)


BIRTHDAYS = ("today", "week", "month", "next_month")


def birthday(when: str, today: date) -> ColumnElement[bool]:
    """Whose birthday is today, in the seven days from today, this month or the next one.
    Somebody born on 29 February has it on the 28th in a common year."""
    month = extract("month", Athlete.birth_date)
    if when == "month":
        return month == today.month
    if when == "next_month":
        return month == today.month % 12 + 1
    if when not in ("today", "week"):
        return true()
    days = [today + timedelta(days=n) for n in range(1 if when == "today" else 7)]
    pairs = {(d.month, d.day) for d in days}
    if (2, 28) in pairs and not isleap(next(d for d in days if (d.month, d.day) == (2, 28)).year):
        pairs.add((2, 29))
    day = extract("day", Athlete.birth_date)
    return or_(*(and_(month == m, day == d) for m, d in sorted(pairs)))


def has_disciplines(ids: Sequence[str]) -> ColumnElement[bool]:
    """Athletes in any of the disciplines; a switched-off discipline matches nobody."""
    sub = (
        select(ad.c.athlete_id)
        .join(Discipline, Discipline.id == ad.c.discipline_id)
        .where(ad.c.discipline_id.in_(ids), Discipline.is_active.is_(True))
    )
    return Athlete.id.in_(sub)


def has_attire(attire: str) -> ColumnElement[bool]:
    sub = (
        select(ad.c.athlete_id)
        .join(Discipline, Discipline.id == ad.c.discipline_id)
        .where(Discipline.attire == attire, Discipline.is_active.is_(True))
    )
    return Athlete.id.in_(sub)


def in_age_groups(
    keys: Sequence[str], today: date, groups: Sequence[AgeGroup] = AGE_GROUPS
) -> ColumnElement[bool]:
    conds = []
    for g in groups:
        if g.key in keys:
            earliest, latest = g.birth_range(today)
            c = Athlete.birth_date <= latest
            if earliest is not None:
                c = and_(c, Athlete.birth_date > earliest)
            conds.append(c)
    return or_(*conds) if conds else false()


def minor_cond(today: date) -> ColumnElement[bool]:
    return Athlete.birth_date > years_ago(today, ADULT_AGE)


def live_clubs() -> Select[tuple[str]]:
    """Ids of the member clubs that are not deleted. An athlete of a deleted club counts
    as an athlete without a club until the club is restored or another one is chosen."""
    return select(MemberClub.id).where(MemberClub.deleted_at.is_(None))


def in_clubs(ids: Sequence[str]) -> ColumnElement[bool]:
    real = [i for i in ids if i != NO_CLUB]
    conds: list[ColumnElement[bool]] = []
    if real:
        conds.append(Athlete.member_club_id.in_(real))
    if NO_CLUB in ids:
        conds.append(
            or_(Athlete.member_club_id.is_(None), Athlete.member_club_id.not_in(live_clubs()))
        )
    return or_(*conds) if conds else false()


def coach_scope(ctx: ClubContext) -> ColumnElement[bool] | None:
    """Coaches see only the athletes of the member clubs they are assigned to.

    A coach without any assignment sees nobody; admins are not limited. A deleted member
    club gives its coaches nothing: its athletes are "without a club". Data shared by
    other clubs is never mixed in here: it is only reachable through the read-only share
    views (``sharing.py``), limited to the shared fields. Applied by every athlete query
    entry point (repository, reports, dashboard widgets).
    """
    if ctx.actor.is_admin:
        return None
    if not ctx.actor.user_id:
        return false()
    assigned = select(mcc.c.member_club_id).where(
        mcc.c.user_id == ctx.actor.user_id, mcc.c.member_club_id.in_(live_clubs())
    )
    return Athlete.member_club_id.in_(assigned)


def scoped(stmt: Select[Any], ctx: ClubContext) -> Select[Any]:
    cond = coach_scope(ctx)
    return stmt if cond is None else stmt.where(cond)


# For ``Select.options``: the athletes without what is read next to them (clubs,
# disciplines, parents), for a list that says nothing but their names.
NAMES_ONLY = (
    lazyload(Athlete.disciplines),
    lazyload(Athlete.member_club),
    lazyload(Athlete.parent_rows),
)


def somebody_has(session: Session, ctx: ClubContext, model: Any, *where: Any) -> bool:
    """An athlete the viewer sees has a live record of ``model`` (a certificate, a policy):
    a filter over it has something to find. Asked of the whole club, the answer would tell
    a coach about people of other member clubs."""
    stmt = (
        select(model.id)
        .join(Athlete, Athlete.id == model.athlete_id)
        .where(
            Athlete.club_id == ctx.club_id,
            Athlete.deleted_at.is_(None),
            model.deleted_at.is_(None),
            *where,
        )
        .limit(1)
    )
    return session.scalar(scoped(stmt, ctx)) is not None


def apply_filter(
    stmt: Select[Any],
    f: AthleteFilter,
    today: date,
    groups: Sequence[AgeGroup] = AGE_GROUPS,
    *,
    contacts: bool = False,
    discipline_ids: Sequence[str] | None = None,
) -> Select[Any]:
    """``contacts``: the viewer may read contacts, so ``q`` matches phones and e-mails.
    ``discipline_ids``: the chosen disciplines with their families already expanded
    (``disciplines.expand_ids``); without it the chosen ids are used as they are."""
    if f.q:
        stmt = stmt.where(search(f.q, contacts=contacts, births=True))
    if f.clubs:
        stmt = stmt.where(in_clubs(f.clubs))
    if f.disciplines:
        ids = f.disciplines if discipline_ids is None else discipline_ids
        stmt = stmt.where(has_disciplines(ids))
    if f.attire:
        stmt = stmt.where(has_attire(f.attire))
    if f.age_groups:
        stmt = stmt.where(in_age_groups(f.age_groups, today, groups))
    if f.minor == "yes":
        stmt = stmt.where(minor_cond(today))
    elif f.minor == "no":
        stmt = stmt.where(~minor_cond(today))
    if f.statuses:
        stmt = stmt.where(Athlete.status.in_(f.statuses))
    elif f.hides_left:
        stmt = stmt.where(Athlete.status != AthleteStatus.LEFT.value)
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
        "joined": (Athlete.joined_date.desc().nulls_last(),),
        "-joined": (Athlete.joined_date.nulls_first(),),
        "weight": (Athlete.current_weight_kg.is_(None), Athlete.current_weight_kg),
        "-weight": (
            Athlete.current_weight_kg.is_(None),
            Athlete.current_weight_kg.desc().nulls_last(),
        ),
    }[f.sort]
    return stmt.order_by(*order, Athlete.id)
