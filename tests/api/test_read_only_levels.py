"""Resources that can only be looked at (``Resource.read_only``): the permission matrix,
the API and the presets offer and store only "none" and "read" for them, and a higher
level stored earlier reads as "read"."""

from __future__ import annotations

import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.core.models import PermissionGrant, RoleGrant
from app.core.rbac.defaults import valid_level
from app.core.rbac.permissions import Level, Resource, resources
from app.core.rbac.presets import Preset, level_for
from tests.api.conftest_b import set_level
from tests.conftest import Seed

SELECT_RE = re.compile(r"<select name=\"level\".*?hx-vals='([^']*)'>(.*?)</select>", re.S)
OPTION_RE = re.compile(r'<option value="([a-z]+)"[^>]*>([^<]*)</option>')


def _cells(html: str, resource: str) -> list[list[tuple[str, str]]]:
    """The options of every matrix cell of one resource, as (value, label)."""
    out = []
    for ids, body in SELECT_RE.findall(html):
        if json.loads(ids.replace("&#34;", '"'))["resource"] == resource:
            out.append(OPTION_RE.findall(body))
    return out


def _levels(admin: TestClient, seed: Seed) -> dict[str, str]:
    coaches = admin.get("/api/v1/admin/permissions").json()["coaches"]
    return dict(next(c for c in coaches if c["id"] == seed.coach.id)["levels"])


def test_resource_levels_and_clamp() -> None:
    plain = Resource("a", "a", "m")
    no_propose = Resource("b", "b", "m", supports_propose=False)
    read_only = Resource("c", "c", "m", read_only=True)
    assert plain.levels == (Level.NONE, Level.READ, Level.PROPOSE, Level.WRITE)
    assert no_propose.levels == (Level.NONE, Level.READ, Level.WRITE)
    assert read_only.levels == (Level.NONE, Level.READ)
    assert read_only.level_values == ["none", "read"]
    assert [read_only.clamp(lvl) for lvl in Level] == [
        Level.NONE,
        Level.READ,
        Level.READ,
        Level.READ,
    ]
    assert [no_propose.clamp(lvl) for lvl in Level] == [
        Level.NONE,
        Level.READ,
        Level.READ,
        Level.WRITE,
    ]
    assert [plain.clamp(lvl) for lvl in Level] == list(Level)
    # Presets are clamped the same way.
    assert level_for(Preset("x", Level.WRITE), read_only) == Level.READ
    assert level_for(Preset("x", Level.WRITE), plain) == Level.WRITE


def test_summary_and_the_profile_pages_are_read_only(app: FastAPI) -> None:
    for key in ("summary", "profile", "coach", "helper"):
        found = resources.get(key)
        assert found is not None and found.read_only, key
    # Resources that can be changed keep their levels.
    attendance, trial = resources.get("attendance"), resources.get("trial")
    assert attendance is not None and attendance.level_values == [
        "none",
        "read",
        "propose",
        "write",
    ]
    assert trial is not None and trial.level_values == ["none", "read", "write"]


def test_matrix_offers_one_view_choice_for_the_summary(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/permissions").text
    cells = _cells(html, "summary")
    assert cells  # the three roles and the coach
    for options in cells:
        assert [v for v, _label in options] == ["none", "read"]
        assert [label for _v, label in options].count("Перегляд") == 1
    # Other resources are unchanged.
    for options in _cells(html, "attendance"):
        assert [v for v, _label in options] == ["none", "read", "propose", "write"]
    for options in _cells(html, "trial"):
        assert [v for v, _label in options] == ["none", "read", "write"]


def test_a_write_level_for_the_summary_is_refused(admin_client: TestClient, seed: Seed) -> None:
    assert set_level(admin_client, seed, "summary", "write") == 422
    assert set_level(admin_client, seed, "summary", "propose") == 422
    assert set_level(admin_client, seed, "summary", "read") == 204
    r = admin_client.put(
        "/api/v1/admin/roles/coach/permissions", json={"resource": "summary", "level": "write"}
    )
    assert r.status_code == 422
    assert set_level(admin_client, seed, "attendance", "write") == 204  # still allowed
    with pytest.raises(ValidationFailed) as refused:
        valid_level("summary", "write")
    assert refused.value.errors == {"level": "admin.permissions.error.read_only"}
    page = admin_client.get("/api/v1/admin/permissions").json()
    assert page["resource_levels"]["summary"] == ["none", "read"]
    assert page["resource_levels"]["attendance"] == ["none", "read", "propose", "write"]


def test_a_stored_write_level_reads_as_read(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    # Rows written before the resource was read-only (or by hand).
    db.add(
        PermissionGrant(
            club_id=seed.club.id, user_id=seed.coach.id, resource="summary", level="write"
        )
    )
    db.add(RoleGrant(club_id=seed.club.id, role="assistant", resource="summary", level="write"))
    db.commit()
    assert _levels(admin_client, seed)["summary"] == "read"
    me = coach_client.get("/api/v1/auth/me").json()
    assert me["permissions"]["summary"] == "read"
    roles = {r["role"]: r for r in admin_client.get("/api/v1/admin/roles").json()}
    assert roles["assistant"]["levels"]["summary"] == "read"
    # The head coach's built-in default ("write" for everything) is clamped too.
    assert roles["head_coach"]["levels"]["summary"] == "read"
    assert roles["head_coach"]["levels"]["attendance"] == "write"
    for options in _cells(admin_client.get("/admin/permissions").text, "summary"):
        assert [v for v, _label in options] == ["none", "read"]


def test_contact_lists_offer_no_write_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    html = admin_client.get("/admin/permissions").text
    cells = _cells(html, "helper")
    assert cells
    for options in cells:
        assert [v for v, _label in options] == ["none", "read"]
    assert set_level(admin_client, seed, "helper", "write") == 422
    page = admin_client.get("/api/v1/admin/permissions").json()
    assert page["resource_levels"]["helper"] == ["none", "read"]
    # A write level stored earlier (the demo data wrote one) reads as read.
    db.query(PermissionGrant).filter_by(
        club_id=seed.club.id, user_id=seed.coach.id, resource="helper"
    ).delete()
    db.add(
        PermissionGrant(
            club_id=seed.club.id, user_id=seed.coach.id, resource="helper", level="write"
        )
    )
    db.commit()
    assert _levels(admin_client, seed)["helper"] == "read"
    me = coach_client.get("/api/v1/auth/me").json()
    assert me["permissions"]["helper"] == "read"
    # The coach still opens his own contacts: the module needs read only.
    assert coach_client.get("/helpers").status_code == 200
