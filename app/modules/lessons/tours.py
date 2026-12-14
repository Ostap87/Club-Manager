"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep
from app.modules.lessons.service import LESSON

TOURS = (
    Tour(
        key="lessons.library",
        path="/lessons",
        title_key="lessons.tour.title",
        permission=f"{LESSON}.read",
        steps=(
            TourStep("lessons.tour.list.title", "lessons.tour.list.text", "lessons-list"),
            TourStep("lessons.tour.add.title", "lessons.tour.add.text", "lessons-add"),
            TourStep("lessons.tour.bulk.title", "lessons.tour.bulk.text", "lessons-bulk"),
            TourStep(
                "lessons.tour.sections.title", "lessons.tour.sections.text", "lessons-sections"
            ),
        ),
    ),
)
