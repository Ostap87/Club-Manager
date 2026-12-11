"""Extension points owned by the athletes module.

``athlete.profile_section``: other modules (regalia, results, attendance, documents...)
contribute a section to the one-page athlete profile without the athletes module
knowing about them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext

if TYPE_CHECKING:
    from app.modules.athletes.models import Athlete

PROFILE_SECTION = "athlete.profile_section"


@dataclass(frozen=True)
class ProfileSection:
    key: str
    label_key: str
    template: str
    context: Callable[[Session, ClubContext, Athlete], dict[str, Any]]
    resource: str  # read permission needed to see the section
    icon: str = "info"
    order: int = 100
    wide: bool = False  # span the full content width
