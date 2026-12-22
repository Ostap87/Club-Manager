"""Club page: read for every signed-in user of the club, edit for administrators.

Everything a user types is validated here. Links are stored as full ``https://`` URLs
and only ``http`` / ``https`` are accepted, so a stored value is always safe as ``href``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.auth.email import InvalidEmail, normalize_email
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import Club
from app.core.rbac.service import PermissionDenied
from app.modules.clubinfo.models import ClubInfo

MAX_CONTACTS = 8
TEXT_LIMITS = {"about": 2000, "history": 20000}
LINKS = ("website", "telegram", "instagram", "facebook", "youtube")
PHONES = ("phone", "phone2", "viber")

_PHONE = re.compile(r"^\+?[0-9()\-\s]{5,40}$")
_HANDLE = re.compile(r"^@?[A-Za-z0-9_.]{2,64}$")
# Labels of letters, digits and hyphens, then a top-level domain of letters (any script).
_HOST = re.compile(r"^(?:[\w-]+\.)+[^\W\d_]{2,}$")
# A bare handle typed into a social field becomes a profile link on that site.
_HANDLE_SITES = {"telegram": "https://t.me/", "instagram": "https://www.instagram.com/"}
# ... unless it is the site itself, which is not a profile.
_SITE_HOSTS = frozenset({"t.me", "telegram.me", "instagram.com", "www.instagram.com"})


@dataclass
class ClubPage:
    """What the page shows; every field is a plain string (empty when not filled in)."""

    name: str
    about: str = ""
    history: str = ""
    address: str = ""
    phone: str = ""
    phone2: str = ""
    email: str = ""
    website: str = ""
    telegram: str = ""
    instagram: str = ""
    facebook: str = ""
    youtube: str = ""
    viber: str = ""
    contacts: list[dict[str, str]] = field(default_factory=list)

    @property
    def has_direct(self) -> bool:
        """Address, phones, e-mail or links (the "contacts" card)."""
        return any((self.address, self.email, *(getattr(self, k) for k in LINKS + PHONES)))

    @property
    def has_contacts(self) -> bool:
        return self.has_direct or bool(self.contacts)

    @property
    def has_text(self) -> bool:
        return bool(self.about or self.history)

    @property
    def is_empty(self) -> bool:
        return not (self.about or self.history or self.has_contacts)


def dial(phone: str) -> str:
    """The number as ``tel:`` / Viber expect it: digits with an optional leading plus."""
    digits = re.sub(r"[^0-9]", "", phone)
    return ("+" if phone.strip().startswith("+") else "") + digits


def link_text(url: str) -> str:
    """A link without the scheme and the trailing slash, for display."""
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")


def _valid_phone(value: str) -> bool:
    return bool(_PHONE.match(value)) and sum(c.isdigit() for c in value) >= 5


def _link(key: str, raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    # In a social field anything that looks like a handle is one, dots included
    # ("garda.club" on Instagram is a profile, not a site).
    if key in _HANDLE_SITES and _HANDLE.match(value):
        if value.lower() in _SITE_HOSTS:
            raise ValueError(key)
        return _HANDLE_SITES[key] + value.lstrip("@")
    if "://" not in value:
        value = "https://" + value
    if any(c.isspace() for c in value):
        raise ValueError(key)
    parts = urlsplit(value)
    # ``port`` raises ValueError for "javascript:alert(1)" typed without a scheme
    # ("https://javascript:alert(1)"); a user name would hide the real host.
    _ = parts.port
    if parts.scheme not in ("http", "https") or parts.username is not None:
        raise ValueError(key)
    if not _HOST.match(parts.hostname or ""):
        raise ValueError(key)
    return value


def normalize(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the form / API payload; raises :class:`ValidationFailed`."""
    errors: dict[str, str] = {}
    out: dict[str, Any] = {}

    name = str(raw.get("name") or "").strip()
    if not name or len(name) > 200:
        errors["name"] = "clubinfo.error.name"
    out["name"] = name

    for key, limit in TEXT_LIMITS.items():
        value = str(raw.get(key) or "").replace("\r\n", "\n").strip()
        if len(value) > limit:
            errors[key] = "clubinfo.error.too_long"
        out[key] = value

    address = str(raw.get("address") or "").strip()
    if len(address) > 300:
        errors["address"] = "clubinfo.error.too_long"
    out["address"] = address

    for key in PHONES:
        value = str(raw.get(key) or "").strip()
        if value and not _valid_phone(value):
            errors[key] = "clubinfo.error.phone"
        out[key] = value

    email = str(raw.get("email") or "").strip()
    try:
        normalize_email(email)
    except InvalidEmail:
        errors["email"] = "clubinfo.error.email"
    out["email"] = email

    for key in LINKS:
        try:
            out[key] = _link(key, str(raw.get(key) or ""))
        except ValueError:
            errors[key] = "clubinfo.error.link"
            out[key] = str(raw.get(key) or "").strip()
        if len(out[key]) > 300:
            errors[key] = "clubinfo.error.too_long"

    contacts: list[dict[str, str]] = []
    rows = raw.get("contacts") or []
    if not isinstance(rows, list):
        rows = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        item = {k: str(row.get(k) or "").strip() for k in ("name", "role", "phone")}
        if not any(item.values()):
            continue
        if not item["name"] or len(item["name"]) > 150 or len(item["role"]) > 150:
            errors["contacts"] = "clubinfo.error.contact"
        if item["phone"] and not _valid_phone(item["phone"]):
            errors["contacts"] = "clubinfo.error.contact"
        contacts.append(item)
    if len(contacts) > MAX_CONTACTS:
        errors["contacts"] = "clubinfo.error.contacts_many"
    out["contacts"] = contacts

    if errors:
        raise ValidationFailed(errors)
    return out


class ClubInfoService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx

    @property
    def can_edit(self) -> bool:
        return self.ctx.actor.is_admin

    def _club(self) -> Club:
        club = self.session.get(Club, self.ctx.club_id)
        assert club is not None
        return club

    def _row(self) -> ClubInfo | None:
        # One row per club (unique ``club_id``), so a soft-deleted row is still "the" row.
        return self.session.scalar(select(ClubInfo).where(ClubInfo.club_id == self.ctx.club_id))

    def page(self) -> ClubPage:
        club, row = self._club(), self._row()
        page = ClubPage(name=club.name)
        if row is not None and row.deleted_at is None:
            for key in ("about", "history", "address", "email", *LINKS, *PHONES):
                setattr(page, key, getattr(row, key) or "")
            page.contacts = [
                {k: str(c.get(k) or "") for k in ("name", "role", "phone")}
                for c in (row.contacts or [])
            ]
        return page

    def save(self, raw: Mapping[str, Any]) -> ClubPage:
        if not self.can_edit:
            raise PermissionDenied("clubinfo.update")
        data = normalize(raw)
        club = self._club()
        name = data.pop("name")
        if name != club.name:
            record(
                self.session,
                "update",
                "club",
                club.id,
                changes={"name": [club.name, name]},
            )
            club.name = name
        row = self._row()
        if row is None:
            row = ClubInfo(club_id=self.ctx.club_id, contacts=[])
            self.session.add(row)
        elif row.deleted_at is not None:
            row.deleted_at = row.deleted_by = None
        for key, value in data.items():
            if key == "contacts":
                if (row.contacts or []) != value:
                    row.contacts = value
            elif (getattr(row, key) or "") != value:
                setattr(row, key, value or None)
        self.session.flush()
        return self.page()
