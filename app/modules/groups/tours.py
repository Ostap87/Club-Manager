"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep
from app.modules.groups.service import GROUP

TOURS = (
    Tour(
        key="groups.schedule",
        path="/schedule",
        title_key="groups.tour.title",
        permission=f"{GROUP}.read",
        steps=(
            TourStep("groups.tour.tabs.title", "groups.tour.tabs.text", "schedule-tabs"),
            TourStep("groups.tour.new.title", "groups.tour.new.text", "groups-tab"),
            TourStep("groups.tour.week.title", "groups.tour.week.text", "schedule-week"),
        ),
    ),
)
