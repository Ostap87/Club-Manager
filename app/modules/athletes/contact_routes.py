""" "Save to the phone": an athlete's and a parent's contact as a QR code and a .vcf file.

Only for those who may read the contacts (``athlete.contacts``) of an athlete they see.
The contact holds the name, the phone and the e-mail and nothing else of the record."""

from __future__ import annotations

from typing import Any

from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.vcard import Contact
from app.core.watch import count_export
from app.core.web.contacts import (
    CONTACT_RESPONSES,
    ContactFormat,
    contact_page,
    contact_response,
)
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep
from app.modules.athletes.domain import format_phone
from app.modules.athletes.models import Athlete, AthleteParent
from app.modules.athletes.service import CONTACTS, CORE, AthleteService

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/athletes", tags=["athletes"])


def _athlete(db: Session, ctx: ClubContext, perms: PermissionService, athlete_id: str) -> Athlete:
    """The live athlete whose contacts the viewer may read."""
    perms.require(f"{CORE}.read")
    perms.require(f"{CONTACTS}.read")
    a: Athlete = AthleteService(db, ctx, perms, None).repo.get(athlete_id)  # type: ignore[arg-type]
    return a


def _athlete_contact(db: Any, ctx: ClubContext, perms: PermissionService, aid: str) -> Contact:
    a = _athlete(db, ctx, perms, aid)
    if not a.phone:
        raise NotFound(f"phone of athlete {aid}")
    return Contact(
        name=a.full_name,
        family=a.last_name,
        given=a.first_name,
        middle=a.patronymic or "",
        phone=a.phone,
        email=a.email or "",
    )


def _parent_contact(
    db: Any, ctx: ClubContext, perms: PermissionService, aid: str, parent_id: str
) -> Contact:
    a = _athlete(db, ctx, perms, aid)
    p: AthleteParent | None = next((p for p in a.parents if p.id == parent_id), None)
    if p is None or not p.phone:
        raise NotFound(f"phone of parent {parent_id}")
    return Contact(name=p.name or "", phone=p.phone, email=p.email or "")


def _log(db: Session, entity: str, entity_id: str, what: str) -> None:
    """The contact leaves the program: logged like any other export, without the data.

    Two calls with literal names: tests/unit/test_audit_labels.py reads the source to check
    that every recorded table has its words in the change log."""
    if entity == "athlete":
        record(db, "export", "athlete", entity_id, summary=f"contact {what}")
    else:
        record(db, "export", "athlete_parent", entity_id, summary=f"contact {what}")
    count_export(db, 1)
    db.commit()


# ---- web --------------------------------------------------------------------------------


@web.get("/athletes/{athlete_id}/contact")
def athlete_contact(
    athlete_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    contact = _athlete_contact(db, ctx, perms, athlete_id)
    _log(db, "athlete", athlete_id, "qr")
    return contact_page(
        page,
        contact,
        vcf=f"/athletes/{athlete_id}/contact.vcf",
        back=f"/athletes/{athlete_id}",
        shown_phone=format_phone(contact.phone),
    )


@web.get("/athletes/{athlete_id}/contact.vcf")
def athlete_contact_file(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    contact = _athlete_contact(db, ctx, perms, athlete_id)
    _log(db, "athlete", athlete_id, "vcf")
    return contact_response(contact, "vcf")


@web.get("/athletes/{athlete_id}/parents/{parent_id}/contact")
def parent_contact(
    athlete_id: str, parent_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    contact = _parent_contact(db, ctx, perms, athlete_id, parent_id)
    _log(db, "athlete_parent", parent_id, "qr")
    return contact_page(
        page,
        contact,
        vcf=f"/athletes/{athlete_id}/parents/{parent_id}/contact.vcf",
        back=f"/athletes/{athlete_id}",
        shown_phone=format_phone(contact.phone),
    )


@web.get("/athletes/{athlete_id}/parents/{parent_id}/contact.vcf")
def parent_contact_file(
    athlete_id: str, parent_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    contact = _parent_contact(db, ctx, perms, athlete_id, parent_id)
    _log(db, "athlete_parent", parent_id, "vcf")
    return contact_response(contact, "vcf")


# ---- API --------------------------------------------------------------------------------


@api.get("/{athlete_id}/contact.{fmt}", response_class=Response, responses=CONTACT_RESPONSES)
def api_athlete_contact(
    athlete_id: str, fmt: ContactFormat, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The athlete's contact for a phone: ``vcf`` (vCard 3.0) or ``svg`` (its QR code)."""
    contact = _athlete_contact(db, ctx, perms, athlete_id)
    _log(db, "athlete", athlete_id, "vcf" if fmt == "vcf" else "qr")
    return contact_response(contact, fmt)


@api.get(
    "/{athlete_id}/parents/{parent_id}/contact.{fmt}",
    response_class=Response,
    responses=CONTACT_RESPONSES,
)
def api_parent_contact(
    athlete_id: str,
    parent_id: str,
    fmt: ContactFormat,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    """A parent's or guardian's contact for a phone: ``vcf`` or ``svg``."""
    contact = _parent_contact(db, ctx, perms, athlete_id, parent_id)
    _log(db, "athlete_parent", parent_id, "vcf" if fmt == "vcf" else "qr")
    return contact_response(contact, fmt)
