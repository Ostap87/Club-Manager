"""Which athletes belong to one family, by the links to parents the club keeps already:
the same phone, e-mail or Telegram in the parents' block of two athletes, and what other
modules add through ``athlete.family_links`` (one cabinet account linked to both).

A name alone is no link: namesakes are not relatives."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.extensions import FAMILY_LINKS, FamilyLinkSource
from app.modules.athletes.models import Athlete, AthleteParent, AthleteStatus


def family_links(session: Session, club_id: str) -> list[tuple[str, str]]:
    """``(athlete id, key)`` of the club. There is no viewer and no permission here:
    the caller shows names only to those who may see these athletes and contacts."""
    out: list[tuple[str, str]] = []
    rows = session.execute(
        select(
            AthleteParent.athlete_id,
            AthleteParent.phone,
            AthleteParent.email,
            AthleteParent.telegram,
        ).where(AthleteParent.club_id == club_id, AthleteParent.deleted_at.is_(None))
    )
    for athlete_id, *contacts in rows:
        for kind, value in zip(("phone", "email", "telegram"), contacts, strict=True):
            text = (value or "").strip().casefold()
            if text:
                out.append((athlete_id, f"{kind}:{text}"))
    access = ModuleAccess(session, club_id)
    for module, item in registry.extensions(FAMILY_LINKS):
        if isinstance(item, FamilyLinkSource) and access.is_enabled(module):
            out += [
                (athlete_id, f"{module}:{key}") for athlete_id, key in item.links(session, club_id)
            ]
    return out


def present_athletes(session: Session, club_id: str) -> set[str]:
    """The athletes who are in the club: not deleted and not gone."""
    return set(
        session.scalars(
            select(Athlete.id).where(
                Athlete.club_id == club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status != AthleteStatus.LEFT.value,
            )
        )
    )


def families(links: Iterable[tuple[str, str]], people: set[str]) -> list[frozenset[str]]:
    """The people joined by common keys, two or more together. A chain joins too: a
    child who shares the mother with one and the father with another is in one family
    with both. Links of anybody outside ``people`` join nobody."""
    by_key: dict[str, list[str]] = {}
    for person, key in links:
        if person in people:
            by_key.setdefault(key, []).append(person)
    root: dict[str, str] = {}

    def find(x: str) -> str:
        root.setdefault(x, x)
        while root[x] != x:
            root[x] = root[root[x]]
            x = root[x]
        return x

    for persons in by_key.values():
        for other in persons[1:]:
            root[find(other)] = find(persons[0])
    found: dict[str, set[str]] = {}
    for person in list(root):
        found.setdefault(find(person), set()).add(person)
    return [frozenset(f) for f in found.values() if len(f) > 1]


__all__: Sequence[str] = ("families", "family_links", "present_athletes")
