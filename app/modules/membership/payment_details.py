"""How to pay the club: the bank details entered once and shown in the cabinet beside the
debt.

* **One set for the club and, where a member club has an account of its own, a set for that
  club.** A set of a member club replaces the club's as a whole: fields of two accounts
  never mix. A set with nothing in it counts as not filled in.
* **Money goes there**, so the settings are open by a right of their own (``DETAILS``),
  which nobody but the super-administrator has until it is given: to an administrator as
  ``admin.payment_details``, to the others as this resource. Who is not an administrator
  changes only the sets of the member clubs they work in; the club's own set is theirs only
  while there are no member clubs. The change log keeps every value before and after, and
  the administrators are told (``PaymentDetailsChanged``). A page opened before somebody
  else's change cannot put the old account back: a save names the ``version`` it started
  from.
* **With its member club.** The set of a deleted member club is kept while the club is in
  the trash and goes with it for good (``CLUB_DETAILS``). Deleting or restoring the club
  changes where its athletes pay, so the administrators are told then too.
* **The purpose** is a template: ``{name}`` is the athlete, ``{month}`` the month paid for.
  People type the words of their own language (``membership.pay.token.*``).

The program takes no payments: it only shows where to send the money.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import Translator
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.extensions import MemberClubData
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import MemberClubService
from app.modules.membership.domain import EXPIRING_DAYS
from app.modules.membership.events import PaymentDetailsChanged
from app.modules.membership.models import PaymentDetails

DETAILS = "membership.details"  # permission resource: on or off
RIGHT = f"{DETAILS}.update"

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
# The form of a host name; ``_one_alphabet`` looks at its letters.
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


def _one_alphabet(label: str) -> bool:
    """A part of a host name in letters of one alphabet: a Cyrillic letter among Latin
    ones looks the same and leads elsewhere. A name wholly in Cyrillic is fine."""
    if label.startswith("xn--"):  # the same name as it is sent over the network
        try:
            label = label[4:].encode("ascii").decode("punycode")
        except UnicodeError:
            return False
    if unicodedata.normalize("NFKC", label) != label:  # letters drawn as other ones
        return False
    return len({unicodedata.name(c, "?").split()[0] for c in label if c.isalpha()}) <= 1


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
        and all(_one_alphabet(label) for label in (parts.hostname or "").split("."))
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


def version_of(details: PaymentDetails | None) -> str:
    """Which state of a set somebody has read; empty: there was none yet."""
    if details is None:
        return ""
    at = details.updated_at  # SQLite gives UTC without a zone
    return (at.astimezone(UTC) if at.tzinfo else at).strftime("%Y%m%dT%H%M%S%f")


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

    @property
    def version(self) -> str:
        return version_of(self.details)


class PaymentDetailsService:
    """The settings, for those who have the right ``DETAILS``."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        PermissionService(session, ctx.actor).require(RIGHT)
        self.session = session
        self.ctx = ctx
        self.repo = PaymentDetailsRepository(session, ctx)

    def _found(self) -> dict[str | None, PaymentDetails]:
        return {d.member_club_id: d for d in self.repo.list(self.repo.query())}

    def rows(self) -> list[DetailsRow]:
        """The sets the person may change, filled in or not. An administrator: the club's
        first, then every member club. Anybody else: the member clubs they work in, and the
        club's own set only where there are no member clubs."""
        found = self._found()
        svc = MemberClubService(self.session, self.ctx)
        clubs: Sequence[MemberClub] = svc.list()
        common = DetailsRow(None, found.get(None))
        if self.ctx.actor.is_admin or not clubs:
            shown = [c for c in clubs if c.is_active or c.id in found]
            return [common, *(DetailsRow(c, found.get(c.id)) for c in shown)]
        return [DetailsRow(c, found.get(c.id)) for c in svc.visible()]

    def common_filled(self) -> bool:
        """Is there a set of the whole club, which a member club without its own uses?"""
        return filled(self._found().get(None))

    def row(self, member_club_id: str | None) -> DetailsRow:
        """The set of the club (``None``) or of a member club of this club."""
        for row in self.rows():
            if (row.club.id if row.club else None) == (member_club_id or None):
                return row
        if not member_club_id:
            raise PermissionDenied(RIGHT, "membership.error.pay_common")
        raise NotFound(f"MemberClub {member_club_id}")

    def by_id(self, details_id: str) -> DetailsRow | None:
        """The set of a change log entry, while its member club is there."""
        return next((r for r in self.rows() if r.details and r.details.id == details_id), None)

    def missing(self) -> bool:
        """Some athletes, of the clubs the person answers for, are not told where to pay:
        there is no common set, and not every member club has its own."""
        if self.common_filled():
            return False
        rows = self.rows()
        own = [r for r in rows if r.club]
        return any(not r.filled for r in own) if own else bool(rows)

    def clean(self, raw: Mapping[str, Any], t: Translator) -> dict[str, str | None]:
        """Checked values, every field in; spaces and dashes in the numbers do not matter."""
        errors: dict[str, str] = {}
        out: dict[str, str | None] = {}
        for name, limit in LIMITS.items():
            value = str(raw.get(name) or "").replace("\r\n", "\n").strip()
            if name in ("iban", "card_number", "tax_code"):
                value = re.sub(r"[\s\-\u2010-\u2015]", "", value).upper()
            # The purpose is measured as it is stored, below: its words in braces are of
            # another length there.
            if name != "purpose" and len(value) > limit:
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
            elif len(stored) > LIMITS["purpose"]:
                errors["purpose"] = "membership.error.too_long"
            out["purpose"] = stored
        if errors:
            raise ValidationFailed(errors)
        return out

    def save(
        self,
        member_club_id: str | None,
        values: Mapping[str, str | None],
        version: str | None = None,
    ) -> bool:
        """Whether anything changed. ``version`` is the state the values were typed over
        (``version_of``): another one by now, and nothing is saved; None: not asked. The
        administrators are told after the commit."""
        club = self.row(member_club_id).club
        try:
            with savepoint(self.session):
                details = self._write(club, values, version)
        except IntegrityError:  # somebody else's first save of this set came in between
            with savepoint(self.session):
                details = self._write(club, values, version)
        if details is None:
            return False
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

    def _write(
        self, club: MemberClub | None, values: Mapping[str, str | None], version: str | None
    ) -> PaymentDetails | None:
        """The set as it is saved; None: nothing to change."""
        details = self._locked(club)
        if details is not None and all(getattr(details, k) == v for k, v in values.items()):
            return None
        if version is not None and version != version_of(details):
            raise ValidationFailed({"version": "membership.error.pay_changed"})
        if details is not None:
            self.repo.update(details, dict(values))
        elif any(values.values()):
            details = self.repo.add(
                PaymentDetails(member_club_id=club.id if club else None, **values)
            )
        self.session.flush()
        return details

    def _locked(self, club: MemberClub | None) -> PaymentDetails | None:
        """The set as it is in the database now, held until the commit."""
        stmt = self.repo.query().where(
            PaymentDetails.member_club_id == club.id
            if club
            else PaymentDetails.member_club_id.is_(None)
        )
        return self.session.scalars(
            stmt.with_for_update().execution_options(populate_existing=True)
        ).first()


def _of_club(session: Session, club: MemberClub) -> list[PaymentDetails]:
    """The sets of a member club, deleted ones too."""
    return list(
        session.scalars(
            select(PaymentDetails).where(
                PaymentDetails.club_id == club.club_id, PaymentDetails.member_club_id == club.id
            )
        )
    )


def _club_switched(session: Session, ctx: ClubContext, club: MemberClub, live: bool) -> None:
    """The member club was deleted or restored: its athletes pay by another set now."""
    for details in _of_club(session, club):
        if details.deleted_at is None and filled(details):
            bus.publish(
                session,
                PaymentDetailsChanged(
                    club_id=ctx.club_id,
                    actor_id=ctx.actor.user_id,
                    details_id=details.id,
                    member_club_id=club.id,
                    reason="club_restored" if live else "club_deleted",
                ),
            )


CLUB_DETAILS = MemberClubData(PaymentDetails.__tablename__, _of_club, _club_switched)


def _tax_code_valid(value: str) -> bool:
    """8 digits of a company or 10 of a person."""
    return value.isascii() and value.isdigit() and len(value) in (8, 10)
