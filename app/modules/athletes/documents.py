"""The document tiles of the athlete profile (consent, identity document, medical...).

Stub of the foundation task: no tiles yet; ``athletes/_documents.html`` still renders the
consent and identity cards. Task P2 builds the tiles.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.modules.athletes.models import Athlete
    from app.modules.athletes.views import AthleteView


def tiles(athlete: Athlete, view: AthleteView, pending: Sequence[Any], today: date) -> list[Any]:
    """The document tiles of the athlete, in display order."""
    return []
