"""What the shop tells in the athlete's history (``athlete.timeline``): what was ordered and
how far it got; and, of the money, the payments. Two providers, since a minor whose parents
pay is shown no sums."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.money import fmt_money
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import TimelineEntry, day_of, in_cabinet
from app.modules.athletes.models import Athlete
from app.modules.shop.cabinet import CabinetShop
from app.modules.shop.models import ShopOrder
from app.modules.shop.service import ITEM


def _orders(session: Session, ctx: ClubContext, athlete: Athlete) -> list[ShopOrder]:
    """In the cabinet only the orders its account reads on «Магазин»; the staff needs the
    right to the catalogue too, as on the page of the orders."""
    if in_cabinet(ctx):
        return CabinetShop(session, ctx).of_athlete(athlete)
    if not PermissionService(session, ctx.actor).can_read(ITEM):
        return []
    return list(
        session.scalars(
            select(ShopOrder)
            .where(
                ShopOrder.club_id == ctx.club_id,
                ShopOrder.athlete_id == athlete.id,
                ShopOrder.deleted_at.is_(None),
            )
            .order_by(ShopOrder.created_at.desc(), ShopOrder.id.desc())
        )
    )


def _href(ctx: ClubContext) -> str | None:
    return "/my/shop/orders" if in_cabinet(ctx) else None


def _what(o: ShopOrder, t: Translator) -> str:
    name = f"«{o.item_name}»"
    if o.size:
        name = t.gettext("shop.history.size", item=name, size=o.size)
    return t.gettext("shop.history.pieces", item=name, n=o.quantity) if o.quantity > 1 else name


def orders(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    """A line per thing on the day it was asked for. The day it was handed over is not kept
    anywhere, so how far it got is a note, not a line with a day of its own."""
    return [
        TimelineEntry(
            day_of(ctx, o.created_at),
            "order",
            t.gettext("shop.history.ordered", item=_what(o, t)),
            t.gettext(f"shop.status.{o.status}"),
            href=_href(ctx),
        )
        for o in _orders(session, ctx, athlete)
    ]


def money(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    out = []
    for o in _orders(session, ctx, athlete):
        # Of a cancelled order the money went back, as in the income (``shop/payment.py``).
        if not o.paid or o.paid_on is None or o.status == "cancelled":
            continue
        text = (
            t.gettext("shop.history.paid", sum=fmt_money(o.total, o.currency))
            if o.total is not None
            else t.gettext("shop.history.paid_unpriced")
        )
        if o.paid_method:
            text += ", " + t.gettext(f"shop.method.{o.paid_method}").lower()
        about = t.gettext("shop.history.for", item=_what(o, t))
        out.append(TimelineEntry(o.paid_on, "payment", text, about, href=_href(ctx)))
    return out
