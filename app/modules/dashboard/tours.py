"""Guided tours of the module's pages (see app.core.tours)."""

from app.core.modules.registry import Tour, TourStep

_START = TourStep("dashboard.tour.start.title", "dashboard.tour.start.text")
_MENU = TourStep("dashboard.tour.menu.title", "dashboard.tour.menu.text", ".sidebar nav")
_SEARCH = TourStep(
    "dashboard.tour.search.title", "dashboard.tour.search.text", "[data-quick-search-open]"
)
_ACTIONS = TourStep(
    "dashboard.tour.actions.title", "dashboard.tour.actions.text", "[data-home-actions]"
)
_FACTS = TourStep("dashboard.tour.facts.title", "dashboard.tour.facts.text", "[data-home-facts]")
_BLOCKS = TourStep(
    "dashboard.tour.blocks.title", "dashboard.tour.blocks.text", "[data-dashboard-customize]"
)
_HELP = TourStep("dashboard.tour.help.title", "dashboard.tour.help.text", "[data-help-open]")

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
            TourStep(
                "dashboard.tour.gear.title", "dashboard.tour.gear.text", "[data-settings-gear]"
            ),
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
                'a[href="/account/password"]',
            ),
            _HELP,
        ),
    ),
)
