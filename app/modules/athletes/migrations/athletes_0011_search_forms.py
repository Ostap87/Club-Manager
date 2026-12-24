"""names are looked for and sorted in one form

``search_text`` leaves out apostrophes, takes a hyphen for a space, «ґ» for «г» and a
Latin letter inside a Ukrainian word for the Cyrillic one it looks like; ``sort_name``
becomes a key of Latin letters whose order is the order of the Ukrainian alphabet in any
database. Both are derived from the names: nothing is lost, and the downgrade derives the
former values again.

Revision ID: athletes_0011
Revises: athletes_0010
Create Date: 2026-12-24 12:00:00
"""

import re
import unicodedata
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "athletes_0011"
down_revision: str | Sequence[str] | None = "athletes_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As app/core/names.py had it when this migration was written.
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


def _join(*parts: str | None) -> str:
    return " ".join(p or "" for p in parts)


def _old(text: str) -> str:
    return " ".join(text.casefold().split())


def _plain(text: str) -> str:
    words = unicodedata.normalize("NFC", text).translate(_DROP).translate(_DASHES).split()
    return " ".join(w.translate(_ALIKE) if _CYRILLIC.search(w) else w for w in words).casefold()


def _fold(text: str) -> str:
    return _plain(text).replace("ґ", "г")


def _key(text: str) -> str:
    return "".join(
        _CODES.get(c) or _CODES.get(unicodedata.normalize("NFKD", c)[:1], "zz")
        for c in _plain(text)
    )


def _rebuild(search: Callable[[str], str], sort: Callable[[str], str]) -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, last_name, first_name, patronymic, nickname FROM athlete")
    ).all()
    values = [
        {
            "id": r.id,
            "t": search(_join(r.last_name, r.first_name, r.patronymic, r.nickname))[:800],
            "s": sort(_join(r.last_name, r.first_name, r.patronymic))[:300],
        }
        for r in rows
    ]
    if values:
        bind.execute(
            sa.text("UPDATE athlete SET search_text = :t, sort_name = :s WHERE id = :id"), values
        )


def upgrade() -> None:
    _rebuild(_fold, _key)


def downgrade() -> None:
    _rebuild(_old, _old)
