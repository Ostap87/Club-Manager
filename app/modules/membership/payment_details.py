"""How to pay the club: the bank details an administrator enters once and the cabinet shows
beside the debt.

* **One set for the club and, where a member club has an account of its own, a set for that
  club.** A set of a member club replaces the club's as a whole: fields of two accounts
  never mix. A set with nothing in it counts as not filled in.
* **Money goes there**, so only administrators read and change the settings, the change log
  keeps every value before and after, and the other administrators are told
  (``PaymentDetailsChanged``).
* **The purpose** is a template: ``{name}`` is the athlete, ``{month}`` the month paid for.
  People type the words of their own language (``membership.pay.token.*``).

The program takes no payments: it only shows where to send the money.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import Translator
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import MemberClubService
from app.modules.membership.domain import EXPIRING_DAYS
from app.modules.membership.events import PaymentDetailsChanged
from app.modules.membership.models import PaymentDetails

LIMITS = {
    "recipient": 200,
    "iban": 29,
    "tax_code": 10,
    "bank": 120,
    "purpose": 160,
    "card_number": 19,
    "pay_url": 500,
    "note": 500,
}
FIELDS = tuple(LIMITS)
TOKENS = ("name", "month")

_IBAN = re.compile(r"UA\d{27}")
_CARD = re.compile(r"\d{13,19}")
_TOKEN = re.compile(r"\{([^{}]*)\}")
_HOST = re.compile(r"(?=.{4,253}\Z)([^\W_]([\w-]*[^\W_])?\.)+[^\W\d_][\w-]*[^\W_]")


# ---- the numbers ---------------------------------------------------------------------------


def iban_valid(value: str) -> bool:
    """A Ukrainian IBAN: UA, 27 digits, and the check digits of ISO 13616 (mod 97)."""
    if not (value.isascii() and _IBAN.fullmatch(value)):
        return False
    digits = "".join(str(int(c, 36)) for c in value[4:] + value[:4])
    return int(digits) % 97 == 1


def card_valid(value: str) -> bool:
    """13-19 digits whose last one is the Luhn check digit."""
    if not (value.isascii() and _CARD.fullmatch(value)):
        return False
    total = 0
    for i, c in enumerate(reversed(value)):
        n = int(c) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0 and value.strip("0") != ""


def grouped(value: str | None) -> str:
    """An IBAN or a card number as people read it: four characters at a time."""
    text = value or ""
    return " ".join(text[i : i + 4] for i in range(0, len(text), 4))


def _link_valid(value: str) -> bool:
    if any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
        return False
    try:
        parts = urlsplit(value)
        _ = parts.port  # raises on a port that is not a number
    except ValueError:
        return False
    # A user name before the host would hide where the link really leads.
    return (
        parts.scheme == "https"
        and parts.username is None
        and _HOST.fullmatch(parts.hostname or "") is not None
    )


# ---- the purpose of the payment --------------------------------------------------------------


def shown_purpose(template: str | None, t: Translator) -> str:
    """The template with the words of the reader's language in the braces."""
    text = template or ""
    for token in TOKENS:
        text = text.replace(f"{{{token}}}", f"{{{t.gettext(f'membership.pay.token.{token}')}}}")
    return text


def _stored_purpose(text: str, t: Translator) -> str | None:
    """What was typed as it is stored; None when a word in braces is not known."""
    words = {t.gettext(f"membership.pay.token.{token}").casefold(): token for token in TOKENS}
    known = {**words, **{token: token for token in TOKENS}}
    unknown = False

    def one(m: re.Match[str]) -> str:
        nonlocal unknown
        token = known.get(m.group(1).strip().casefold())
        unknown = unknown or token is None
        return f"{{{token}}}"

    stored = _TOKEN.sub(one, text)
    if unknown or "{" in _TOKEN.sub("", stored) or "}" in _TOKEN.sub("", stored):
        return None
    return stored


def purpose_for(details: PaymentDetails, athlete: Athlete, month: date, t: Translator) -> str:
    """The purpose ready to be copied; without a template, the usual one."""
    template = details.purpose or t.gettext("membership.pay.purpose_default")
    said = t.gettext(f"membership.pay.month.{month.month}")
    return template.replace("{month}", f"{said} {month.year}").replace("{name}", athlete.full_name)


def paid_month(today: date, start: date | None, ends: date | None, debt: bool) -> date:
    """Which month a payment made now is for: a debt is for the membership it is on; a
    membership about to end is followed by the next one; otherwise this month."""
    if debt and start is not None:
        return start
    if ends is not None and today <= ends <= today + timedelta(days=EXPIRING_DAYS):
        return ends + timedelta(days=1)
    return today


