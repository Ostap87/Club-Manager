"""The e-mail address of an account: cleaning and checking what a person typed."""

from __future__ import annotations

import re
import unicodedata

MAX_LENGTH = 254
# One address, nothing that could turn it into a list or a header: no spaces, commas,
# semicolons, angle brackets or quotes.
_EMAIL = re.compile(r"^[^@\s,;<>\"'()\[\]\\]+@[^@\s,;<>\"'()\[\]\\]+\.[^@\s,;<>\"'()\[\]\\.]+$")


class InvalidEmail(ValueError):
    pass


def normalize_email(raw: str | None) -> str | None:
    """``" Parent@Example.COM "`` -> ``"parent@example.com"``; empty -> None.

    Raises :class:`InvalidEmail` for anything that is not one plain address."""
    value = unicodedata.normalize("NFKC", raw or "").strip()
    if not value:
        return None
    if len(value) > MAX_LENGTH or not _EMAIL.match(value) or ".." in value:
        raise InvalidEmail(value)
    return value.lower()


def looks_like_email(value: str) -> bool:
    return "@" in value
