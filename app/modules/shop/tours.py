"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep
from app.modules.shop.service import ITEM

TOURS = (
    Tour(
        key="shop.catalogue",
        path="/shop",
        title_key="shop.tour.title",
        permission=f"{ITEM}.read",
        steps=(
            TourStep("shop.tour.items.title", "shop.tour.items.text", "shop-items"),
            TourStep("shop.tour.add.title", "shop.tour.add.text", "shop-add"),
            TourStep("shop.tour.tabs.title", "shop.tour.tabs.text", "shop-tabs"),
        ),
    ),
)
