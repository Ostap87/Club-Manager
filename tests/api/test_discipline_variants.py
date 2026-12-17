"""Disciplines and their variants (S2.AD): the seven built-ins of a new installation, the
family rule (a general discipline stands for its variants), the read-only relation on the
reference page, and old names in a CSV or an exchange package."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.models import Role
from app.modules.athletes import disciplines
from app.modules.athletes.domain import fold
from app.modules.athletes.exchange import _discipline_ids
from app.modules.athletes.models import Discipline
from app.modules.athletes.service import DisciplineService
from tests.api.test_athlete_import import _csv, _import
from tests.conftest import Seed

SEVEN = [
    "MMA",
    "Греплінг",
    "Греплінг Gi",
    "Греплінг No-Gi",
    "BJJ Gi",
    "BJJ No-Gi",
    "Панкратіон",
]


def _ctx(seed: Seed) -> ClubContext:
    return ClubContext(seed.club.id, Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN))


def _by_code(client: TestClient) -> dict[str, dict[str, Any]]:
    return {d["code"]: d for d in client.get("/api/v1/disciplines").json() if d["code"]}


def test_new_installation_lists_the_seven_with_variants(admin_client: TestClient) -> None:
    items = admin_client.get("/api/v1/disciplines").json()
    assert [d["name"] for d in items] == SEVEN
    codes = {d["code"]: d for d in items}
    general = codes["grappling"]
    assert general["attire"] is None and general["parent_id"] is None
    assert codes["grappling_gi"]["parent_id"] == general["id"]
    assert codes["grappling_nogi"]["parent_id"] == general["id"]
    assert (codes["grappling_gi"]["attire"], codes["grappling_nogi"]["attire"]) == ("gi", "nogi")
    assert all(d["parent_id"] is None for d in items if not d["code"].startswith("grappling_"))

    form = admin_client.get("/athletes/new").text
    positions = [form.find(f'name="disciplines" value="{d["id"]}"') for d in items]
    assert -1 not in positions and positions == sorted(positions)


def test_reference_page_shows_the_relation_read_only(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/disciplines").text
    assert page.count("Варіант дисципліни «Греплінг»") == 2

    codes = _by_code(admin_client)
    nogi = codes["grappling_nogi"]
    r = admin_client.post(
        f"/admin/disciplines/{nogi['id']}",
        data={
            "name": "No-Gi",
            "attire": "nogi",
            "color": nogi["color"],
            "sort_order": "24",
            "is_active": "true",
            "parent_id": "",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    after = _by_code(admin_client)["grappling_nogi"]
    assert after["name"] == "No-Gi" and after["parent_id"] == codes["grappling"]["id"]
    assert "Варіант дисципліни «Греплінг»" in admin_client.get("/admin/disciplines").text


def test_coach_has_no_reference_page(coach_client: TestClient) -> None:
    r = coach_client.get("/admin/disciplines", follow_redirects=False)
    assert r.status_code in (303, 403)
    assert "Варіант дисципліни" not in r.text


def test_family_rule(db: Session, seed: Seed) -> None:
    ctx = _ctx(seed)
    svc = DisciplineService(db, ctx)
    rows = {d.code: d for d in svc.list()}
    general, gi, nogi = rows["grappling"], rows["grappling_gi"], rows["grappling_nogi"]

    # The general discipline stands for its variants; a variant only for itself.
    assert disciplines.expand_ids(db, ctx, [general.id]) == [general.id, gi.id, nogi.id]
    assert disciplines.expand_ids(db, ctx, [gi.id]) == [gi.id]
    both = disciplines.expand_ids(db, ctx, [rows["mma"].id, general.id, gi.id])
    assert both == [rows["mma"].id, general.id, gi.id, nogi.id]
    assert disciplines.expand_ids(db, ctx, []) == []

    # Federations listed for the general discipline are offered to a variant.
    assert disciplines.codes_with_parents([nogi]) == {"grappling_nogi", "grappling"}
    assert disciplines.codes_with_parents([rows["bjj_gi"]]) == {"bjj_gi"}
    own = svc.create({"name": "Самбо", "color": "sky", "sort_order": "60"})
    assert disciplines.codes_with_parents([own]) == set()

    # A deleted variant is not part of the family; another club's ids find nothing here.
    gi.deleted_at = utcnow()
    db.flush()
    assert disciplines.expand_ids(db, ctx, [general.id]) == [general.id, nogi.id]
    other = ClubContext("other-club", ctx.actor)
    assert disciplines.expand_ids(db, other, [general.id]) == [general.id]


def test_defaults_link_variants_created_later(db: Session, seed: Seed) -> None:
    """A club whose rows lack the variants gets them, pointed to its general row."""
    ctx = _ctx(seed)
    svc = DisciplineService(db, ctx)
    svc.list()
    for d in db.scalars(select(Discipline).where(Discipline.code.like("grappling_%"))):
        db.delete(d)
    db.flush()
    rows = {d.code: d for d in svc.list()}
    assert rows["grappling_gi"].parent_id == rows["grappling"].id
    assert rows["grappling_nogi"].parent_id == rows["grappling"].id


def test_csv_with_the_old_name_finds_its_discipline(admin_client: TestClient) -> None:
    codes = _by_code(admin_client)
    data = _csv(
        "Прізвище;Ім'я;Дата народження;Дисципліни",
        "Бойко;Ольга;05.03.1995;Grappling (No-Gi), Pankration",
        "Мельник;Петро;01.07.1990;Греплінг",
    )
    body = _import(admin_client, data, dry_run="false")
    assert body["summary"]["create"] == 2, body
    found = {}
    for a in admin_client.get("/api/v1/athletes", params={"size": 50}).json()["items"]:
        found[a["last_name"]] = set(
            admin_client.get(f"/api/v1/athletes/{a['id']}").json()["disciplines"]
        )
    assert found["Бойко"] == {codes["grappling_nogi"]["id"], codes["pankration"]["id"]}
    assert found["Мельник"] == {codes["grappling"]["id"]}


def test_exchange_package_with_the_old_name_finds_its_discipline(db: Session, seed: Seed) -> None:
    ctx = _ctx(seed)
    rows = {d.code: d for d in DisciplineService(db, ctx).list()}
    xc = cast(Any, SimpleNamespace(session=db, ctx=ctx, perms=None, storage=None, max_upload_mb=1))
    names = ["Grappling (No-Gi)", "Pankration", "Греплінг Gi", "Карате"]
    assert _discipline_ids(xc, names) == sorted(
        [rows["grappling_nogi"].id, rows["pankration"].id, rows["grappling_gi"].id]
    )


def test_club_names_win_over_legacy_names(db: Session, seed: Seed) -> None:
    """A club that kept the old name on another row finds that row, not the variant."""
    ctx = _ctx(seed)
    svc = DisciplineService(db, ctx)
    rows = {d.code: d for d in svc.list()}
    rows["grappling"].name = "Grappling (No-Gi)"
    db.flush()
    lookup = disciplines.name_lookup(svc.list(), fold)
    assert lookup[fold("Grappling (No-Gi)")] == rows["grappling"].id
    assert lookup[fold("grappling_nogi")] == rows["grappling_nogi"].id
