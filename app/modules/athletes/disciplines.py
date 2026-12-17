"""Disciplines and their variants (e.g. «Grappling Gi» is a variant of «Grappling»).

A variant points to its general discipline through ``Discipline.parent_id`` (one level).
The family rule: choosing the general discipline finds the athletes of its variants too,
and what is listed for the general discipline (e.g. a federation) is offered to them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Discipline

# Built-in variants and the code of their general discipline. The relation is set for
# these only and is read-only on the reference page.
VARIANT_PARENTS: dict[str, str] = {"grappling_gi": "grappling", "grappling_nogi": "grappling"}

# Names of built-in disciplines before the variants came (athletes_0007), mapped to the
# code that now carries them, so an older exchange package or CSV still finds its discipline.
LEGACY_NAMES: dict[str, str] = {"Grappling (No-Gi)": "grappling_nogi", "Pankration": "pankration"}


def expand_ids(session: Session, ctx: ClubContext, ids: Sequence[str]) -> list[str]:
    """The chosen discipline ids together with the ids of their variants (list filter)."""
    out = list(dict.fromkeys(ids))
    if not out:
        return out
    variants = session.scalars(
        select(Discipline.id)
        .where(
            Discipline.club_id == ctx.club_id,
            Discipline.deleted_at.is_(None),
            Discipline.parent_id.in_(out),
        )
        .order_by(Discipline.sort_order, Discipline.id)
    )
    seen = set(out)
    for v in variants:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def codes_with_parents(disciplines: Iterable[Discipline]) -> set[str]:
    """The codes of the disciplines together with the codes of their parents (federations)."""
    codes: set[str] = set()
    for d in disciplines:
        for code in (d.code, d.parent.code if d.parent is not None else None):
            if code:
                codes.add(code)
    return codes


def name_lookup(disciplines: Iterable[Discipline], norm: Callable[[str], str]) -> dict[str, str]:
    """Comparison key -> discipline id, by code and name, then by the legacy names.

    The club's own names win: a club whose row still bears a legacy name keeps it.
    """
    items = list(disciplines)
    lookup: dict[str, str] = {}
    for d in items:
        for n in (d.code, d.name):
            if n:
                lookup.setdefault(norm(n), d.id)
    by_code = {d.code: d.id for d in items if d.code}
    for legacy, code in LEGACY_NAMES.items():
        if code in by_code:
            lookup.setdefault(norm(legacy), by_code[code])
    return lookup
