"""Where task B of stage 2 starts: the search with its extension point
(docs/development/design/shell-and-home.md, section 7).

The foundation task left the quick search of athletes in use, behind macros and a stub
with the final names. Task B replaces this file with its own tests when it builds the
real thing."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import search
from app.core.context import Actor
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.core.web.templating import templates
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed


def test_no_entity_is_registered_yet(db: Session, seed: Seed, admin_client: TestClient) -> None:
    assert search.CORE_ENTITIES == ()
    assert registry.extensions(search.SEARCH_EXTENSION_POINT) == []
    # The four modules are wired: each contributes its own (still empty) list.
    for name in ("athletes", "groups", "profiles", "competitions"):
        spec = registry.get(name)
        assert spec is not None and spec.extensions[search.SEARCH_EXTENSION_POINT] == [], name
    actor = Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)
    assert search.scopes_for(db, actor, PermissionService(db, actor)) == []
    assert admin_client.get("/").context["search_scopes"] == []


def _draw(call: str, **context: object) -> str:
    template = templates().env.from_string(
        '{% from "core/partials/_search.html" import search_trigger, search_dialog with context %}'
        "{{ " + call + " }}"
    )
    return template.render(_=get_translator("uk").gettext, **context)


def test_search_macros_wrap_the_quick_search_of_athletes(
    db: Session, seed: Seed, admin_client: TestClient
) -> None:
    actor = Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)
    may_search = {
        "perms": PermissionService(db, actor),
        "ui_hidden": frozenset(),
        "enabled_modules": frozenset({"athletes"}),
    }
    field = _draw('search_trigger("field")', **may_search)
    assert 'class="quick-search-btn"' in field and "data-quick-search-open" in field
    icon = _draw('search_trigger("icon")', **may_search)
    assert 'class="btn-icon"' in icon and "data-quick-search-open" in icon
    dialog = _draw("search_dialog()", **may_search)
    assert dialog.count('<dialog id="quick-search"') == 1 and 'hx-get="/athletes/quick"' in dialog
    # Without somebody who may search they draw nothing at all (the layout tests the
    # answer of the trigger).
    for call in ('search_trigger("field")', 'search_trigger("icon")', "search_dialog()"):
        assert _draw(call) == "", call
    # On a page: a trigger, wherever the layout puts it, and the dialog once.
    html = admin_client.get("/").text
    assert html.count("data-quick-search-open") >= 1
    assert html.count('<dialog id="quick-search"') == 1


def test_cabinet_has_no_search(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Кабінетний", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "cabinet")
    html = cabinet.get("/my").text
    assert "data-quick-search-open" not in html and 'id="quick-search"' not in html
