"""Extension points owned by the competitions module.

``tournament.section``: other modules add a card to the tournament page (for example the
teams travelling to it) without competitions knowing about them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext

if TYPE_CHECKING:
    from app.modules.competitions.models import Tournament

TOURNAMENT_SECTION = "tournament.section"


@dataclass(frozen=True)
class TournamentSection:
    key: str
    label_key: str
    template: str
    context: Callable[[Session, ClubContext, Tournament], dict[str, Any]]
    resource: str  # read permission needed to see the section
    icon: str = "info"
    order: int = 100
