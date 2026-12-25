"""Athletes module: roster, profile, disciplines, weight history, change requests."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.invitations.service import INVITE_OPTION
from app.core.modules.registry import (
    AdminTab,
    BodyLimit,
    DashboardWidget,
    HomeAction,
    HomeFact,
    ModuleSpec,
    NavItem,
    UiElement,
)
from app.core.rbac.permissions import Resource
from app.core.retention import RETENTION_EXTENSION_POINT
from app.core.search import SEARCH_EXTENSION_POINT
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes import widgets
from app.modules.athletes.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.athletes.basket import api as api_basket
from app.modules.athletes.basket import web as web_basket
from app.modules.athletes.bulk import BulkChangeHandler
from app.modules.athletes.bulk_routes import api as api_bulk
from app.modules.athletes.bulk_routes import web as web_bulk
from app.modules.athletes.bulk_status import StatusAction
from app.modules.athletes.contact_routes import api as api_contact
from app.modules.athletes.contact_routes import web as web_contact
from app.modules.athletes.exchange import HANDLERS as EXCHANGE_HANDLERS
from app.modules.athletes.extensions import BULK_ACTIONS, FLAGS, FlagProvider
from app.modules.athletes.handlers import AthleteChangeHandler, WeightChangeHandler
from app.modules.athletes.import_router import api as api_import
from app.modules.athletes.import_router import web as web_import
from app.modules.athletes.invite import MEMBER_CLUBS
from app.modules.athletes.list_routes import web as web_list
from app.modules.athletes.profile_routes import web as web_profile
from app.modules.athletes.queries import (
    UI_CLUB_TABS,
    UI_FILTER_FIELDS,
    UI_FILTERS,
    UI_LIST_FILTERS,
)
from app.modules.athletes.quick_routes import web as web_quick
from app.modules.athletes.reports import DATASET
from app.modules.athletes.reports import KINDS as REPORT_KINDS
from app.modules.athletes.retention import KINDS as RETENTION_KINDS
from app.modules.athletes.router import api, api_disciplines, api_member_clubs, web
from app.modules.athletes.search import SEARCH
from app.modules.athletes.seed import seed
from app.modules.athletes.service import CONTACTS, CORE, DOCUMENTS, IDENTITY, NOTES, WEIGHT
from app.modules.athletes.sharing import SHARE
from app.modules.athletes.sharing_router import api as api_sharing
from app.modules.athletes.sharing_router import web as web_sharing
from app.modules.athletes.sheet import web as web_sheet
from app.modules.athletes.tours import TOURS
from app.modules.athletes.trash import KINDS as TRASH_KINDS

api_router = APIRouter()
api_router.include_router(api_import)  # before /athletes/{id}
api_router.include_router(api_basket)  # before /athletes/{id}: owns /athletes/selection
api_router.include_router(api_bulk)  # before /athletes/{id}: owns /athletes/bulk
api_router.include_router(api)
api_router.include_router(api_disciplines)
api_router.include_router(api_member_clubs)
api_router.include_router(api_sharing)
api_router.include_router(api_contact)
web_router = APIRouter()
web_router.include_router(web_sharing)
web_router.include_router(web_import)  # before /athletes/{id}: owns /athletes/import
web_router.include_router(web_sheet)  # before /athletes/{id}: owns /athletes/sheets
web_router.include_router(web_basket)  # before /athletes/{id}: owns /athletes/csv
web_router.include_router(web_bulk)  # before /athletes/{id}: owns /athletes/bulk
web_router.include_router(web_list)  # before /athletes/{id}: owns /athletes/export.csv
web_router.include_router(web)  # before /athletes/{id}: owns /athletes/new
web_router.include_router(web_profile)
web_router.include_router(web_contact)
web_router.include_router(web_quick)

module = ModuleSpec(
    tours=list(TOURS),
    name="athletes",
    # The form of an athlete sends two files at once: the photo and the consent.
    body_limits=(
        BodyLimit("/athletes/new", lambda settings: 2 * settings.max_upload_mb),
        BodyLimit("/athletes/{athlete_id}/edit", lambda settings: 2 * settings.max_upload_mb),
    ),
    label_key="module.athletes",
    package_dir=Path(__file__).parent,
    resources=[
        Resource(CORE, "perm.athlete.core", "athletes", exportable=True),
        Resource(CONTACTS, "perm.athlete.contacts", "athletes"),
        Resource(WEIGHT, "perm.athlete.weight", "athletes"),
        Resource(NOTES, "perm.athlete.notes", "athletes"),
        Resource(DOCUMENTS, "perm.athlete.documents", "athletes"),
        Resource(IDENTITY, "perm.athlete.identity", "athletes"),
        Resource(
            SHARE,
            "perm.athlete.share",
            "athletes",
            supports_propose=False,
            level_labels=(
                ("read", "athletes.sharing.level.read"),
                ("write", "athletes.sharing.level.write"),
            ),
        ),
    ],
    nav=[
        NavItem(
            "nav.athletes",
            "/athletes",
            "users",
            permission=f"{CORE}.read",
            order=10,
            group="athletes",
            child_label_key="nav.athletes.list",
            # Other sections show athlete photos (attendance, memberships, teams...).
            allow=(r"/athletes/[^/]+/photo",),
        ),
        NavItem(
            "nav.sharing",
            "/sharing",
            "share",
            permission=f"{SHARE}.read",
            order=85,
            group="data",
            paths=("/api/v1/athlete-shares",),
        ),
    ],
    widgets=[
        DashboardWidget(
            key="athletes_roster",
            default_on=False,
            label_key="athletes.widget.roster",
            template="athletes/_widget_roster.html",
            context=widgets.roster,
            permission=f"{CORE}.read",
            order=10,
        ),
        DashboardWidget(
            key="athletes_attention",
            label_key="athletes.widget.attention",
            template="athletes/_widget_attention.html",
            context=widgets.attention,
            permission=f"{CORE}.read",
            order=20,
        ),
    ],
    home_actions=[
        HomeAction("athletes.home.new", "/athletes/new", "user-plus", f"{CORE}.create", order=20)
    ],
    home_facts=[
        HomeFact(
            "birthdays",
            "athletes.home.birthdays",
            items=widgets.birthdays_today,
            permission=f"{CORE}.read",
            icon="cake",
            tone="success",
            order=30,
        )
    ],
    admin_tabs=[
        AdminTab(
            "member_clubs",
            "athletes.clubs.title",
            "/admin/member-clubs",
            "shield",
            45,
            lead_key="athletes.clubs.hint",
            affects=("coaches",),
            affects_note_key="athletes.clubs.affects_note",
            rare=True,
        ),
        AdminTab(
            "disciplines",
            "athletes.disciplines.title",
            "/admin/disciplines",
            "tag",
            50,
            lead_key="athletes.disciplines.hint",
            affects=("all",),
            affects_note_key="athletes.disciplines.affects_note",
            rare=True,
        ),
        AdminTab(
            "age_groups",
            "athletes.age_groups.title",
            "/admin/age-groups",
            "cake",
            51,
            lead_key="athletes.age_groups.hint",
            affects=("admins", "coaches"),
            affects_note_key="athletes.age_groups.affects_note",
            rare=True,
        ),
    ],
    ui_elements=[
        UiElement(UI_CLUB_TABS, "athletes.ui.club_tabs"),
        UiElement(UI_FILTERS, "athletes.ui.filters"),
        *(
            UiElement(UI_FILTER_FIELDS[name], label, parent=UI_FILTERS)
            for name, label in (
                ("disciplines", "athletes.field.disciplines"),
                ("attire", "athletes.filter.attire"),
                ("age_groups", "athletes.filter.age_group"),
                ("minor", "athletes.filter.minor"),
                ("statuses", "athletes.field.status"),
                ("weight", "athletes.filter.weight"),
                ("consent_missing", "athletes.consent_missing"),
            )
        ),
        *(
            UiElement(UI_LIST_FILTERS[key], label, parent=UI_FILTERS)
            for key, label in (
                ("years", "athletes.filter.years"),
                ("born", "athletes.field.birth_date"),
                ("birthday", "athletes.filter.birthday"),
                ("sex", "athletes.field.sex"),
            )
        ),
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.athletes.models",
    seed=seed,
    extensions={
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        TRASH_EXTENSION_POINT: TRASH_KINDS,
        RETENTION_EXTENSION_POINT: RETENTION_KINDS,
        "change.handler": [AthleteChangeHandler(), WeightChangeHandler(), BulkChangeHandler()],
        BULK_ACTIONS: [StatusAction()],
        "report.dataset": [DATASET],
        "report.kind": REPORT_KINDS,
        "exchange.field_handler": EXCHANGE_HANDLERS,
        INVITE_OPTION: [MEMBER_CLUBS],
        SEARCH_EXTENSION_POINT: SEARCH,
        FLAGS: [FlagProvider(CORE, widgets.birthday_flags, today_only=True)],
    },
    audiences=(),
    toggleable=False,  # a base function: the club is a list of its athletes
)
