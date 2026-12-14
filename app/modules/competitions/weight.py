"""Weight control before a tournament: the latest weigh-in of each entered athlete
against the limit of the weight class they are entered in.

The weight class of a registration is free text ("-77", "до 77 кг", "+94", "Light").
Its limit comes from the club's weight category table when exactly one category fits
that name, otherwise from the number in the text.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete, WeightEntry
from app.modules.competitions.models import Registration
from app.modules.sport.models import WeightCategory
from app.modules.sport.service import WeightCategoryService

STALE_DAYS = 14  # an older weigh-in says little about the weight today
FAR_SHARE = Decimal("0.05")  # over the limit by more than 5% of the body weight
MIN_KG, MAX_KG = Decimal("15"), Decimal("200")

# States, the most urgent first (the order of the table).
STATES = ("far", "over", "no_weight", "no_limit", "no_class", "under", "ok")

_NUM = r"(?<![\d.,])(\d{2,3}(?:[.,]\d{1,3})?)(?![\d.,]*\d)"
_NUMBER = re.compile(_NUM)
_UNIT = re.compile(r"(?<=\d)\s*(?:кг|kg)\b\.?")
_BRACKETS = re.compile(r"\([^)]*\)")
_RANGE = re.compile(rf"{_NUM}(\s*)[-\u2013\u2014](\s*){_NUM}")
_FROM_TO = re.compile(rf"(?:від|from)\s*{_NUM}\s*(?:до|to)\s*{_NUM}")
# What may stand around a single number. Anything else ("155 lbs", "U18", "Masters 36")
# is not a limit this code may guess: a wrong limit is worse than an unknown one.
_UPPER = frozenset(
    {"", "-", "\u2013", "\u2014", "<", "<=", "\u2264", "до", "не більше", "under", "below"}
    | {"up to", "max", "макс"}
)
_LOWER = frozenset(
    {"+", ">", ">=", "\u2265", "понад", "більше", "над", "від", "вище", "важче", "свыше"}
    | {"і більше", "та більше", "over", "above", "more than", "plus", "and over", "and above"}
)
# "absolute" / "open" classes have no limit at all.
_NO_LIMIT = ("абсолют", "absolute", "open")


@dataclass(frozen=True)
class Limit:
    min_kg: Decimal | None  # the class starts above this weight
    max_kg: Decimal | None  # None: no upper limit ("+94", absolute)


@dataclass(frozen=True)
class WeightCheck:
    registration: Registration
    athlete: Athlete
    limit: Limit | None
    weight_kg: Decimal | None
    measured_on: date | None
    state: str  # one of STATES
    # over / far / ok: kg above the upper limit (negative: room left);
    # under: kg below the lower limit (negative or zero).
    diff: Decimal | None
    stale: bool  # the weigh-in is older than STALE_DAYS

    @property
    def over(self) -> bool:
        return self.state in ("over", "far")

    @property
    def needs_weighing(self) -> bool:
        return self.state == "no_weight" or (self.stale and not self.over)


def _kg(raw: str) -> Decimal | None:
    value = Decimal(raw.replace(",", "."))
    return value if MIN_KG <= value <= MAX_KG else None


def parse_limit(text: str | None) -> Limit | None:
    """The limit written in a weight class, or None when the text does not say."""
    s = _BRACKETS.sub(" ", (text or "").casefold()).replace("\u2212", "-")  # "-76 (gi)"
    s = " ".join(_UNIT.sub("", s).split())
    numbers = _NUMBER.findall(s)
    if not numbers:
        return Limit(None, None) if any(word in s for word in _NO_LIMIT) else None
    if len(numbers) == 1:
        value = _kg(numbers[0])
        around = " ".join(_NUMBER.sub(" ", s).split())
        if value is None:
            return None
        if around in _UPPER:
            return Limit(None, value)
        return Limit(value, None) if around in _LOWER else None
    if len(numbers) == 2:
        found = _RANGE.fullmatch(s)
        # "70-77" and "70 - 77" are ranges; "U18 -66" is an age and a limit.
        if found and bool(found.group(2)) == bool(found.group(3)):
            return _range(found.group(1), found.group(4))
        found = _FROM_TO.fullmatch(s)
        if found:
            return _range(found.group(1), found.group(2))
    return None


def _range(low_text: str, high_text: str) -> Limit | None:
    low, high = _kg(low_text), _kg(high_text)
    if low is not None and high is not None and low < high:
        return Limit(low, high)
    return None


def _norm(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def table_limit(
    categories: Iterable[WeightCategory], reg: Registration, athlete: Athlete
) -> Limit | None:
    """The limit of the weight category named like the registration's class. The
    category must not contradict the discipline or the athlete's sex; the closest fit
    wins, and two equally good categories with different limits give no answer."""
    name = _norm(reg.weight_class)
    best: Limit | None = None
    best_score, clash = -1, False
    for c in categories:
        if _norm(c.name) != name or (c.min_kg is None and c.max_kg is None):
            continue
        if c.discipline_id and reg.discipline_id and c.discipline_id != reg.discipline_id:
            continue
        if c.sex and athlete.sex and c.sex != athlete.sex:
            continue
        score = (
            4 * bool(c.discipline_id and c.discipline_id == reg.discipline_id)
            + 2 * bool(c.sex and c.sex == athlete.sex)
            + bool(c.age_group and _norm(c.age_group) == _norm(reg.age_category))
        )
        limit = Limit(c.min_kg, c.max_kg)
        if score > best_score:
            best, best_score, clash = limit, score, False
        elif score == best_score and limit != best:
            clash = True
    return None if clash else best


def evaluate(
    weight_class: str | None, limit: Limit | None, weight: Decimal | None
) -> tuple[str, Decimal | None]:
    if not (weight_class or "").strip():
        return "no_class", None
    if limit is None:
        return "no_limit", None
    if weight is None:
        return "no_weight", None
    if limit.max_kg is not None and weight > limit.max_kg:
        diff = weight - limit.max_kg
        return ("far" if diff > weight * FAR_SHARE else "over"), diff
    if limit.min_kg is not None and weight <= limit.min_kg:
        return "under", weight - limit.min_kg
    return "ok", (weight - limit.max_kg if limit.max_kg is not None else None)


def _last_weighed(
    session: Session, ctx: ClubContext, athlete_ids: Sequence[str]
) -> dict[str, date]:
    out: dict[str, date] = {}
    for i in range(0, len(athlete_ids), 500):
        rows = session.execute(
            select(WeightEntry.athlete_id, func.max(WeightEntry.measured_on))
            .where(
                WeightEntry.club_id == ctx.club_id,
                WeightEntry.deleted_at.is_(None),
                WeightEntry.athlete_id.in_(athlete_ids[i : i + 500]),
            )
            .group_by(WeightEntry.athlete_id)
        ).all()
        out.update({athlete_id: day for athlete_id, day in rows})
    return out


def checks(
    session: Session, ctx: ClubContext, regs: Sequence[Registration], today: date
) -> list[WeightCheck]:
    """One check per registration, in the given order. The caller passes registrations
    of athletes the actor may see and checks the permission to read weights."""
    if not regs:
        return []
    categories = WeightCategoryService(session, ctx).list(active_only=True)
    weighed = _last_weighed(session, ctx, list({r.athlete_id for r in regs}))
    old = today - timedelta(days=STALE_DAYS)
    out = []
    for r in regs:
        a = r.athlete
        limit = None
        if (r.weight_class or "").strip():
            limit = table_limit(categories, r, a) or parse_limit(r.weight_class)
        weight = Decimal(a.current_weight_kg) if a.current_weight_kg is not None else None
        state, diff = evaluate(r.weight_class, limit, weight)
        measured = weighed.get(a.id) if weight is not None else None
        stale = weight is not None and (measured is None or measured < old)
        out.append(WeightCheck(r, a, limit, weight, measured, state, diff, stale))
    return out


def by_urgency(rows: Iterable[WeightCheck]) -> list[WeightCheck]:
    return sorted(rows, key=lambda c: (STATES.index(c.state), -(c.diff or 0), c.athlete.sort_name))


def fmt_kg(value: Decimal | None) -> str:
    """``76,5`` / ``77``: one decimal with a comma, whole numbers without it."""
    if value is None:
        return ""
    text = f"{abs(Decimal(value)):.1f}"
    return (text[:-2] if text.endswith(".0") else text).replace(".", ",")
