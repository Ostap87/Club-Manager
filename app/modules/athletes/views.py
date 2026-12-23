"""Shared view helpers of the athlete pages: the template wrapper and small helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from fastapi import Request

from app.core.contact_ways import way_links
from app.core.context import ClubContext
from app.core.models import User
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.reports import Chip
from app.core.storage import Storage
from app.core.ui import module_hidden
from app.modules.athletes.domain import (
    AGE_GROUPS,
    AgeGroup,
    age_group,
    age_on,
    format_phone,
    is_minor,
)
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import (
    CONTACTS,
    DOCUMENTS,
    IDENTITY,
    NOTES,
    WEIGHT,
    AthleteService,
    DisciplineService,
)

STATUS_COLORS = {"active": "emerald", "paused": "amber", "left": "slate"}


def _service(
    db: Any, ctx: ClubContext, perms: PermissionService, storage: Storage, max_mb: int
) -> AthleteService:
    return AthleteService(db, ctx, perms, storage, max_upload_mb=max_mb)


def _params(request: Request) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in request.query_params.multi_items():
        out.setdefault(k, []).append(v)
    return out


# ---- view helpers ---------------------------------------------------------------------


class AthleteView:
    """Template-friendly wrapper: derived values and permission-aware accessors."""

    def __init__(
        self,
        a: Athlete,
        today: date,
        perms: PermissionService,
        groups: Sequence[AgeGroup] = AGE_GROUPS,
        chat: str | None = "",
    ) -> None:
        """``chat``: where the viewer writes to the athlete's cabinet (``staff_chat``); a list
        does not ask and only names that way."""
        self.a = a
        self.id = a.id
        self.today = today
        self.age = age_on(a.birth_date, today)
        self.minor = is_minor(a.birth_date, today)
        self.age_group = age_group(a.birth_date, today, groups)
        self.can_contacts = perms.can_read(CONTACTS)
        self.can_weight = perms.can_read(WEIGHT)
        self.can_notes = perms.can_read(NOTES)
        self.can_documents = perms.can_read(DOCUMENTS)
        self.can_identity = perms.can_read(IDENTITY)
        self.club = a.live_club
        self.status_color = STATUS_COLORS.get(a.status, "muted")
        self.phone = format_phone(a.phone) if self.can_contacts else ""
        self.emergency_phone = format_phone(a.emergency_phone) if self.can_contacts else ""
        self.consent_missing = self.minor and self.can_documents and not a.consent_given
        self.emergency_missing = (
            self.minor and self.can_contacts and not (a.emergency_name and a.emergency_phone)
        )
        self.parents = list(a.parents) if self.can_contacts else []
        self.parent_phones = {p.id: format_phone(p.phone) for p in self.parents if p.phone}
        # The ways to reach them in their own order; empty without the right to see contacts.
        self.ways = (
            way_links(a.contact_ways, phone=a.phone, email=a.email, in_app=chat)
            if self.can_contacts
            else []
        )
        self.parent_ways = {
            p.id: way_links(
                p.contact_ways, phone=p.phone, email=p.email, telegram=p.telegram, in_app=chat
            )
            for p in self.parents
        }
        self.parents_verified = any(p.verified_at for p in self.parents)
        # A minor without a parent's phone (the emergency contact is not one of them yet).
        self.parents_missing = (
            self.minor and self.can_contacts and not any(p.phone for p in self.parents)
        )
        # Confirming a parent's contact is a direct edit of contact data: "propose" is not
        # enough.
        self.can_verify = self.can_contacts and perms.can(f"{CONTACTS}.update")
        version = a.updated_at.strftime("%Y%m%d%H%M%S") if a.updated_at else ""
        self.photo_url = f"/athletes/{a.id}/photo?v={version}" if a.photo_key else None
        self.thumb_url = f"/athletes/{a.id}/photo?size=thumb&v={version}" if a.photo_key else None
        # A discipline the administrator switched off disappears everywhere.
        self.chips = [Chip(d.name, d.color) for d in a.disciplines if d.is_active]


def verifier_names(db: Any, v: AthleteView) -> dict[str, str]:
    """Who confirmed each parent's contact, by user id (only for viewers who see contacts)."""
    ids = {p.verified_by for p in v.parents if p.verified_at and p.verified_by}
    names: dict[str, str] = {}
    for user_id in ids:
        user = db.get(User, user_id)
        if user is not None:
            names[user_id] = user.display_name
    return names


def _discipline_choices(db: Any, ctx: ClubContext) -> list[Any]:
    return list(DisciplineService(db, ctx).list(active_only=True))


def _visible(db: Any, ctx: ClubContext, perms: PermissionService, point: str) -> list[Any]:
    access = ModuleAccess(db, ctx.club_id)
    return [
        item
        for module, item in registry.extensions(point)
        if access.is_enabled(module, ctx.actor.role)
        and not module_hidden(db, ctx.actor, module)  # hidden by the administrator
        and perms.can_read(item.resource)
    ]
