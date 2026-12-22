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
# Some countries (the USA) do not tell the two apart by the number.
_MOBILE = frozenset(
    {phonenumbers.PhoneNumberType.MOBILE, phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE}
)


@dataclass(frozen=True)
class MessengerLink:
    key: str  # the icon and the end of the locale key ``common.messenger.<key>``
    href: str
    external: bool  # a web address (a new tab), not an application's own scheme


def _parsed(number: str) -> phonenumbers.PhoneNumber | None:
    """The number when it is a full international one that can exist, else None."""
    if not _E164.fullmatch(number):
        return None
    try:
        parsed = phonenumbers.parse(number, None)
    except phonenumbers.NumberParseException:
        return None
    return parsed if phonenumbers.is_valid_number(parsed) else None


def compact_phone(value: str | None) -> str:
    """The number to dial and to copy: compact, international; only infer Ukraine for local
    0XX numbers. A valid number loses its trunk zero (``+380 (0) 67…``); anything that is
    not a valid number stays as it is written, without the spaces and brackets."""
    number = re.sub(r"[\s().-]", "", value or "")
    if number.startswith("00"):
        number = "+" + number[2:]
    elif re.fullmatch(r"0[1-9]\d{8}", number):
        number = "+38" + number
    elif re.fullmatch(r"380\d{9}", number):
        number = "+" + number
    parsed = _parsed(number)
    if parsed is None:
        return number
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def is_mobile(value: str | None) -> bool:
    """Whether the number is valid and may be a mobile one."""
    parsed = _parsed(compact_phone(value))
    return parsed is not None and phonenumbers.number_type(parsed) in _MOBILE


def messenger_links(value: str | None) -> list[MessengerLink]:
    """The messengers for this number; none when it is not a valid international number
    (one with a digit missing opens somebody else's chat or nothing) or cannot be a mobile
    one (a landline, a toll-free line)."""
    if not is_mobile(value):
        return []
    number = compact_phone(value)
    return [
        MessengerLink("telegram", f"https://t.me/{number}", True),
        MessengerLink("whatsapp", f"https://wa.me/{number[1:]}", True),
        MessengerLink("viber", f"viber://chat?number={quote(number, safe='')}", False),
    ]
