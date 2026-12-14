"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep

_START = TourStep("dashboard.tour.start.title", "dashboard.tour.start.text")
_MENU = TourStep("dashboard.tour.menu.title", "dashboard.tour.menu.text", "menu")
_SEARCH = TourStep("dashboard.tour.search.title", "dashboard.tour.search.text", "search")
_ACTIONS = TourStep("dashboard.tour.actions.title", "dashboard.tour.actions.text", "home-actions")
_FACTS = TourStep("dashboard.tour.facts.title", "dashboard.tour.facts.text", "home-facts")
_BLOCKS = TourStep("dashboard.tour.blocks.title", "dashboard.tour.blocks.text", "home-customize")
_HELP = TourStep("dashboard.tour.help.title", "dashboard.tour.help.text", "help")

TOURS = (
    # The same walk through the home page with what each role has on it.
    Tour(
        key="home.admin",
        path="/",
        title_key="dashboard.tour.title",
        roles=("admin",),
        steps=(
            _START,
            _MENU,
            _SEARCH,
            _ACTIONS,
            _FACTS,
            _BLOCKS,
            TourStep("dashboard.tour.gear.title", "dashboard.tour.gear.text", "settings"),
            _HELP,
        ),
    ),
    Tour(
        key="home.coach",
        path="/",
        title_key="dashboard.tour.title",
        roles=("coach",),
        steps=(
            TourStep("dashboard.tour.start.title", "dashboard.tour.start_coach.text"),
            _MENU,
            _SEARCH,
            _ACTIONS,
            _FACTS,
            _BLOCKS,
            TourStep(
                "dashboard.tour.account.title",
                "dashboard.tour.account.text",
                "account",
            ),
            _HELP,
        ),
    ),
)
