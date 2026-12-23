"""Athletes linked to the same cabinet account are one family (``athlete.family_links``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.portal.models import PortalLink


def links(session: Session, club_id: str) -> list[tuple[str, str]]:
    """``(athlete id, account id)`` of the links in force."""
    rows = session.execute(
        select(PortalLink.athlete_id, PortalLink.user_id).where(
            PortalLink.club_id == club_id,
            PortalLink.ended_at.is_(None),
            PortalLink.deleted_at.is_(None),
        )
    )
    return [(athlete_id, user_id) for athlete_id, user_id in rows]
