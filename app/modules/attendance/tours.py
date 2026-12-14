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
                "attendance-pick",
            ),
            TourStep(
                "attendance.tour.sheet.title", "attendance.tour.sheet.text", "attendance-sheet"
            ),
            # Only for those who may save: a reader has no button to point at.
            TourStep("attendance.tour.save.title", "attendance.tour.save.text", "attendance-save"),
            TourStep(
                "attendance.tour.history.title",
                "attendance.tour.history.text",
                "attendance-history",
            ),
        ),
    ),
)
