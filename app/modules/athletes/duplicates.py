"""Possible duplicates of an athlete: the one rule for the form, the API, the imports,
the requests on approval and the trials.

Two records may be the same person when they share the phone (E.164), the e-mail, or the
last name + first name + birth date (letter case, apostrophes, spaces and hyphens do not
count). The whole club is searched, deleted athletes too. It is a warning, never a ban:
children of one family share a parent's phone, so a person may confirm "somebody else"
and the save goes on (``AthleteService.save(confirm_duplicate=...)``).

What the viewer may learn: an athlete they can open is named; a deleted one is named to
an administrator only (who may restore it). Any other match is reported as "there is a
match, ask the administrator", without a name, a number of matches or what matched.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import NeedsConfirmation
from app.core.rbac.service import PermissionService
from app.modules.athletes.domain import normalize_email, normalize_phone
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped

NAME, PHONE, EMAIL = "name", "phone", "email"
CODE = "possible_duplicate"
TEMPLATE = "athletes/_duplicates.html"
_CORE, _CONTACTS = "athlete.core", "athlete.contacts"
# Spaces, hyphens and dashes, dots, brackets and everything typed as an apostrophe.
_IGNORED = re.compile(
    "[\\s_\\-.()'\"`\u2010-\u2015\u2018\u2019\u201b-\u201f\u2032\u2033\u00b4\u02b9\u02bb\u02bc\u02bd\uff07]+"
)


def norm(text: str) -> str:
    """Comparison key of a name: case-, space- and punctuation-insensitive."""
    return _IGNORED.sub("", unicodedata.normalize("NFC", text).casefold())


def _phone(raw: Any) -> str | None:
    try:
        return normalize_phone(None if raw is None else str(raw))
    except ValueError:
        return None


def _email(raw: Any) -> str | None:
    try:
        return normalize_email(None if raw is None else str(raw))
    except ValueError:
        return None


@dataclass(frozen=True)
class MatchKeys:
    """What a record is compared by; None: nothing to compare."""

    phone: str | None = None
    email: str | None = None
    name: tuple[str, str, str] | None = None  # last, first, birth date (ISO)

    @classmethod
    def of(cls, values: Mapping[str, Any]) -> MatchKeys:
        """Keys of field values, canonical or as typed (what cannot be read is skipped:
        saying so is the validation's job)."""
        last, first = (norm(str(values.get(f) or "")) for f in ("last_name", "first_name"))
        birth = values.get("birth_date")
        born = birth.isoformat() if isinstance(birth, date) else str(birth or "").strip()
        try:
            date.fromisoformat(born)
        except ValueError:
            born = ""
        return cls(
            phone=_phone(values.get("phone")),
            email=_email(values.get("email")),
            name=(last, first, born) if last and first and born else None,
        )

    def changed_from(self, old: MatchKeys) -> MatchKeys:
        """Only the keys that differ: an edit elsewhere in the record warns nobody."""
        return MatchKeys(
            phone=self.phone if self.phone != old.phone else None,
            email=self.email if self.email != old.email else None,
            name=self.name if self.name != old.name else None,
        )

    def items(self) -> list[tuple[str, Any]]:
        found = ((NAME, self.name), (PHONE, self.phone), (EMAIL, self.email))
        return [(k, v) for k, v in found if v is not None]


def digest(value: Any) -> str:
    """A short stand-in for what a warning was about, for a form to send back."""
    return hashlib.sha256(json.dumps(value).encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class Hit:
    """A match as the database knows it, before anybody's rights are looked at."""

    athlete_id: str
    birth_date: date
    deleted: bool
    reasons: tuple[str, ...]


def hits(
    session: Session,
    club_id: str,
    keys: MatchKeys,
    *,
    exclude: str | None = None,
    include_deleted: bool = True,
) -> list[Hit]:
    """Every athlete of the club that shares a key, whoever asks: not for display. The
    ones that share the most come first, deleted ones last."""
    conds: list[ColumnElement[bool]] = []
    if keys.phone:
        conds.append(Athlete.phone == keys.phone)
    if keys.email:
        conds.append(func.lower(Athlete.email) == keys.email)
    if keys.name:
        # The names are compared here: SQLite does not fold the case of Cyrillic.
        conds.append(Athlete.birth_date == date.fromisoformat(keys.name[2]))
    if not conds:
        return []
    stmt = (
        select(
            Athlete.id,
            Athlete.last_name,
            Athlete.first_name,
            Athlete.birth_date,
            Athlete.phone,
            Athlete.email,
            Athlete.deleted_at,
        )
        .where(Athlete.club_id == club_id, or_(*conds))
        .order_by(Athlete.created_at, Athlete.id)
    )
    if exclude:
        stmt = stmt.where(Athlete.id != exclude)
    if not include_deleted:
        stmt = stmt.where(Athlete.deleted_at.is_(None))
    found: list[Hit] = []
    for row in session.execute(stmt):
        own = MatchKeys(
            row.phone,
            row.email.lower() if row.email else None,
            (norm(row.last_name), norm(row.first_name), row.birth_date.isoformat()),
        )
        reasons = tuple(k for k, v in keys.items() if getattr(own, k) == v)
        if reasons:
            found.append(Hit(row.id, row.birth_date, row.deleted_at is not None, reasons))
    return sorted(found, key=lambda h: (h.deleted, -len(h.reasons)))


@dataclass(frozen=True)
class Match:
    """A match the viewer may see."""

    id: str
    name: str
    birth_date: date
    member_club: str | None
    matched_by: tuple[str, ...]
    deleted: bool  # shown to administrators only

    @property
    def url(self) -> str:
        return f"/athletes/{self.id}"

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "birth_date": self.birth_date.isoformat(),
            "member_club": self.member_club,
            "matched_by": list(self.matched_by),
            "deleted": self.deleted,
            "url": self.url,
        }


@dataclass(frozen=True)
class Duplicates:
    matches: tuple[Match, ...]
    hidden: bool  # there is a match the viewer may not see
    # Stands for the values and their matches: a confirmation does not cover another phone
    # typed after the warning, or another athlete added since.
    token: str
    # Every match with what it shares, for the change log only: never shown to the viewer.
    hits: tuple[Hit, ...]

    def payload(self) -> dict[str, Any]:
        return {
            "duplicates": [m.payload() for m in self.matches],
            "hidden_match": self.hidden,
        }

    def without(self, ids: Iterable[str]) -> Duplicates | None:
        gone = set(ids)
        left = tuple(h for h in self.hits if h.athlete_id not in gone)
        matches = tuple(m for m in self.matches if m.id not in gone)
        if not left:
            return None
        return replace(self, matches=matches, hidden=len(left) > len(matches), hits=left)


def find(
    session: Session,
    ctx: ClubContext,
    perms: PermissionService,
    keys: MatchKeys,
    *,
    exclude: str | None = None,
) -> Duplicates | None:
    """The possible duplicates as the actor may see them; None when there are none."""
    found = hits(session, ctx.club_id, keys, exclude=exclude)
    if not found:
        return None
    seen: dict[str, Athlete] = {}
    if perms.can_read(_CORE):
        stmt = select(Athlete).where(
            Athlete.club_id == ctx.club_id, Athlete.id.in_([h.athlete_id for h in found])
        )
        if not ctx.actor.is_admin:
            stmt = stmt.where(Athlete.deleted_at.is_(None))
        seen = {a.id: a for a in session.scalars(scoped(stmt, ctx))}
    contacts = perms.can_read(_CONTACTS)
    matches = []
    for hit in found:
        a = seen.get(hit.athlete_id)
        reasons = tuple(r for r in hit.reasons if r == NAME or contacts)
        if a is None or not reasons:
            continue
        club = a.live_club
        matches.append(
            Match(
                id=a.id,
                name=a.full_name,
                birth_date=a.birth_date,
                member_club=club.label if club is not None else None,
                matched_by=reasons,
                deleted=hit.deleted,
            )
        )
    return Duplicates(
        matches=tuple(matches),
        hidden=len(matches) < len(found),
        token=digest([keys.items(), sorted(h.athlete_id for h in found)]),
        hits=tuple(found),
    )


class PossibleDuplicates(NeedsConfirmation):
    """The record looks like one the club has: a person must say it is somebody else."""

    def __init__(self, found: Duplicates) -> None:
        super().__init__(
            CODE,
            found.payload(),
            token=found.token,
            template=TEMPLATE,
            errors={"_": "athletes.duplicate.title"},
        )
        self.found = found
