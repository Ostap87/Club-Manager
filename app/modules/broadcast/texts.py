"""The words of a broadcast: placeholders and ready texts.

A placeholder is a word in braces. The words are Ukrainian and live in the locale
(``broadcast.token.<key>``); an apostrophe may be typed any way a keyboard types it."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date

from app.core.i18n import Translator

NAME, GROUP, DATE = "name", "group", "date"
TOKENS = (NAME, GROUP, DATE)
TEMPLATES = (
    "training_cancelled",
    "schedule_changed",
    "payment",
    "medical",
    "tournament",
    "meeting",
)
# Ready texts that are about money: the box is ticked with them.
MONEY_TEMPLATES = frozenset({"payment"})
_BRACES = re.compile(r"\{([^{}\n]{1,40})\}")
_APOSTROPHES = str.maketrans(dict.fromkeys("\u2019\u02bc`\u00b4\u2018", "'"))


def _norm(word: str) -> str:
    return word.strip().lower().translate(_APOSTROPHES)


def _words(t: Translator) -> dict[str, str]:
    return {_norm(t.gettext(f"broadcast.token.{k}")): k for k in TOKENS}


def tokens(t: Translator) -> list[str]:
    """The placeholders as they are typed: ``{...}``."""
    return ["{" + t.gettext(f"broadcast.token.{k}") + "}" for k in TOKENS]


def used(t: Translator, text: str) -> set[str]:
    words = _words(t)
    return {words[w] for w in map(_norm, _BRACES.findall(text)) if w in words}


def unknown(t: Translator, text: str) -> list[str]:
    """What stands in braces and is no placeholder: a typing error people would get."""
    words = _words(t)
    return [w for w in _BRACES.findall(text) if _norm(w) not in words]


def fill(t: Translator, text: str, values: Mapping[str, str]) -> str:
    words = _words(t)

    def one(m: re.Match[str]) -> str:
        key = words.get(_norm(m.group(1)))
        return values.get(key, "") if key else m.group(0)

    return _BRACES.sub(one, text)


def show_date(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def template(t: Translator, key: str) -> tuple[str, str] | None:
    """(subject, text) of a ready text."""
    if key not in TEMPLATES:
        return None
    return (
        t.gettext(f"broadcast.template.{key}.title"),
        t.gettext(f"broadcast.template.{key}.text"),
    )
