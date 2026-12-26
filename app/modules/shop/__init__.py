"""Shop module: a catalogue of gear and club merchandise, how many of each size are left,
and the order requests: who asked for what, how far the order got."""

from pathlib import Path

from app.core.attention import ATTENTION_EXTENSION_POINT
from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.jobs import JOB_EXTENSION_POINT, ScheduledJob
from app.core.modules.registry import BodyLimit, HomeFact, ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.core.retention import KEEP_EXTENSION_POINT
from app.core.web.release import APIRouter
from app.modules.athletes.extensions import TIMELINE, TimelineProvider
from app.modules.shop import history
from app.modules.shop.attention import SOURCES as ATTENTION
from app.modules.shop.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.shop.basket_router import api as basket_api
from app.modules.shop.basket_router import web as basket_web
from app.modules.shop.cabinet_router import api as cabinet_api
from app.modules.shop.cabinet_router import web as cabinet_web
from app.modules.shop.import_router import api as import_api
from app.modules.shop.import_router import web as import_web
from app.modules.shop.importer import MAX_CSV_BYTES
from app.modules.shop.photos import MB, ZIP_MAX_BYTES
from app.modules.shop.retention import KEEP
from app.modules.shop.router import api, web
from app.modules.shop.seed import seed
from app.modules.shop.service import ITEM, ORDER, new_orders
from app.modules.shop.staging import cleanup_job
from app.modules.shop.stock_router import api as stock_api
from app.modules.shop.stock_router import web as stock_web
from app.modules.shop.tours import TOURS

api_router = APIRouter()
api_router.include_router(api)
api_router.include_router(import_api)
api_router.include_router(stock_api)
api_router.include_router(basket_api)
api_router.include_router(cabinet_api)
web_router = APIRouter()
web_router.include_router(web)
web_router.include_router(import_web)
web_router.include_router(stock_web)
web_router.include_router(basket_web)
web_router.include_router(cabinet_web)

# The table and the archive of photos of one import.
_IMPORT_MB = (MAX_CSV_BYTES + ZIP_MAX_BYTES) / MB

module = ModuleSpec(
    name="shop",
    label_key="module.shop",
    package_dir=Path(__file__).parent,
    body_limits=(
        BodyLimit("/shop/import", lambda _settings: _IMPORT_MB),
        BodyLimit("/api/v1/shop/import", lambda _settings: _IMPORT_MB),
        # Several photos of a phone in one form.
        BodyLimit("/shop/items/{item_id}/photos", lambda settings: 2 * settings.max_upload_mb),
    ),
    tours=list(TOURS),
    resources=[
        Resource(ITEM, "perm.shop.item", "shop", supports_propose=False),
        Resource(ORDER, "perm.shop.order", "shop", supports_propose=False),
    ],
    nav=[
        NavItem(
            "nav.shop",
            "/shop",
            "package",
            permission=f"{ITEM}.read",
            order=60,
            group="club",
        ),
        NavItem(
            "nav.my_shop",
            "/my/shop",
            "package",
            order=7,
            group="club",
            hideable=False,
            section=False,
            roles=("athlete",),
            paths=("/api/v1/my/shop",),
        ),
    ],
    home_facts=[
        HomeFact(
            "shop_new_orders",
            "shop.home.new_orders",
            href="/shop/orders?status=new",
            count=new_orders,
            permission=f"{ORDER}.read",
            icon="package",
            order=60,
        )
    ],
    api_router=api_router,
    web_router=web_router,
    models="app.modules.shop.models",
    depends_on=["athletes", "portal"],
    seed=seed,
    extensions={
        TIMELINE: [
            TimelineProvider(ORDER, history.orders, "shop"),
            TimelineProvider(ORDER, history.money, "payment", money=True),
        ],
        AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES,
        KEEP_EXTENSION_POINT: KEEP,
        ATTENTION_EXTENSION_POINT: ATTENTION,
        JOB_EXTENSION_POINT: [
            ScheduledJob(
                "shop.import_cleanup",
                cleanup_job,
                {"minute": "*/30"},
                description="Remove photo archives of catalogue imports left for over two hours",
            )
        ],
    },
    audiences=("coach", "athlete"),
)