# ---- the settings ----------------------------------------------------------------------------


def filled(details: PaymentDetails | None) -> bool:
    """There is something to pay by: a purpose or a tax code alone tells nobody where."""
    return details is not None and any(
        getattr(details, f) for f in ("iban", "card_number", "pay_url", "note")
    )


def details_for(session: Session, club_id: str, athlete: Athlete) -> PaymentDetails | None:
    """What the athlete pays by: the set of their member club when it is filled in, else
    the club's. By club and athlete only, no viewer: the cabinet asks."""
    club = athlete.live_club
    rows = session.scalars(
        select(PaymentDetails).where(
            PaymentDetails.club_id == club_id, PaymentDetails.deleted_at.is_(None)
        )
    ).all()
    by_club = {r.member_club_id: r for r in rows}
    own = by_club.get(club.id) if club is not None else None
    for found in (own, by_club.get(None)):
        if filled(found):
            return found
    return None


class PaymentDetailsRepository(TenantRepository[PaymentDetails]):
    model = PaymentDetails


@dataclass(frozen=True)
class DetailsRow:
    """One set of the settings page: the club's own (``club`` is None) or a member club's."""

    club: MemberClub | None
    details: PaymentDetails | None

    @property
    def filled(self) -> bool:
        return filled(self.details)


class PaymentDetailsService:
    """The settings: administrators only."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        if not ctx.actor.is_admin:
            raise PermissionDenied("Only administrators see and change the payment details")
        self.session = session
        self.ctx = ctx
        self.repo = PaymentDetailsRepository(session, ctx)

    def rows(self) -> list[DetailsRow]:
        """The club's set first, then every member club, filled in or not."""
        found = {d.member_club_id: d for d in self.repo.list(self.repo.query())}
        clubs: Sequence[MemberClub] = MemberClubService(self.session, self.ctx).list()
        return [
            DetailsRow(None, found.get(None)),
            *(DetailsRow(c, found.get(c.id)) for c in clubs if c.is_active or c.id in found),
        ]

    def row(self, member_club_id: str | None) -> DetailsRow:
        """The set of the club (``None``) or of a member club of this club."""
        for row in self.rows():
            if (row.club.id if row.club else None) == (member_club_id or None):
                return row
        raise NotFound(f"MemberClub {member_club_id}")

    def clean(self, raw: Mapping[str, Any], t: Translator) -> dict[str, str | None]:
        """Checked values, every field in; spaces and dashes in the numbers do not matter."""
        errors: dict[str, str] = {}
        out: dict[str, str | None] = {}
        for name, limit in LIMITS.items():
            value = str(raw.get(name) or "").replace("\r\n", "\n").strip()
            if name in ("iban", "card_number", "tax_code"):
                value = re.sub(r"[\s\-\u2010-\u2015]", "", value).upper()
            if len(value) > limit:
                errors[name] = "membership.error.too_long"
            out[name] = value or None
        checks = {
            "iban": (iban_valid, "membership.error.iban"),
            "card_number": (card_valid, "membership.error.card"),
            "tax_code": (_tax_code_valid, "membership.error.tax_code"),
            "pay_url": (_link_valid, "membership.error.pay_url"),
        }
        for name, (valid, key) in checks.items():
            value = out[name] or ""
            if value and not valid(value):
                errors[name] = key
        if out["purpose"]:
            stored = _stored_purpose(" ".join(out["purpose"].split()), t)
            if stored is None:
                errors["purpose"] = "membership.error.purpose"
            out["purpose"] = stored
        if errors:
            raise ValidationFailed(errors)
        return out

    def save(self, member_club_id: str | None, values: Mapping[str, str | None]) -> bool:
        """Whether anything changed. The other administrators are told after the commit."""
        row = self.row(member_club_id)
        details = row.details
        if details is None:
            if not any(values.values()):
                return False
            details = self.repo.add(
                PaymentDetails(member_club_id=row.club.id if row.club else None, **values)
            )
        elif all(getattr(details, k) == v for k, v in values.items()):
            return False
        else:
            self.repo.update(details, dict(values))
        self.session.flush()
        bus.publish(
            self.session,
            PaymentDetailsChanged(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                details_id=details.id,
                member_club_id=details.member_club_id,
            ),
        )
        return True


def _tax_code_valid(value: str) -> bool:
    """8 digits of a company or 10 of a person."""
    return value.isascii() and value.isdigit() and len(value) in (8, 10)
