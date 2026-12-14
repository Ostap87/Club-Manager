"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep
from app.modules.attendance.service import ATTENDANCE

TOURS = (
    Tour(
        key="attendance.mark",
        path="/attendance",
        title_key="attendance.tour.title",
        permission=f"{ATTENDANCE}.read",
        steps=(
            TourStep(
                "attendance.tour.pick.title",
                "attendance.tour.pick.text",
                'form[method="get"][action="/attendance"]',
            ),
            TourStep("attendance.tour.sheet.title", "attendance.tour.sheet.text", "#att-sheet"),
            TourStep(
                "attendance.tour.history.title",
                "attendance.tour.history.text",
                'a[href="/attendance/sessions"]',
            ),
        ),
    ),
)
