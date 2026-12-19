"""The super-administrator's club switcher (owner's decision Q8-5, roles.md section 10.1).

A session is bound to one club (``UserSession.club_id``) and every tenant query filters by
it. The super-administrator (``User.is_superadmin``) may rebind his own session to any
club of the installation, also one where he has no ``user_club`` row: there
``AuthService.resolve`` gives him the administrator's tier by his flag, and no membership
row is ever written. Everybody else is refused (403), with or without a row in the club
asked for. Each switch is one audit entry ``club_switch`` on the entity ``club`` (the club
entered), with the club left and the club entered.

The switch answers with the home page, never a page of the club left, and drops the
cookies that carry a token of the club left over a redirect (``CLUB_SCOPED_COOKIES``).
Everything else a session remembers is either kept per club in the database (personal
preferences, tours and hints: ``user_pref`` rows keyed by user and club) or is not about a
club's data (the theme, the open menu groups, the pinned entries, which the menu filters
by what the new club offers, the view of the athletes' list).
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import branding
from app.core.audit.service import record
from app.core.auth.service import ResolvedSession
from app.core.context import Actor
from app.core.models import Club
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound

PERMISSION = "club.switch"
AUDIT_ACTION = "club_switch"

# Cookies that hand a token of the club over a redirect, by name and path. Each is also
# checked against the club where it is read, so dropping them is belt and braces. The
# names belong to the core (invitations) and to modules (exchange, attendance), which the
# core does not import; tests/api/test_club_switch.py checks that they still match.
CLUB_SCOPED_COOKIES: tuple[tuple[str, str], ...] = (
    ("scm_invite_link", "/admin/users"),
    ("scm_exchange_resume", "/exchange/import"),
    ("scm_device_link", "/admin/attendance-devices"),
)


@dataclass(frozen=True)
class ClubChoice:
    """One club of the switcher: what the menu draws and the API lists."""

    id: str
    name: str
    current: bool
    brand: branding.Brand


def all_clubs(db: Session) -> list[Club]:
    return list(db.scalars(select(Club).order_by(Club.name, Club.id)))


def choices(db: Session, actor: Actor) -> list[ClubChoice]:
    """The clubs the actor may switch to; empty for anybody but the super-administrator
    and for an installation with one club (no menu then)."""
    if not actor.is_superadmin or actor.club_id is None:
        return []
    clubs = all_clubs(db)
    if len(clubs) < 2:
        return []
    out = []
    for club in clubs:
        current = club.id == actor.club_id
        # The logo is served for the club of the session only (``/branding/logo``), so
        # another club shows its standard mark.
        brand = branding.describe(club)
        if not current and brand.logo_url:
            brand = branding.Brand(
                name=brand.name,
                letters=branding.letters(brand.name),
                color=branding.color(brand.name),
            )
        out.append(ClubChoice(club.id, club.name, current, brand))
    return out


def switch(db: Session, auth: ResolvedSession, actor: Actor, club_id: str) -> Club:
    """Rebind the session to ``club_id``. PermissionDenied for anybody but the
    super-administrator (before anything is looked up), NotFound for an unknown club.
    Switching to the club the session is in already changes and records nothing."""
    if not actor.is_superadmin:
        raise PermissionDenied(PERMISSION)
    club = db.get(Club, club_id) if club_id else None
    if club is None:
        raise NotFound(f"Club {club_id}")
    left = auth.session.club_id
    if club.id == left:
        return club
    old = db.get(Club, left)
    auth.session.club_id = club.id
    record(
        db,
        AUDIT_ACTION,
        "club",
        club.id,
        summary=f"{left} -> {club.id}",
        changes={"club": [old.name if old else left, club.name]},
        club_id=club.id,
    )
    db.commit()
    return club


def forget_club_cookies(response: Response) -> Response:
    for name, path in CLUB_SCOPED_COOKIES:
        response.delete_cookie(name, path=path)
    return response
