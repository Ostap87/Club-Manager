"""Club page ("About the club"): what the club is, its history and how to reach it
(address, phones, e-mail, site, Telegram, Viber, Instagram...) plus the people to contact.
Every signed-in user of the club reads it; administrators edit it."""

from pathlib import Path

from app.core.audit.labels import AUDIT_ENTITY_EXTENSION_POINT
from app.core.modules.registry import ModuleSpec, NavItem
from app.modules.clubinfo.audit import ENTITIES as AUDIT_ENTITIES
from app.modules.clubinfo.router import api, web
from app.modules.clubinfo.seed import seed

module = ModuleSpec(
    name="clubinfo",
    label_key="module.clubinfo",
    package_dir=Path(__file__).parent,
    nav=[NavItem("nav.club", "/club", "info", order=95, group="club")],
    # Whom to call and where the gym is: athletes and parents read it too.
    athlete_paths=("/club", "/api/v1/club"),
    api_router=api,
    web_router=web,
    models="app.modules.clubinfo.models",
    seed=seed,
    audiences=("coach", "athlete"),
    extensions={AUDIT_ENTITY_EXTENSION_POINT: AUDIT_ENTITIES},
)
