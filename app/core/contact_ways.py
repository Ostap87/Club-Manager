"""How a person likes to be reached: up to three ways in the person's own order (1, 2, 3).

A record that has contacts (a user's profile, an athlete, a parent) keeps the ways as a list
of keys in a JSON column, None when nothing is said. What can be offered depends on the
contacts the record has: a way whose number or address is gone drops out (``usable_ways``),
when the record is saved and again when it is shown, so the rest move up.

The form is ``ways_field`` of ``core/partials/_contact_ways.html`` (three selects, turned into
buttons by ``static/js/contact-ways.js``); ``contact_ways`` there draws the links.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import quote

from app.core.phones import compact_phone, is_mobile, messenger_links

MAX_WAYS = 3
FIELD = "contact_ways"
FORM_FIELD = "contact_way_"  # contact_way_1, contact_way_2, contact_way_3


class ContactWay(StrEnum):
    PHONE = "phone"
    VIBER = "viber"
    WHATSAPP = "whatsapp"
    TELEGRAM = "telegram"
    EMAIL = "email"
    IN_APP = "in_app"


WAYS: tuple[str, ...] = tuple(w.value for w in ContactWay)
WAY_LABELS = "common.way."
WAYS_ERROR = "common.ways.error"  # the message of a refused choice
MOBILE_NEEDED = "common.ways.flash_mobile"  # said after saving when ``left_out``
_MESSENGERS = frozenset({ContactWay.VIBER, ContactWay.WHATSAPP, ContactWay.TELEGRAM})
_ICONS = {ContactWay.EMAIL.value: "mail", ContactWay.IN_APP.value: "message"}


@dataclass(frozen=True)
class WayLink:
    """One way as a page shows it."""

    key: str  # of ``ContactWay``
    n: int  # 1, 2, 3
    href: str  # empty: named, but nothing to open here
    external: bool = False  # a web address (a new tab)

    @property
    def icon(self) -> str:
        return _ICONS.get(self.key, self.key)


def clean_ways(raw: Any) -> list[str] | None:
    """The chosen ways in their order: empty places and repetitions go, None when nothing is
    left. ``ValueError`` for an unknown way or more than ``MAX_WAYS``."""
    if raw is None or raw == "":
        return None
    if not isinstance(raw, list | tuple):
        raise ValueError("contact ways")
    ways = list(dict.fromkeys(str(w).strip() for w in raw if w not in (None, "")))
    if len(ways) > MAX_WAYS or any(w not in WAYS for w in ways):
        raise ValueError("contact ways")
    return ways or None


def available_ways(*, phone: str | None, email: str | None, telegram: str | None) -> set[str]:
    """What these contacts allow. Messages in the program need no contact."""
    found = {ContactWay.IN_APP.value}
    if (phone or "").strip():
        found.add(ContactWay.PHONE.value)
    if is_mobile(phone):
        found |= {ContactWay.VIBER.value, ContactWay.WHATSAPP.value, ContactWay.TELEGRAM.value}
    if (telegram or "").strip():
        found.add(ContactWay.TELEGRAM.value)
    if (email or "").strip():
        found.add(ContactWay.EMAIL.value)
    return found


def usable_ways(
    ways: Iterable[str] | None,
    *,
    phone: str | None,
    email: str | None,
    telegram: str | None = None,
) -> list[str] | None:
    """The ways the contacts still allow, in the same order; None when none is left."""
    allowed = available_ways(phone=phone, email=email, telegram=telegram)
    return [w for w in ways or () if w in allowed] or None


def ways_from_form(get: Callable[[str], Any], prefix: str = "") -> list[str]:
    """The three fields of the form, in their order (not checked)."""
    return [str(get(f"{prefix}{FORM_FIELD}{n}") or "") for n in range(1, MAX_WAYS + 1)]


def mail_href(email: str) -> str:
    """The link that opens a letter to this address and to no other: in ``a?bcc=b@…`` the
    question mark would begin the letter's fields. The filter ``mailto`` of the templates."""
    return f"mailto:{quote(email, safe='@')}"


def left_out(ways: Iterable[str] | None, *, phone: str | None, telegram: str | None = None) -> bool:
    """A messenger among the ways the person sent cannot be kept: it needs a mobile number."""
    allowed = available_ways(phone=phone, email=None, telegram=telegram)
    return any(w in _MESSENGERS and w not in allowed for w in ways or ())


def way_links(
    ways: Sequence[str] | None,
    *,
    phone: str | None = None,
    email: str | None = None,
    telegram: str | None = None,
    in_app: str | None = None,
) -> list[WayLink]:
    """The ways as links, numbered anew without those that cannot be used now. ``in_app``:
    the address of the chat; "" names the way without a link; None: there is no such way
    here. The caller has checked the right to see the contacts."""
    hrefs: dict[str, tuple[str, bool]] = {
        m.key: (m.href, m.external) for m in messenger_links(phone)
    }
    if phone:
        hrefs[ContactWay.PHONE.value] = (f"tel:{compact_phone(phone)}", False)
    if telegram:  # the name finds the person also when the number is hidden there
        hrefs[ContactWay.TELEGRAM.value] = (f"https://t.me/{telegram}", True)
    if email:
        hrefs[ContactWay.EMAIL.value] = (mail_href(email), False)
    if in_app is not None:
        hrefs[ContactWay.IN_APP.value] = (in_app, False)
    shown = [w for w in ways or () if w in hrefs]
    return [WayLink(w, n, *hrefs[w]) for n, w in enumerate(shown, 1)]
