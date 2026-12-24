"""The filters of the catalogue (the staff's and the cabinet's) and of the orders."""

from __future__ import annotations

from collections.abc import Iterable

from starlette.requests import Request

from app.core.filters import QUICK, Field, FilterBar, Option, Params, multi_params
from app.core.i18n import Translator
from app.modules.shop.service import AVAILABILITY, CATEGORIES


def _params(request: Request) -> Params:
    return multi_params(request.query_params.multi_items())


def catalogue_bar(
    request: Request,
    t: Translator,
    key: str,
    base: str,
    categories: Iterable[str],
    *,
    manages: bool = False,
) -> FilterBar:
    """``categories``: those that have something; one the address names stays offered, so
    the page can say that it is empty. ``manages``: the items taken off sale too."""
    params = _params(request)
    asked = {c for c in params.get("category", ()) if c in CATEGORIES}
    offered = {*categories, *asked}
    fields = []
    if len(offered) > 1 or asked:
        options = tuple(
            Option(c, t.gettext(f"shop.category.{c}")) for c in CATEGORIES if c in offered
        )
        fields.append(Field("category", t.gettext("shop.field.category"), "choice", options, QUICK))
    options = tuple(Option(a, t.gettext(f"shop.availability.{a}")) for a in AVAILABILITY)
    fields.append(
        Field("availability", t.gettext("shop.field.availability"), "choice", options, QUICK)
    )
    if manages:
        shown = Option("all", t.gettext("shop.filter.show_all"))
        fields.append(
            Field(
                "show",
                t.gettext("shop.filter.show"),
                "choice",
                (shown,),
                QUICK,
                chip="{value}",
                everything=t.gettext("shop.filter.on_sale"),
            )
        )
    return FilterBar(key, base, fields, params, t, t.gettext("shop.filter.search"))


def orders_bar(request: Request, t: Translator, status: str) -> FilterBar:
    """The status is the tab."""
    paid = (
        Option("yes", t.gettext("shop.orders.paid")),
        Option("no", t.gettext("shop.orders.unpaid")),
    )
    fields = [
        Field("paid", t.gettext("shop.filter.payment"), "choice", paid, QUICK, chip="{value}"),
        Field("ordered", t.gettext("shop.filter.ordered"), "dates"),
    ]
    text = t.gettext("shop.orders.search")
    keep = [("status", status)]
    return FilterBar("orders", "/shop/orders", fields, _params(request), t, text, keep)
