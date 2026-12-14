"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep
from app.modules.athletes.service import CORE

TOURS = (
    Tour(
        key="athletes.list",
        path="/athletes",
        title_key="athletes.tour.title",
        permission=f"{CORE}.read",
        steps=(
            TourStep(
                "athletes.tour.add.title", "athletes.tour.add.text", 'a[href="/athletes/new"]'
            ),
            TourStep(
                "athletes.tour.import.title",
                "athletes.tour.import.text",
                'a[href="/athletes/import"]',
            ),
            TourStep("athletes.tour.find.title", "athletes.tour.find.text", "#q"),
            TourStep("athletes.tour.open.title", "athletes.tour.open.text", "#results"),
        ),
    ),
)
