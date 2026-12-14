"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep

TOURS = (
    Tour(
        key="tournaments.list",
        path="/tournaments",
        title_key="competitions.tour.title",
        permission="tournament.read",
        steps=(
            TourStep(
                "competitions.tour.add.title", "competitions.tour.add.text", 'a[href="#new-t"]'
            ),
            TourStep(
                "competitions.tour.list.title",
                "competitions.tour.list.text",
                'section[aria-labelledby="up-h"]',
            ),
        ),
    ),
)
