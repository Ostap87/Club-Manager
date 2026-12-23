"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep
from app.modules.attendance.service import ATTENDANCE

# The marking sheet: here and on the page "Today".
SHEET_STEPS = (
    TourStep("attendance.tour.sheet.title", "attendance.tour.sheet.text", "attendance-sheet"),
    # Only for those who may mark: a reader has no such button.
    TourStep("attendance.tour.rest.title", "attendance.tour.rest.text", "attendance-rest"),
)

TOURS = (
    Tour(
        key="attendance.mark",
        path="/attendance/day",
        title_key="attendance.tour.title",
        permission=f"{ATTENDANCE}.read",
        steps=(
            TourStep(
                "attendance.tour.history.title",
                "attendance.tour.history.text",
                "attendance-tabs",
            ),
            TourStep(
                "attendance.tour.pick.title",
                "attendance.tour.pick.text",
                "attendance-pick",
            ),
        ),
    ),
    Tour(
        key="attendance.sheet",
        path="/attendance",
        title_key="attendance.tour.sheet.title",
        permission=f"{ATTENDANCE}.read",
        steps=SHEET_STEPS,
    ),
)
