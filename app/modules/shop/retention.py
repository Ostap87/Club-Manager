"""Who has an order that is not finished or not paid stays past the card's period
(``app.core.retention``)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.retention import RetentionKeep
from app.modules.shop.models import ShopOrder


def with_orders(session: Session, club_id: str, ids: Sequence[str]) -> Sequence[str]:
    return session.scalars(
        select(ShopOrder.athlete_id)
        .where(
            ShopOrder.club_id == club_id,
            ShopOrder.deleted_at.is_(None),
            ShopOrder.athlete_id.in_(ids),
            or_(
                ShopOrder.status.not_in(("issued", "cancelled")),
                and_(ShopOrder.status == "issued", ShopOrder.paid.is_(False)),
            ),
        )
        .distinct()
    ).all()


KEEP = [RetentionKeep("shop.retention.keep", with_orders)]
