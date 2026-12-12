"""Pure domain rules (no I/O): ages, age groups, contact normalisation."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import phonenumbers

ADULT_AGE = 18
DEFAULT_REGION = "UA"


def age_on(birth: date, on: date) -> int:
    return on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))


def is_minor(birth: date | None, today: date) -> bool:
    return birth is not None and age_on(birth, today) < ADULT_AGE


def years_ago(today: date, years: int) -> date:
    """The date ``years`` before ``today`` (29 Feb maps to 28 Feb)."""
    try:
        return today.replace(year=today.year - years)
    except ValueError:
        return today.replace(year=today.year - years, day=28)


@dataclass(frozen=True)
class AgeGroup:
    """An age group. Built-in groups (``AGE_GROUPS``) are the defaults of every club; the
    administrator edits them in Administration -> Age groups (``AgeGroupService``)."""

    key: str  # built-in code (kids, juniors...) or the id of a group the admin added
    min_age: int
    max_age: int | None  # inclusive
    name: str | None = None  # admin-chosen name; None: the translated built-in name

    @property
    def label_key(self) -> str:
        return f"athletes.age_group.{self.key}"

    def birth_range(self, today: date) -> tuple[date | None, date]:
        """(born after, born on or before) bounds for SQL filtering."""
        latest = years_ago(today, self.min_age)
        earliest = None if self.max_age is None else years_ago(today, self.max_age + 1)
        return earliest, latest


AGE_GROUPS = (
    AgeGroup("kids", 0, 11),
    AgeGroup("juniors", 12, 17),
    AgeGroup("adults", 18, 29),
    AgeGroup("masters", 30, None),
)


def age_group(birth: date, today: date, groups: Sequence[AgeGroup] = AGE_GROUPS) -> AgeGroup | None:
    """The first group the age falls into; None when the club's groups do not cover it."""
    age = age_on(birth, today)
    for g in groups:
        if age >= g.min_age and (g.max_age is None or age <= g.max_age):
            return g
    return None


def normalize_phone(raw: str | None, region: str = DEFAULT_REGION) -> str | None:
    """Return E.164 or None for empty input. Raises ValueError when invalid."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        num = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException as exc:
        raise ValueError(raw) from exc
    if not phonenumbers.is_valid_number(num):
        raise ValueError(raw)
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)


def format_phone(e164: str | None) -> str:
    if not e164:
        return ""
    try:
        num = phonenumbers.parse(e164, None)
    except phonenumbers.NumberParseException:
        return e164
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.INTERNATIONAL)


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(raw: str | None) -> str | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    if len(raw) > 254 or not _EMAIL.match(raw):
        raise ValueError(raw)
    return raw.lower()


def fold(text: str) -> str:
    return " ".join(text.casefold().split())
