"""Teams module: CRUD, visibility rules, propose flow, CSV export, print sheet, toggle."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, ChangeRequest
from app.core.rbac.permissions import Role
from app.modules.athletes.domain import AGE_GROUPS
from tests.api.conftest_b import enable_widgets
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _athlete, _club
from tests.conftest import Seed, add_user, club_day, page_csrf, web_login

SOON = (club_day() + timedelta(days=20)).isoformat()
PASSWORD = "coach-two-password-123"
DATE = re.compile(r"\d\d\.\d\d\.\d{4}")


def _team(client: TestClient, club: str | None, **over: object) -> dict:
    body = {"name": "Кубок", "member_club_id": club, "starts_on": SOON, **over}
    r = client.post("/api/v1/teams", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _add(client: TestClient, team_id: str, *ids: str, role: str = "athlete") -> dict:
    r = client.post(
        f"/api/v1/teams/{team_id}/members", json={"athlete_ids": list(ids), "role": role}
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def coach2(db: Session, seed: Seed) -> str:
    return add_user(db, seed.club, "coach2", PASSWORD, Role.COACH).id


@pytest.fixture
def coach2_client(app: FastAPI, coach2: str) -> Iterator[TestClient]:
    with TestClient(app) as c:
        web_login(c, "coach2", PASSWORD)
        yield c


@pytest.fixture
def world(admin_client: TestClient, seed: Seed) -> dict[str, str]:
    north = _club(admin_client, "Північ", [seed.coach.id])
    south = _club(admin_client, "Південь")
    w = {
        "north": north,
        "south": south,
        "a1": _athlete(admin_client, "Перший", north),
        "a2": _athlete(admin_client, "Другий", north),
        "b1": _athlete(admin_client, "Південний", south),
    }
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "team", "write")
    return w


# ---- CRUD -----------------------------------------------------------------------------


def test_admin_crud_soft_delete_and_restore(
    admin_client: TestClient, world: dict[str, str]
) -> None:
    t = _team(admin_client, world["north"], destination="Львів")
    assert t["status"] == "draft" and t["destination"] == "Львів"
    r = admin_client.patch(f"/api/v1/teams/{t['id']}", json={"status": "confirmed"})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    _add(admin_client, t["id"], world["a1"], world["a2"])
    listed = admin_client.get("/api/v1/teams").json()
    assert [x["members"] for x in listed if x["id"] == t["id"]] == [2]

    assert admin_client.delete(f"/api/v1/teams/{t['id']}").status_code == 204
    assert all(x["id"] != t["id"] for x in admin_client.get("/api/v1/teams").json())
    r = admin_client.post(f"/api/v1/teams/{t['id']}/restore")
    assert r.status_code == 200 and not r.json()["deleted"]


def test_validation(admin_client: TestClient, world: dict[str, str]) -> None:
    r = admin_client.post(
        "/api/v1/teams",
        json={"name": "X", "starts_on": SOON, "ends_on": "2000-01-01"},
    )
    assert r.status_code == 422 and "ends_on" in r.json()["errors"]
    t = _team(admin_client, world["north"])
    leg = {"title": "Виїзд", "kind": "departure", "map_url": "javascript:alert(1)"}
    r = admin_client.post(f"/api/v1/teams/{t['id']}/legs", json=leg)
    assert r.status_code == 422 and r.json()["errors"]["map_url"] == "teams.error.url"
    leg["map_url"] = "https://maps.example.org/?q=1"
    r = admin_client.post(f"/api/v1/teams/{t['id']}/legs", json=leg)
    assert r.status_code == 201 and r.json()["order"] == 1


def test_tournament_prefills_team_and_member_entry(
    admin_client: TestClient, world: dict[str, str]
) -> None:
    r = admin_client.post(
        "/api/v1/tournaments",
        json={"name": "Кубок міста", "starts_on": SOON, "location": "Одеса", "level": "regional"},
    )
    tid = r.json()["id"]
    reg = {"tournament_id": tid, "weight_class": "-70", "status": "registered"}
    r = admin_client.post(f"/api/v1/athletes/{world['a1']}/registrations", json=reg)
    assert r.status_code == 201, r.text
    r = admin_client.post(
        "/api/v1/teams", json={"tournament_id": tid, "member_club_id": world["north"]}
    )
    assert r.status_code == 201, r.text
    t = r.json()
    assert (t["name"], t["destination"], t["starts_on"]) == ("Кубок міста", "Одеса", SOON)
    detail = _add(admin_client, t["id"], world["a1"])
    assert detail["roster"]["members"][0]["weight_class"] == "-70"


def test_coach_never_deletes_and_cannot_add_unseen_athlete(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str]
) -> None:
    t = _team(coach_client, world["north"])
    assert coach_client.delete(f"/api/v1/teams/{t['id']}").status_code == 403
    r = coach_client.post(f"/api/v1/teams/{t['id']}/members", json={"athlete_ids": [world["b1"]]})
    assert r.status_code == 403
    detail = _add(coach_client, t["id"], world["a1"])
    mid = detail["roster"]["members"][0]["id"]
    assert coach_client.delete(f"/api/v1/teams/{t['id']}/members/{mid}").status_code == 403
    # Web delete is admin only too.
    assert coach_client.post(f"/teams/{t['id']}/delete").status_code in (403, 400)


def test_coach_cannot_create_team_for_foreign_club(
    coach_client: TestClient, world: dict[str, str]
) -> None:
    r = coach_client.post("/api/v1/teams", json={"name": "X", "member_club_id": world["south"]})
    assert r.status_code == 422 and "member_club_id" in r.json()["errors"]
    r = coach_client.post("/api/v1/teams", json={"name": "X"})
    assert r.status_code == 422


def test_coach_without_club_sees_nothing(
    admin_client: TestClient, coach2_client: TestClient, world: dict[str, str], coach2: str
) -> None:
    t = _team(admin_client, world["north"])
    admin_client.put(
        "/api/v1/admin/permissions", json={"user_id": coach2, "resource": "team", "level": "write"}
    )
    assert coach2_client.get("/api/v1/teams").json() == []
    assert coach2_client.get(f"/api/v1/teams/{t['id']}").status_code == 404
    assert coach2_client.get(f"/teams/{t['id']}").status_code == 404


def test_hidden_athletes_counted_not_shown(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str]
) -> None:
    t = _team(admin_client, world["north"])
    _add(admin_client, t["id"], world["a1"], world["b1"])
    detail = coach_client.get(f"/api/v1/teams/{t['id']}").json()
    assert [m["athlete_id"] for m in detail["roster"]["members"]] == [world["a1"]]
    assert detail["roster"]["hidden"] == 1
    page = coach_client.get(f"/teams/{t['id']}").text
    assert "Південний" not in page and 'data-hidden-count="1"' in page
    csv = coach_client.get(f"/teams/{t['id']}/export.csv")
    assert csv.status_code == 200
    body = csv.content.decode("utf-8-sig")
    assert "Південний" not in body and "1 спортсмен прихований" in body
    printed = coach_client.get(f"/teams/{t['id']}/print").text
    assert "Південний" not in printed and 'data-hidden-count="1"' in printed


def test_coach_leg_edit_keeps_hidden_athletes(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str], db: Session
) -> None:
    from app.modules.teams.models import TeamLegPerson

    t = _team(admin_client, world["north"])
    members = _add(admin_client, t["id"], world["a1"], world["b1"])["roster"]["members"]
    mids = {m["athlete_id"]: m["id"] for m in members}
    leg = admin_client.post(
        f"/api/v1/teams/{t['id']}/legs",
        json={"title": "Виїзд", "kind": "departure", "member_ids": list(mids.values())},
    ).json()
    r = coach_client.post(
        f"/teams/{t['id']}/legs/{leg['id']}",
        data={"title": "Виїзд о 7:00", "kind": "departure", "member_ids": mids[world["a1"]]},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    linked = set(
        db.scalars(select(TeamLegPerson.member_id).where(TeamLegPerson.leg_id == leg["id"]))
    )
    assert linked == set(mids.values())

    # The change log names who goes: once when the leg was made, and when it changes.
    def people() -> list[Any]:
        db.expire_all()
        rows = db.scalars(select(AuditLog.changes).where(AuditLog.entity_id == leg["id"]))
        return [c["members"] for c in rows if c and "members" in c]

    everybody = sorted(mids.values())
    assert people() == [[[], everybody]]
    url = f"/api/v1/teams/{t['id']}/legs/{leg['id']}"
    assert admin_client.patch(url, json={"member_ids": [mids[world["a1"]]]}).status_code == 200
    assert [everybody, [mids[world["a1"]]]] in people()


def test_shared_athlete_shows_only_shared_fields(
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
    world: dict[str, str],
    seed: Seed,
    coach2: str,
) -> None:
    # coach2 runs the southern club and shares one athlete's name with the north.
    r = admin_client.post(
        "/admin/member-clubs",
        data={"name": "Південь-2", "color": "blue", "sort_order": "1", "coaches": [coach2]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    for res, level in (("athlete.core", "read"), ("athlete.share", "write")):
        admin_client.put(
            "/api/v1/admin/permissions",
            json={"user_id": coach2, "resource": res, "level": level},
        )
    clubs = {c["name"]: c["id"] for c in admin_client.get("/api/v1/member-clubs").json()}
    south2 = clubs["Південь-2"]
    shared = _athlete(admin_client, "Спільний", south2)
    set_level(admin_client, seed, "athlete.share", "read")
    r = coach2_client.post(
        "/sharing",
        data={
            "title": "Збори",
            "from_club": south2,
            "targets": [world["north"]],
            "athletes": [shared],
            "fields": ["full_name"],
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text

    t = _team(coach_client, world["north"])
    detail = _add(coach_client, t["id"], world["a1"], shared)
    assert detail["roster"]["hidden"] == 0
    names = {m["athlete_id"]: m["name"] for m in detail["roster"]["members"]}
    assert names[shared] == f"Спільний {ADULT['first_name']}"
    body = coach_client.get(f"/teams/{t['id']}/export.csv").content.decode("utf-8-sig")
    shared_row = next(line for line in body.split("\r\n") if "Спільний" in line)
    own_row = next(line for line in body.split("\r\n") if "Перший" in line)
    assert DATE.search(own_row) and not DATE.search(shared_row)


def _shared_with_the_north(
    admin: TestClient, sharer: TestClient, seed: Seed, coach2: str, north: str
) -> tuple[str, Callable[..., None]]:
    """An athlete of another club and a way to share columns of them with the north."""
    south = _club(admin, "Південь-3", [coach2])
    for res, level in (("athlete.core", "read"), ("athlete.share", "write")):
        body = {"user_id": coach2, "resource": res, "level": level}
        admin.put("/api/v1/admin/permissions", json=body)
    set_level(admin, seed, "athlete.share", "read")
    body = {
        "last_name": "Спільнота",
        "first_name": "Зоряна",
        "patronymic": "Ярославівна",
        "nickname": "Блискавка",
        "birth_date": ADULT["birth_date"],
        "member_club": south,
        "disciplines": [admin.get("/api/v1/disciplines").json()[0]["id"]],
        "weight_class_target": "до 63 КГ",
    }
    r = admin.post("/api/v1/athletes", json=body)
    assert r.status_code == 201, r.text
    one = str(r.json()["id"])

    def share(*fields: str) -> None:
        data = {
            "title": "Збори",
            "from_club": south,
            "targets": [north],
            "athletes": [one],
            "fields": list(fields),
        }
        r = sharer.post("/sharing", data=data, follow_redirects=False)
        assert r.status_code == 303, r.text

    return one, share


def test_the_picker_asks_a_shared_athlete_only_about_what_is_shared(
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
    world: dict[str, str],
    seed: Seed,
    coach2: str,
) -> None:
    north = world["north"]
    one, share = _shared_with_the_north(admin_client, coach2_client, seed, coach2, north)
    share("last_name", "first_name")
    t = _team(coach_client, north)
    discipline = admin_client.get("/api/v1/disciplines").json()[0]["id"]
    club_id = admin_client.get(f"/api/v1/athletes/{one}").json()["member_club"]
    ages = [g.key for g in AGE_GROUPS]

    def found(**query: str) -> bool:
        head = {"HX-Request": "true", "HX-Target": "picker"}
        r = coach_client.get(f"/teams/{t['id']}", params=query, headers=head)
        assert r.status_code == 200, r.text
        return f'data-candidate="{one}"' in r.text

    asked = {
        "patronymic": [{"q": "ярослав"}, {"q": "зоряна ярославівна"}],
        "nickname": [{"q": "блискавка"}],
        "disciplines": [{"discipline": discipline}],
        "weight_class": [{"weight": "63 кг"}],
        "club": [{"club": club_id}],
    }
    assert found() and found(q="СПІЛЬНОТА зор") and not found(q="спільнота щось")
    for column, queries in asked.items():
        for query in queries:
            assert not found(**query), column
    assert not any(found(age=g) for g in ages)
    # What is shared as well is asked about.
    for column, queries in asked.items():
        share(column)
        for query in queries:
            assert found(**query), column
    share("age_group")
    assert [found(age=g) for g in ages].count(True) == 1
    assert found(q="блискавка", weight="63", discipline=discipline)
    # The viewer's own athletes are asked about everything, as before.
    head = {"HX-Request": "true", "HX-Target": "picker"}
    own = coach_client.get(f"/teams/{t['id']}", params={"club": north}, headers=head).text
    assert world["a1"] in own and world["a2"] in own and one not in own


# ---- propose --------------------------------------------------------------------------


def test_propose_creates_change_request(
    admin_client: TestClient,
    coach_client: TestClient,
    world: dict[str, str],
    seed: Seed,
    db: Session,
) -> None:
    t = _team(admin_client, world["north"])
    detail = _add(admin_client, t["id"], world["a1"])
    mid = detail["roster"]["members"][0]["id"]
    set_level(admin_client, seed, "team", "propose")

    r = coach_client.post("/api/v1/teams", json={"name": "Y", "member_club_id": world["north"]})
    assert r.status_code == 403  # a whole team is not proposable
    r = coach_client.patch(f"/api/v1/teams/{t['id']}", json={"destination": "Київ"})
    assert r.status_code == 202 and r.json()["proposed"] == ["destination"]
    r2 = coach_client.patch(f"/api/v1/teams/{t['id']}/members/{mid}", json={"status": "confirmed"})
    assert r2.status_code == 202
    assert admin_client.get(f"/api/v1/teams/{t['id']}").json()["destination"] is None

    for cid in (r.json()["change_id"], r2.json()["change_id"]):
        assert admin_client.post(f"/api/v1/changes/{cid}/approve", json={}).status_code == 200
    after = admin_client.get(f"/api/v1/teams/{t['id']}").json()
    assert after["destination"] == "Київ"
    assert after["roster"]["members"][0]["status"] == "confirmed"
    kinds = set(db.scalars(select(ChangeRequest.entity_type)))
    assert {"team", "team_member"} <= kinds


# ---- CSV and print --------------------------------------------------------------------


def test_csv_format_headers_escaping_and_audit(
    admin_client: TestClient,
    coach_client: TestClient,
    world: dict[str, str],
    db: Session,
    seed: Seed,
) -> None:
    r = admin_client.patch(f"/api/v1/athletes/{world['a1']}", json={"phone": "067 123 45 67"})
    assert r.status_code == 200, r.text
    t = _team(admin_client, world["north"], name="Збірна Півночі")
    _add(admin_client, t["id"], world["a1"])
    r = admin_client.post(
        f"/api/v1/teams/{t['id']}/staff",
        json={"name": '=HYPERLINK("http://x")', "role": "driver", "phone": "+380501112233"},
    )
    assert r.status_code == 201, r.text
    admin_client.post(f"/api/v1/teams/{t['id']}/legs", json={"title": "Виїзд", "kind": "departure"})

    # The page: the phone with its messengers for whoever reads the contacts, else nothing.
    page = admin_client.get(f"/teams/{t['id']}").text
    assert 'href="https://wa.me/380671234567"' in page
    hidden = coach_client.get(f"/teams/{t['id']}").text
    assert "Перший" in hidden and "380671234567" not in hidden

    r = admin_client.get(f"/api/v1/teams/{t['id']}/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith(b"\xef\xbb\xbf")
    disposition = r.headers["content-disposition"]
    assert f"team-zbirna-pivnochi-{club_day():%Y%m%d}.csv" in disposition
    text = r.content.decode("utf-8-sig")
    assert "\r\n" in text and ";" in text
    for header in ("Склад", "Прізвище", "Ім'я", "Тренери та супровід", "Логістика"):
        assert header in text
    assert "'=HYPERLINK" in text and ";=HYPERLINK" not in text
    roster_head = text.split("\r\n")[4]
    assert "Телефон" in roster_head  # admin reads contacts
    assert "67 123 4567" in text

    # Coach (export needs write) without contacts: the phone column is gone.
    coach_csv = coach_client.get(f"/teams/{t['id']}/export.csv?sections=roster")
    body = coach_csv.content.decode("utf-8-sig")
    assert "67 123 4567" not in body and "Телефон" not in body
    assert "Логістика" not in body

    entries = list(
        db.scalars(
            select(AuditLog).where(AuditLog.action == "export", AuditLog.entity_type == "team")
        )
    )
    assert len(entries) == 2
    assert all("Перший" not in (e.summary or "") for e in entries)
    assert "athletes=1" in (entries[0].summary or "")


def test_export_needs_write_level(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str], seed: Seed
) -> None:
    t = _team(admin_client, world["north"])
    set_level(admin_client, seed, "team", "read")
    assert coach_client.get(f"/teams/{t['id']}/export.csv").status_code == 403
    assert coach_client.get(f"/teams/{t['id']}/print").status_code == 200


def test_print_sheet(admin_client: TestClient, world: dict[str, str], db: Session) -> None:
    t = _team(admin_client, world["north"], name="Друк")
    _add(admin_client, t["id"], world["a1"], world["a2"])
    r = admin_client.get(f"/teams/{t['id']}/print")
    assert r.status_code == 200
    assert "Перший" in r.text and "Другий" in r.text
    assert 'class="sidebar' not in r.text and "data-print" in r.text
    assert "data-auto-print" not in r.text
    audit = db.scalar(
        select(AuditLog).where(AuditLog.action == "print", AuditLog.entity_id == t["id"])
    )
    assert audit is not None and "athletes=2" in (audit.summary or "")


# ---- web pages ------------------------------------------------------------------------


def test_web_pages_and_inline_edit(admin_client: TestClient, world: dict[str, str]) -> None:
    assert "Команд ще немає" in admin_client.get("/teams").text
    page = admin_client.get("/teams/new")
    assert page.status_code == 200
    assert re.search(r'id="f-name" name="name" type="text" value="" required', page.text)
    assert "data-save-bar" in page.text and "data-error-summary" not in page.text
    # An invalid submit lists the mistakes above the form and marks the field itself.
    token = page_csrf(admin_client, "/teams/new")
    bad = admin_client.post(
        "/teams/new", data={"csrf_token": token, "name": "", "member_club_id": world["north"]}
    )
    assert bad.status_code == 422 and "data-error-summary" in bad.text
    assert 'href="#f-name"' in bad.text and 'id="name-error"' in bad.text
    assert 'aria-invalid="true" aria-describedby="name-error"' in bad.text
    t = _team(admin_client, world["north"])
    detail = _add(admin_client, t["id"], world["a1"])
    mid = detail["roster"]["members"][0]["id"]
    html = admin_client.get(f"/teams/{t['id']}").text
    for title in ("Склад", "Тренери та супровід", "Логістика", "Документи"):
        assert title in html
    r = admin_client.post(
        f"/teams/{t['id']}/members/{mid}",
        data={"status": "confirmed", "weight_class": "-76", "flags": "1", "travels": "1"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200 and f'id="m-{mid}"' in r.text
    m = admin_client.get(f"/api/v1/teams/{t['id']}").json()["roster"]["members"][0]
    assert (m["status"], m["weight_class"], m["needs_accommodation"]) == ("confirmed", "-76", False)
    picker = admin_client.get(
        f"/teams/{t['id']}?q=Друг", headers={"HX-Request": "true", "HX-Target": "picker"}
    )
    assert world["a2"] in picker.text and world["a1"] not in picker.text


def test_the_list_is_searched_and_filtered(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str], seed: Seed
) -> None:
    old = (club_day() - timedelta(days=30)).isoformat()
    _team(admin_client, world["north"], name="Збірна Кам'янки", status="confirmed")
    _team(admin_client, world["north"], name="Юнаки 100%", starts_on=old, destination="Ґалич")
    _team(admin_client, world["south"], name="Південна збірна")

    def names(client: TestClient, query: str) -> set[str]:
        r = client.get(f"/teams?{query}")
        assert r.status_code == 200, r.text
        return {
            n
            for n in ("Збірна Кам&#39;янки", "Юнаки 100%", "Південна збірна")
            if n in r.text.split('id="results"')[1]
        }

    assert len(names(admin_client, "")) == 3
    # Any case, a part of a word, any apostrophe; the place too; signs mean themselves.
    assert names(admin_client, "q=ЗБІРНА") == {"Збірна Кам&#39;янки", "Південна збірна"}
    assert names(admin_client, "q=кам’янк") == {"Збірна Кам&#39;янки"}
    assert names(admin_client, "q=галич") == {"Юнаки 100%"}
    assert names(admin_client, "q=%25") == {"Юнаки 100%"}
    assert names(admin_client, "q=_") == set()
    assert names(admin_client, "when=past") == {"Юнаки 100%"}
    assert names(admin_client, "status=confirmed") == {"Збірна Кам&#39;янки"}
    assert names(admin_client, f"club={world['south']}") == {"Південна збірна"}
    # A discipline is asked with its variants.
    codes = {d["code"]: d["id"] for d in admin_client.get("/api/v1/disciplines").json()}
    gi = {"name": "Кімоно", "discipline_id": codes["grappling_gi"]}
    made = _team(admin_client, world["north"], **gi)
    found = admin_client.get(f"/teams?discipline={codes['grappling']}").text
    assert f"/teams/{made['id']}" in found
    assert names(admin_client, f"discipline={codes['grappling']}") == set()
    # A coach does not find a team of another club.
    assert names(coach_client, "q=збірна") == {"Збірна Кам&#39;янки"}
    assert names(coach_client, f"club={world['south']}&q=південна") == set()


def test_web_empty_states_and_reset(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str], seed: Seed
) -> None:
    t = _team(admin_client, world["north"])
    html = admin_client.get(f"/teams/{t['id']}").text
    assert "data-roster-empty" in html and "data-empty-actions" not in html
    # With nobody on the team the add form is open from the start; the empty state adds nothing.
    assert re.search(r'<details id="roster-add"[^>]* open>', html)
    assert html.count("Додати спортсменів") == 1
    assert "data-staff-empty" in html and "data-legs-empty" in html
    page = admin_client.get("/teams?q=nothing-like-this").text
    assert 'href="/teams" class="btn btn-secondary mt-3" data-filter-reset data-empty-reset' in page
    assert "data-empty-reset" not in admin_client.get("/teams").text
    _add(admin_client, t["id"], world["a1"])
    html = admin_client.get(f"/teams/{t['id']}").text
    assert not re.search(r'<details id="roster-add"[^>]* open>', html)
    # Without the right to add there is no add form at all.
    set_level(admin_client, seed, "team", "read")
    empty = _team(admin_client, world["north"])
    html = coach_client.get(f"/teams/{empty['id']}").text
    assert "data-roster-empty" in html and 'id="roster-add"' not in html


def test_dashboard_widget_and_profile_section(
    admin_client: TestClient, world: dict[str, str]
) -> None:
    t = _team(admin_client, world["north"], name="Виїзд на кубок", status="confirmed")
    _add(admin_client, t["id"], world["a1"])
    enable_widgets(admin_client, "upcoming_trips")
    assert "Найближчі виїзди" in admin_client.get("/").text
    assert "Виїзд на кубок" in admin_client.get("/").text
    profile = admin_client.get(f"/athletes/{world['a1']}").text
    assert "data-profile-teams" in profile and "Виїзд на кубок" in profile


def test_module_disabled(admin_client: TestClient, world: dict[str, str]) -> None:
    t = _team(admin_client, world["north"])
    _add(admin_client, t["id"], world["a1"])
    toggle = {"module": "teams", "role": "*", "enabled": False}
    assert admin_client.put("/api/v1/admin/modules", json=toggle).status_code == 204
    assert admin_client.get("/teams").status_code == 404
    assert admin_client.get("/api/v1/teams").status_code == 404
    assert admin_client.get(f"/teams/{t['id']}/export.csv").status_code == 404
    home = admin_client.get("/").text
    assert 'href="/teams"' not in home and "Найближчі виїзди" not in home
    assert "data-profile-teams" not in admin_client.get(f"/athletes/{world['a1']}").text


# ---- tournament page section and departure reminder -------------------------------------


def test_tournament_page_lists_its_teams(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, world: dict[str, str]
) -> None:
    set_level(admin_client, seed, "tournament", "read")
    r = admin_client.post(
        "/api/v1/tournaments", json={"name": "Кубок міста", "starts_on": SOON, "level": "regional"}
    )
    tid = r.json()["id"]
    _team(admin_client, world["north"], name="Північна збірна", tournament_id=tid)
    _team(admin_client, world["south"], name="Південна збірна", tournament_id=tid)
    _team(admin_client, world["north"], name="Інший виїзд")

    page = admin_client.get(f"/tournaments/{tid}").text
    assert "Північна збірна" in page and "Південна збірна" in page
    assert "Інший виїзд" not in page
    assert f"/teams/new?tournament={tid}" in page

    page = coach_client.get(f"/tournaments/{tid}").text  # coach of the north club only
    assert "Північна збірна" in page and "Південна збірна" not in page

    set_level(admin_client, seed, "team", "none")
    page = coach_client.get(f"/tournaments/{tid}").text
    assert "Північна збірна" not in page and "/teams/new" not in page


def test_departure_reminder_respects_team_visibility(
    admin_client: TestClient, seed: Seed, db: Session, world: dict[str, str]
) -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from app.modules.notifications import delivery
    from app.modules.notifications.models import Delivery, ReminderRule

    day = club_day()
    start = (day + timedelta(days=3)).isoformat()
    north = _team(admin_client, world["north"], name="Північна збірна", starts_on=start)
    _add(admin_client, north["id"], world["a1"], world["a2"])
    _team(admin_client, world["south"], name="Південна збірна", starts_on=start)
    _team(admin_client, None, name="Без клубу", starts_on=start)
    _team(admin_client, world["north"], name="Скасована", starts_on=start, status="cancelled")
    _team(admin_client, world["north"], name="Пізніше", starts_on=SOON)
    db.add(
        ReminderRule(
            club_id=seed.club.id,
            name="Виїзд",
            kind="team_departure",
            days_before=3,
            send_time="09:00",
            enabled=True,
            destination_ids=[],
            user_ids=[seed.admin.id, seed.coach.id],
            emails=[],
        )
    )
    db.commit()
    now = datetime(day.year, day.month, day.day, 10, tzinfo=ZoneInfo("Europe/Kyiv")).astimezone(UTC)

    assert delivery.daily_scan(db, "Europe/Kyiv", now) == 4
    rows = list(db.scalars(select(Delivery)))
    coach = [d for d in rows if d.recipient_user_id == seed.coach.id]
    admin = sorted(d.title for d in rows if d.recipient_user_id == seed.admin.id)
    assert len(coach) == 1 and "Північна збірна" in coach[0].title
    assert "2 спортсмени" in coach[0].body
    assert len(admin) == 3 and not any("Скасована" in x or "Пізніше" in x for x in admin)


# ---- staff and legs: edit ---------------------------------------------------------------


def test_staff_and_leg_can_be_edited(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str]
) -> None:
    team = _team(admin_client, world["north"])
    base = f"/api/v1/teams/{team['id']}"
    members = _add(admin_client, team["id"], world["a1"], world["a2"])["roster"]["members"]
    m1, m2 = (m["id"] for m in members)
    staff = admin_client.post(
        f"{base}/staff", json={"name": "Оксана Водій", "role": "driver", "phone": "+380501112233"}
    ).json()
    leg = admin_client.post(
        f"{base}/legs",
        json={"title": "Виїзд", "kind": "departure", "place": "Зал", "member_ids": [m1, m2]},
    ).json()

    r = coach_client.patch(f"{base}/staff/{staff['id']}", json={"role": "medic", "travels": False})
    assert r.status_code == 200, r.text
    assert (r.json()["role"], r.json()["travels"], r.json()["name"]) == (
        "medic",
        False,
        "Оксана Водій",
    )
    assert r.json()["phone"] == "+380501112233"
    r = coach_client.patch(f"{base}/staff/{staff['id']}", json={"role": "boss"})
    assert r.status_code == 422 and "role" in r.json()["errors"]

    r = coach_client.patch(f"{base}/legs/{leg['id']}", json={"place": "Вокзал"})
    assert r.status_code == 200, r.text
    assert r.json()["place"] == "Вокзал" and r.json()["title"] == "Виїзд"
    assert sorted(r.json()["member_ids"]) == sorted([m1, m2])  # people untouched
    r = coach_client.patch(f"{base}/legs/{leg['id']}", json={"member_ids": [m1]})
    assert r.json()["member_ids"] == [m1]
    r = coach_client.patch(f"{base}/legs/{leg['id']}", json={"map_url": "javascript:alert(1)"})
    assert r.status_code == 422

    # Web: the staff row has an edit form and saving it works.
    assert "data-staff-edit" in coach_client.get(f"/teams/{team['id']}").text
    r = admin_client.post(
        f"/teams/{team['id']}/staff/{staff['id']}",
        data={"role": "escort", "name": "Оксана Супровід", "travels": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    detail = admin_client.get(base).json()
    assert [(s["role"], s["name"], s["travels"]) for s in detail["staff_people"]] == [
        ("escort", "Оксана Супровід", True)
    ]

    # Coaches never delete; admins do (soft delete).
    assert coach_client.delete(f"{base}/staff/{staff['id']}").status_code == 403
    assert coach_client.delete(f"{base}/legs/{leg['id']}").status_code == 403
    assert admin_client.delete(f"{base}/staff/{staff['id']}").status_code == 204
    assert admin_client.delete(f"{base}/legs/{leg['id']}").status_code == 204
    detail = admin_client.get(base).json()
    assert detail["staff_people"] == [] and detail["legs"] == []


def test_staff_and_leg_edits_are_limited_to_own_teams(
    admin_client: TestClient, coach_client: TestClient, world: dict[str, str]
) -> None:
    team = _team(admin_client, world["south"])  # not the coach's club
    base = f"/api/v1/teams/{team['id']}"
    staff = admin_client.post(f"{base}/staff", json={"name": "Хтось", "role": "coach"}).json()
    leg = admin_client.post(f"{base}/legs", json={"title": "Виїзд", "kind": "departure"}).json()
    assert (
        coach_client.patch(f"{base}/staff/{staff['id']}", json={"role": "medic"}).status_code == 404
    )
    assert coach_client.patch(f"{base}/legs/{leg['id']}", json={"place": "X"}).status_code == 404
    own = _team(admin_client, world["north"])
    # An id from another team is not reachable through the coach's own team.
    r = coach_client.patch(f"/api/v1/teams/{own['id']}/staff/{staff['id']}", json={"role": "medic"})
    assert r.status_code == 404
