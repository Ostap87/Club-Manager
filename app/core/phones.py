"""Phone numbers as links: the compact form and the messengers that open a chat by number.

The formats of the links:

* Telegram: ``https://t.me/+<number>`` (https://core.telegram.org/api/links);
* WhatsApp: ``https://wa.me/<number>``, digits only, without the plus
  (https://faq.whatsapp.com/5913398998672934);
* Viber: ``viber://chat?number=%2B<number>``. Viber documents links by number only for
  business accounts (``viber.me``); this scheme is what its applications answer to for an
  ordinary person, and the plus has to be percent-encoded.

Whether the person really uses a messenger cannot be known from the number: the messenger
itself says so when the chat opens.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote

import phonenumbers

_E164 = re.compile(r"\+[1-9]\d{7,14}")


@dataclass(frozen=True)
class MessengerLink:
    key: str  # the icon and the end of the locale key ``common.messenger.<key>``
    href: str
    external: bool  # a web address (a new tab), not an application's own scheme


def compact_phone(value: str | None) -> str:
    """Compact a displayed number; only infer Ukraine for local 0XX numbers."""
    number = re.sub(r"[\s().-]", "", value or "")
    if number.startswith("00"):
        return "+" + number[2:]
    if re.fullmatch(r"0[1-9]\d{8}", number):
        return "+38" + number
    if re.fullmatch(r"380\d{9}", number):
        return "+" + number
    return number


def _number_type(number: str) -> int | None:
    """``PhoneNumberType`` of a full international number that can exist, else None."""
    if not _E164.fullmatch(number):
        return None
    try:
        parsed = phonenumbers.parse(number, None)
    except phonenumbers.NumberParseException:
        return None
    return phonenumbers.number_type(parsed) if phonenumbers.is_valid_number(parsed) else None


def is_landline(value: str | None) -> bool:
    return _number_type(compact_phone(value)) == phonenumbers.PhoneNumberType.FIXED_LINE


def messenger_links(value: str | None) -> list[MessengerLink]:
    """The messengers for this number; none when it is not a valid international number
    (one with a digit missing opens somebody else's chat or nothing) or is a landline."""
    number = compact_phone(value)
    if _number_type(number) in (None, phonenumbers.PhoneNumberType.FIXED_LINE):
        return []
    return [
        MessengerLink("telegram", f"https://t.me/{number}", True),
        MessengerLink("whatsapp", f"https://wa.me/{number[1:]}", True),
        MessengerLink("viber", f"viber://chat?number={quote(number, safe='')}", False),
    ]
