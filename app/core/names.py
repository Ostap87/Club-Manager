"""Names of people as they are typed and as they are looked for.

A name reaches the program from many keyboards: «Мар'яна» with any of a dozen
apostrophes, «й» as one sign or as two (files from a Mac), «Нечуй–Левицький» with a long
dash, a Latin "i" inside a Ukrainian word. ``fold_name`` makes one form of them all, for
the stored search text and for the words of a query alike, so SQLite and PostgreSQL
compare the same letters: neither lowers Cyrillic the same way.

``sort_key`` puts names in the order of the Ukrainian alphabet in any database: by code
points «Іваненко» would stand after «Яценко» (SQLite), and the order of PostgreSQL depends
on how the server was set up. The key is made of Latin letters only.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

# Everything typed as an apostrophe, and marks that are not seen at all: left out.
_DROP = dict.fromkeys(
    map(
        ord,
        "'\"`\u00b4\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f\u2032\u2033\u02b9\u02bb"
        "\u02bc\u02bd\u02c8\uff07\u00ad\u200b\u200c\u200d\u2060\ufeff\u0300\u0301",
    )
)
_DASHES = dict.fromkeys(map(ord, "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212_"), " ")
# Latin letters that look Cyrillic; more of the capitals do ("H", not "h").
_ALIKE = str.maketrans("aceiopxykABCEHIKMOPTXY", "асеіорхукавсенікмортху")
_CYRILLIC = re.compile("[\u0400-\u04ff]")

_LETTERS = " 0123456789abcdefghijklmnopqrstuvwxyzабвгґдеєёжзиіїйклмнопрстуфхцчшщъыьэюя"
_CODES = {c: chr(97 + i // 26) + chr(97 + i % 26) for i, c in enumerate(_LETTERS)}


def _plain(text: str) -> str:
    words = unicodedata.normalize("NFC", text).translate(_DROP).translate(_DASHES).split()
    return " ".join(w.translate(_ALIKE) if _CYRILLIC.search(w) else w for w in words).casefold()


def fold_name(text: str) -> str:
    """The form names are compared in: no case, no apostrophes, a hyphen is a space, «ґ» is
    «г»."""
    return _plain(text).replace("ґ", "г")


def finder(q: str) -> Callable[..., bool]:
    """``found(*texts)`` for the search of a list: every word of ``q`` is part of one of the
    texts, in any case and with any apostrophe. An empty search finds everything; one of
    signs only, nothing."""
    terms = fold_name(q).split()

    def found(*texts: str | None) -> bool:
        if not terms:
            return not q.strip()
        hay = fold_name(" ".join(t for t in texts if t))
        return all(term in hay for term in terms)

    return found


def sort_key(text: str) -> str:
    """A key of ASCII letters whose order is the order of the alphabet (Latin letters stand
    before the Ukrainian ones). A sign outside both goes last."""
    out = []
    for c in _plain(text):
        code = _CODES.get(c)
        if code is None:  # "š": as "s"
            code = _CODES.get(unicodedata.normalize("NFKD", c)[:1], "zz")
        out.append(code)
    return "".join(out)
