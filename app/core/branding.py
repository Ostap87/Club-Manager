"""The club's mark at the top left of every page: an uploaded logo or the standard mark.

Stage 2, task C fills this module. The final behaviour: ``brand_for`` describes the mark
of the club of the installation (the tenant, never a member club). With an uploaded logo
(``Club.settings["logo"] = {"key", "plate", "v"}``, a PNG kept by ``app.core.storage``)
``logo_url`` is ``/branding/logo?v=...`` and ``plate`` says which plate it stands on, the
same in both themes. Without one the standard mark is drawn in HTML and CSS: ``letters``
are the first characters of the first one or two meaningful words of the name, upper
case, and ``color`` is one of ten fixed colour families chosen by a hash of the name, so
it never changes between restarts. With nobody signed in the brand is that of the only
club when the installation has exactly one; otherwise there is none and the page shows
the program's own mark and name.

Until task C: the name of the signed-in user's club and nothing else, and the macros of
``core/partials/_brand.html`` draw today's shield.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from app.core.models import Club

Plate = Literal["light", "dark"]


@dataclass(frozen=True)
class Brand:
    """What ``club_mark`` draws; the template context has it as ``brand``."""

    name: str
    logo_url: str | None = None  # None: the standard mark
    plate: Plate = "light"  # the plate under an uploaded logo
    letters: str = ""  # of the standard mark
    color: str = ""  # colour family of the standard mark ("indigo")


def brand_for(db: Session, club: Club | None) -> Brand | None:
    """The mark of ``club`` (the club of the signed-in user). ``None`` for ``club`` means
    that nobody is signed in: the answer is then the installation's only club, or None
    when the program's own mark is to be shown."""
    if club is None:
        return None
    return Brand(name=club.name)
