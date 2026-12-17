"""The club's mark at the top left of every page: an uploaded logo or the standard mark.

``brand_for`` describes the mark of the club of the installation (the tenant, never a
member club). With an uploaded logo (``Club.settings["logo"] = {"key", "plate", "v"}``, a
PNG kept by ``app.core.storage`` under ``<club_id>/branding/``) ``logo_url`` is
``/branding/logo?v=...`` and ``plate`` says which plate it stands on, the same in both
themes. Without one the standard mark is drawn in HTML and CSS: ``letters`` are the first
characters of the first one or two meaningful words of the name, upper case, and
``color`` is one of ten fixed colour families chosen by a hash of the name, so it never
changes between restarts. With nobody signed in the brand is that of the only club when
the installation has exactly one; otherwise there is none and the page shows the
program's own mark and name: a page without a session tells nothing about any club of an
installation with several.

The upload, the removal and the picture itself are in ``app/core/web/branding.py``; the
picture is fitted by ``app.core.storage.images.logo``. The design is section 2.5 of
``docs/development/design/shell-and-home.md``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Club

Plate = Literal["light", "dark"]
PLATES: tuple[Plate, ...] = ("light", "dark")

# Where a logo is kept in ``Club.settings`` and in the storage (``new_key(club, AREA, "png")``).
SETTINGS_KEY = "logo"
AREA = "branding"
LOGO_PATH = "/branding/logo"

# The colour families of the standard mark (the -700 shade carries white letters at
# 4.5:1 or more; tests/api/test_branding.py measures it). The order is fixed: changing it
# would change the colour of every club.
COLORS = ("blue", "indigo", "violet", "fuchsia", "pink", "rose", "orange", "emerald", "teal", "sky")

# Words that say "a club" rather than which one; compared case-insensitively. The
# Ukrainian ones ("club", "sports", "sports club", "SC", "NGO") are written as escapes:
# Python code carries no Cyrillic, the texts live in the locale catalogs.
_GENERIC_WORDS = frozenset(
    {
        "\u043a\u043b\u0443\u0431",
        "\u0441\u043f\u043e\u0440\u0442\u0438\u0432\u043d\u0438\u0439",
        "\u0441\u043f\u043e\u0440\u0442\u043a\u043b\u0443\u0431",
        "\u0441\u043a",
        "\u0433\u043e",
        "club",
        "sport",
        "sports",
        "sc",
    }
)
# Apostrophes, typographic ones included: dropped, so a word with one stays one word.
_APOSTROPHES = "'\u2019\u02bc\u2018`"


@dataclass(frozen=True)
class Brand:
    """What ``club_mark`` draws; the template context has it as ``brand``."""

    name: str
    logo_url: str | None = None  # None: the standard mark
    plate: Plate = "light"  # the plate under an uploaded logo
    letters: str = ""  # of the standard mark
    color: str = ""  # colour family of the standard mark ("indigo")


def letters(name: str) -> str:
    """The letters of the standard mark: the first character of the first one or two
    meaningful words of ``name``, upper case ("SC Garda" -> "G", "Gracie Barra Kyiv" ->
    "GB"). When every word is generic ("Sports club") the words are kept as they are; the
    examples of the design, in Ukrainian, are in tests/api/test_branding.py."""
    text = "".join(c for c in name if c not in _APOSTROPHES)
    words = "".join(c if c.isalnum() else " " for c in text).split()
    meaningful = [w for w in words if w.casefold() not in _GENERIC_WORDS] or words
    if not meaningful:
        return name.strip()[:1].upper()
    return "".join(w[0] for w in meaningful[:2]).upper()


def color(name: str) -> str:
    """The colour family of the standard mark: the same name always gets the same one."""
    digest = hashlib.sha256(name.strip().casefold().encode("utf-8")).digest()
    return COLORS[int.from_bytes(digest[:4], "big") % len(COLORS)]


def stored_logo(club: Club) -> dict[str, Any] | None:
    """``{"key", "plate", "v"}`` of the club's uploaded logo, or None."""
    value = (club.settings or {}).get(SETTINGS_KEY)
    if isinstance(value, dict) and isinstance(value.get("key"), str) and value["key"]:
        return value
    return None


def only_club(db: Session) -> Club | None:
    """The club of an installation that has exactly one; None with none or several."""
    clubs = db.scalars(select(Club).order_by(Club.id).limit(2)).all()
    return clubs[0] if len(clubs) == 1 else None


def describe(club: Club) -> Brand:
    """The mark of ``club``: its uploaded logo, or the standard mark."""
    name = club.name.strip()
    found = stored_logo(club)
    if found is not None:
        plate: Plate = "dark" if found.get("plate") == "dark" else "light"
        return Brand(name=name, logo_url=f"{LOGO_PATH}?v={found.get('v', '')}", plate=plate)
    return Brand(name=name, letters=letters(name), color=color(name))


def brand_for(db: Session, club: Club | None) -> Brand | None:
    """The mark of ``club`` (the club of the signed-in user). ``None`` for ``club`` means
    that nobody is signed in: the answer is then the installation's only club, or None
    when the program's own mark is to be shown."""
    if club is None:
        club = only_club(db)
    return describe(club) if club is not None else None
