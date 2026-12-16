"""Where task B of stage 2 starts: the search with its extension point
(docs/development/design/shell-and-home.md, section 7).

The foundation task left the quick search of athletes in use, behind macros and a stub
with the final names. Task B replaces this file with its own tests when it builds the
real thing."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import search
from app.core.context import Actor
from app.core.models import Role
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.core.web.templating import templates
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


def test_search_box_is_the_quick_search_of_athletes(admin_client: TestClient) -> None:
    html = admin_client.get("/").text
    # The icon of a narrow top bar and the box of a wide one open the same dialog.
    assert html.count("data-quick-search-open") == 2
    assert html.count('<dialog id="quick-search"') == 1
    assert 'hx-get="/athletes/quick"' in html
    # Without somebody who may search, the macros draw nothing at all (the layout tests
    # their answer).
    macros = templates().env.from_string(
        '{% from "core/partials/_search.html" import search_trigger, search_dialog with context %}'
        '[{{ search_trigger("field") }}{{ search_trigger("icon") }}{{ search_dialog() }}]'
    )
    assert macros.render() == "[]"
