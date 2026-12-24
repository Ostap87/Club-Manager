"""Passwords that are guessed first: words known from leaks and names from around.

Everything happens on this computer: a short list written for the program
(``common_passwords.txt``) and rules that cover the usual ways to dress a word up — a
capital letter, digits, a year or a sign at the end, look-alike characters, writing it
backwards, the other keyboard layout. A password is refused when next to nothing is left
of it once such words, the names of the club, the person and the program, runs of keys and
years are taken out. A phrase of several uncommon words has plenty left and passes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.i18n import get_translator
from app.core.models import Club, User

LIST_FILE = Path(__file__).with_name("common_passwords.txt")
# Fewer unpredictable characters than this: refused (two digits count as one letter).
ENOUGH_LEFT = 3
MIN_NAME = 3

_LOOKALIKE = str.maketrans("0134578@$!", "oieastbasi")
_BETWEEN_LETTERS = re.compile(r"(?<=[^\W\d_])[0134578@$!]+(?=[^\W\d_])")
_FIRST_SIGN = re.compile(r"^[@$]+(?=[^\W\d_])")
_YEAR = re.compile(r"(?:19|20)\d\d")
_SAME = re.compile(r"(.)\1{2,}")
_WORD = re.compile(r"[^\W\d_]+")
_RUNS = (
    "0123456789",
    "1234567890",
    "abcdefghijklmnopqrstuvwxyz",
    "1qaz2wsx3edc4rfv5tgb6yhn7ujm8ik9ol0p",  # the columns of the keyboard
)
_RUN = 3  # digits or letters next to each other
_CUT = "\x00"


@dataclass(frozen=True)
class _Lists:
    words: frozenset[str]
    to_cyrillic: dict[int, int]
    to_latin: dict[int, int]
    translit: tuple[dict[int, str], ...]  # the official spelling, the everyday one
    rows: tuple[str, ...]


@lru_cache(maxsize=1)
def _lists() -> _Lists:
    parts: dict[str, list[str]] = {}
    section = ""
    for line in LIST_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("#"):
            continue
        if line in ("[words]", "[layout]", "[translit]"):
            section = line.strip("[]")
        elif line:
            parts.setdefault(section, []).append(line)
    words = {w for line in parts["words"] for w in line.casefold().split()}
    latin, cyrillic = parts["layout"]
    return _Lists(
        words=frozenset(words | {w[::-1] for w in words if len(w) > 3}),
        to_cyrillic=str.maketrans(latin, cyrillic),
        to_latin=str.maketrans(cyrillic, latin),
        translit=tuple(
            {ord(p.strip()[0]): p.strip()[1:].strip() for p in line.split("|")}
            for line in parts["translit"]
        ),
        rows=(*_RUNS, latin[:10], latin[12:21], latin[23:30]),
    )


def _spellings(names: Iterable[str]) -> set[str]:
    """The words of the names, also in Latin letters."""
    out: set[str] = set()
    for name in names:
        words = _WORD.findall((name or "").casefold())
        for word in (*words, "".join(words)):
            out.update((word, *(word.translate(t) for t in _lists().translit)))
    return {w for w in out if len(w) >= MIN_NAME}


def _variants(password: str) -> set[str]:
    """The password as typed, in the other keyboard layout, with look-alikes undone."""
    low = password.casefold()
    lists = _lists()
    typed = {low, low.translate(lists.to_cyrillic), low.translate(lists.to_latin)}
    plain = {
        _FIRST_SIGN.sub(
            lambda m: m.group().translate(_LOOKALIKE),
            _BETWEEN_LETTERS.sub(lambda m: m.group().translate(_LOOKALIKE), t),
        )
        for t in typed
    }
    return typed | plain


def _without_runs(text: str) -> str:
    """Neighbouring keys, the alphabet and counting, three or more in a row."""
    out: list[str] = []
    i = 0
    while i < len(text):
        longest = 0
        for row in _lists().rows:
            for line in (row, row[::-1]):
                n = _RUN
                while i + n <= len(text) and text[i : i + n] in line:
                    longest = max(longest, n)
                    n += 1
        out.append(_CUT if longest else text[i])
        i += longest or 1
    return "".join(out)


def _left(text: str, words: list[str]) -> int:
    for word in words:
        text = text.replace(word, _CUT)
    text = _SAME.sub(_CUT, _without_runs(_YEAR.sub(_CUT, text)))
    letters = sum(c.isalpha() for c in text)
    digits = sum(c.isdigit() for c in text)
    return letters + digits // 2


def is_weak(password: str, names: Iterable[str] = ()) -> bool:
    """Is it one of the first passwords somebody would try for this person?"""
    words = sorted(_lists().words | _spellings(names), key=lambda w: (-len(w), w))
    return any(_left(v, words) < ENOUGH_LEFT for v in _variants(password))


def guessable_names(
    db: Session, settings: Settings, user: User | None = None, *more: str | None
) -> list[str]:
    """The program's name, the clubs of the installation (all of them: a club's name is no
    secret anywhere) and the person's; ``more``: what a form says before there is an
    account."""
    names = [get_translator(settings.default_locale).gettext("app.name"), "scm"]
    names += db.scalars(select(Club.name))
    if user is not None:
        names += [user.display_name, user.username, (user.email or "").partition("@")[0]]
    return names + [m for m in more if m]


__all__ = ["guessable_names", "is_weak"]
