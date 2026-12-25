"""Whom a family may call: the contacts of the coaches of an athlete's groups and private
trainings, and the chat of the program. The cabinet and the modules that teach meet here
without knowing each other (extension points in ``extensions.py``).

A family is shown a coach's number only when the coach has read what families will see and
agreed (``athlete.coach_contacts`` answers for those alone), and only the coaches a source
names for this athlete now: the caller passes the ids from the athlete's own rows.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date

from sqlalchemy.orm import Session

from app.core.contact_ways import WayLink, way_links
from app.core.context import ClubContext
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden
from app.modules.athletes.domain import format_phone
from app.modules.athletes.extensions import (
    COACH_CONTACTS,
    FAMILY_COACHES,
    PROGRAM_CHAT,
    CoachContact,
    FamilyContact,
)
from app.modules.athletes.models import Athlete, AthleteStatus


def family_contacts(
    session: Session, club_id: str, athlete: Athlete, coach_ids: Iterable[str | None]
) -> dict[str, FamilyContact]:
    """What the family of ``athlete`` sees of these coaches, by user id; coaches without an
    entry have not agreed (or have no number). ``coach_ids`` come from the athlete's own
    groups and trainings of today. Nobody for an athlete who left or was removed."""
    ids = {i for i in coach_ids if i}
    if not ids or athlete.deleted_at is not None or athlete.status == AthleteStatus.LEFT.value:
        return {}
    found: dict[str, CoachContact] = {}
    access = ModuleAccess(session, club_id)
    for module, source in registry.extensions(COACH_CONTACTS):
        if access.is_enabled(module, Role.COACH):
            found.update(source(session, club_id, ids))
    chat = cabinet_chat(session, club_id, athlete)
    return {
        uid: FamilyContact(
            name=c.name,
            phone=c.phone,
            shown=format_phone(c.phone),
            ways=way_links(c.ways, phone=c.phone, email=c.email, telegram=c.telegram, in_app=chat),
        )
        for uid, c in found.items()
        if uid in ids
    }


def teaching(session: Session, club_id: str, today: date) -> set[str]:
    """The coaches whose contacts families would see today: of every group with a coach and
    of the private trainings ahead."""
    access = ModuleAccess(session, club_id)
    return {
        uid
        for module, source in registry.extensions(FAMILY_COACHES)
        if access.is_enabled(module)
        for uid in source(session, club_id, today)
    }


def cabinet_chat(session: Session, club_id: str, athlete: Athlete) -> str | None:
    """The address of the chat with the club in the athlete's cabinet; None: there is none."""
    access = ModuleAccess(session, club_id)
    for module, chat in registry.extensions(PROGRAM_CHAT):
        if access.is_enabled(module, Role.ATHLETE):
            return str(chat.cabinet(athlete))
    return None


def staff_chat(
    session: Session, ctx: ClubContext, perms: PermissionService, athlete: Athlete
) -> str | None:
    """The address where the staff member writes to the athlete's cabinet. "": there is a
    chat, but not for this person or not with this athlete yet; None: the club has none."""
    access = ModuleAccess(session, ctx.club_id)
    for module, chat in registry.extensions(PROGRAM_CHAT):
        if not access.is_enabled(module):
            continue
        if not access.is_enabled(module, ctx.actor.role) or module_hidden(
            session, ctx.actor, module
        ):
            return ""
        return str(chat.staff(session, ctx, perms, athlete))
    return None


def staff_threads(
    session: Session, ctx: ClubContext, perms: PermissionService, athlete_ids: Sequence[str]
) -> dict[str, tuple[str, frozenset[str]]]:
    """``staff_chat`` for many athletes at once: athlete id -> the address and who reads
    there ("parent", "self"). Only the athletes this person can write to now."""
    access = ModuleAccess(session, ctx.club_id)
    for module, chat in registry.extensions(PROGRAM_CHAT):
        if (
            chat.threads is not None
            and access.is_enabled(module, ctx.actor.role)
            and not module_hidden(session, ctx.actor, module)
        ):
            return dict(chat.threads(session, ctx, perms, athlete_ids))
    return {}


def out(contact: FamilyContact | None) -> dict[str, object] | None:
    """The same for the API, JSON-safe."""
    if contact is None:
        return None
    ways: list[WayLink] = contact.ways
    return {
        "name": contact.name,
        "phone": contact.phone,
        "ways": [{"way": w.key, "href": w.href} for w in ways],
    }
