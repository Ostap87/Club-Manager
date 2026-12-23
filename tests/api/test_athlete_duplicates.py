"""The warning about a possible duplicate of an athlete: form, API, CSV import, requests
on approval, trials and exchange packages; what a viewer without the right to see the
match may learn; what the change log keeps."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.modules.athletes.duplicates import MatchKeys, hits, norm
from app.modules.athletes.models import Athlete
from tests.api.test_admin import set_level
from tests.api.test_athlete_import import _csv, _import
from tests.api.test_athletes import ADULT, _birth
from tests.api.test_exchange import PASS, _export, _preview, other_installation
from tests.api.test_member_clubs import _club
from tests.conftest import Seed

PHONE, LOCAL = "+380501112233", "050 111 22 33"
OTHER = {"last_name": "Мельник", "first_name": "Олег", "birth_date": _birth(25)}
API = "/api/v1/athletes"
COMMIT = "/api/v1/exchange/import/commit"


def _new(client: TestClient, data: dict[str, Any], **params: Any) -> Any:
    return client.post(API, json=data, params=params)


def _made(client: TestClient, data: dict[str, Any], **params: Any) -> str:
    r = _new(client, data, **params)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _confirmed(db: Session) -> list[AuditLog]:
    db.expire_all()
    stmt = select(AuditLog).where(AuditLog.action == "duplicate_confirmed")
    return list(db.scalars(stmt.order_by(AuditLog.created_at, AuditLog.id)))


def _count(db: Session) -> int:
    db.expire_all()
    return len(db.scalars(select(Athlete.id)).all())


def _token(html: str) -> str:
    found = re.search(r'name="confirm(?:_duplicate)?" value="([0-9a-f]{32})"', html)
    assert found, "no confirmation on the page"
    return found.group(1)


# ---- the rule --------------------------------------------------------------------------


def test_names_compare_without_case_apostrophes_and_hyphens() -> None:
    same = [
        "Дем'яненко",
        "ДЕМ’ЯНЕНКО",
        "Демʼяненко",
        "Дем`яненко",
        "дем‘яненко",
        "Дем”яненко",
        "Дем″яненко",
    ]
    assert len({norm(s) for s in same}) == 1
    assert norm("Нечуй-Левицький") == norm("нечуй левицький")
    assert norm("Андрі\u0439") == norm("Андрі\u0438\u0306")  # composed / decomposed
    assert norm("Коваль") != norm("Ковель")


def test_a_phone_is_compared_in_one_format() -> None:
    one, two = MatchKeys.of({"phone": LOCAL}), MatchKeys.of({"phone": PHONE})
    assert one == two != MatchKeys.of({"phone": "0501112234"})


# ---- API -------------------------------------------------------------------------------


@pytest.mark.parametrize("typed", [LOCAL, "0501112233", PHONE, "+38 (050) 111-22-33"])
def test_same_phone_in_any_format_is_409_then_confirmed(
    admin_client: TestClient, db: Session, typed: str
) -> None:
    first = _made(admin_client, {**ADULT, "phone": PHONE})
    r = _new(admin_client, {**OTHER, "phone": typed})
    assert r.status_code == 409
    body = r.json()
    assert body["detail"] == "possible_duplicate" and body["hidden_match"] is False
    [match] = body["duplicates"]
    assert match["id"] == first and match["matched_by"] == ["phone"]
    assert match["name"] == "Шевченко Тарас" and match["url"] == f"/athletes/{first}"
    assert match["deleted"] is False
    assert _count(db) == 1 and _confirmed(db) == []

    second = _made(admin_client, {**OTHER, "phone": typed}, confirm_duplicate="true")
    [entry] = _confirmed(db)
    assert entry.entity_id == second and entry.entity_type == "athlete"
    assert entry.changes == {"duplicate_of": [first], "duplicate_by": ["phone"]}
    assert entry.actor_name == "Admin"


def test_email_and_name_with_birth_date(admin_client: TestClient) -> None:
    who = {**ADULT, "last_name": "Дем'яненко", "email": "one@example.com"}
    first = _made(admin_client, who)
    r = _new(admin_client, {**OTHER, "email": "One@Example.COM"})
    assert r.status_code == 409 and r.json()["duplicates"][0]["matched_by"] == ["email"]
    r = _new(admin_client, {**ADULT, "last_name": "ДЕМ’ЯНЕНКО", "first_name": "тарас"})
    assert r.status_code == 409
    assert [(m["id"], m["matched_by"]) for m in r.json()["duplicates"]] == [(first, ["name"])]
    # The same name born on another day is an ordinary namesake.
    _made(admin_client, {**who, "email": None, "birth_date": _birth(31)})


def test_validation_comes_before_the_warning(admin_client: TestClient) -> None:
    _made(admin_client, {**ADULT, "phone": PHONE})
    r = _new(admin_client, {"first_name": "Олег", "phone": PHONE}, confirm_duplicate="true")
    assert r.status_code == 422


def test_edit_warns_only_about_what_changed(admin_client: TestClient, db: Session) -> None:
    first = _made(admin_client, {**ADULT, "phone": PHONE})
    second = _made(admin_client, OTHER)
    url = f"{API}/{second}"
    r = admin_client.patch(url, json={"phone": LOCAL})
    assert r.status_code == 409 and r.json()["duplicates"][0]["id"] == first
    r = admin_client.patch(url, json={"phone": LOCAL}, params={"confirm_duplicate": "true"})
    assert r.status_code == 200, r.text
    assert len(_confirmed(db)) == 1 and _confirmed(db)[0].entity_id == second
    # The confirmed phone is there now: other edits and the same phone again are quiet.
    for body in ({"nickname": "Мелі"}, {"phone": PHONE}, {"last_name": "МЕЛЬНИК"}):
        assert admin_client.patch(url, json=body).status_code == 200
    assert admin_client.patch(f"{API}/{first}", json={"phone": LOCAL}).status_code == 200
    assert len(_confirmed(db)) == 1
    # A new name that makes two namesakes of one day.
    r = admin_client.patch(url, json={k: ADULT[k] for k in ("last_name", "first_name")})
    assert r.status_code == 200
    r = admin_client.patch(url, json={"birth_date": ADULT["birth_date"]})
    assert r.status_code == 409 and r.json()["duplicates"][0]["matched_by"] == ["name"]


def test_deleted_athlete_is_offered_to_the_administrator_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Північ", [seed.coach.id])
    old = _made(admin_client, {**ADULT, "phone": PHONE, "member_club": club})
    assert admin_client.delete(f"{API}/{old}").status_code == 204
    for resource in ("athlete.core", "athlete.contacts"):
        set_level(admin_client, seed, resource, "write")
    r = _new(coach_client, {**OTHER, "phone": PHONE, "member_club": club})
    assert r.status_code == 409
    assert r.json() == {"detail": "possible_duplicate", "duplicates": [], "hidden_match": True}
    r = _new(admin_client, {**OTHER, "phone": PHONE})
    [match] = r.json()["duplicates"]
    assert match["deleted"] is True and match["id"] == old
    assert admin_client.post(f"{API}/{old}/restore").status_code == 200
    assert _new(admin_client, {**OTHER, "phone": PHONE}).json()["duplicates"][0]["deleted"] is False


def test_other_clubs_of_the_installation_do_not_match(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _made(admin_client, {**ADULT, "phone": PHONE})
    assert len(hits(db, seed.club.id, MatchKeys.of({"phone": PHONE}))) == 1
    assert hits(db, "0" * 26, MatchKeys.of({**ADULT, "phone": PHONE})) == []


# ---- what must not leak ----------------------------------------------------------------


def test_a_match_the_coach_may_not_see_gives_nothing_away(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    mine = _club(admin_client, "Північ", [seed.coach.id])
    other = _club(admin_client, "Південь")
    hidden = _made(admin_client, {**ADULT, "phone": PHONE, "member_club": other})
    for resource in ("athlete.core", "athlete.contacts"):
        set_level(admin_client, seed, resource, "write")
    data = {**OTHER, "phone": LOCAL, "member_club": mine}
    r = _new(coach_client, data)
    assert r.status_code == 409
    assert r.json() == {"detail": "possible_duplicate", "duplicates": [], "hidden_match": True}
    page = coach_client.post("/athletes/new", data=data)
    assert page.status_code == 409 and "data-duplicate-hidden" in page.text
    for secret in (hidden, "Шевченко", "Тарас", "Південь"):
        assert secret not in page.text
    # A family in two clubs: the coach may still go on; the log names the match for the
    # administrators.
    made = _made(coach_client, data, confirm_duplicate="true")
    [entry] = _confirmed(db)
    assert entry.changes["duplicate_of"] == [hidden] and entry.entity_id == made
    assert hidden not in coach_client.get(f"/athletes/{made}").text


def test_without_the_right_to_contacts_a_contact_match_is_not_named(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    """A coach who decides on names only: the phone of the request is not theirs to see."""
    from app.core.context import Actor, ClubContext
    from app.core.models import Role
    from app.core.rbac.service import PermissionService
    from app.modules.athletes.duplicates import find

    club = _club(admin_client, "Північ", [seed.coach.id])
    _made(admin_client, {**ADULT, "phone": PHONE, "member_club": club})
    set_level(admin_client, seed, "athlete.core", "write")
    db.expire_all()
    actor = Actor(seed.coach.id, "coach", seed.club.id, Role.COACH)
    ctx = ClubContext(seed.club.id, actor)
    found = find(db, ctx, PermissionService(db, actor), MatchKeys.of({"phone": PHONE}))
    assert found is not None and found.matches == () and found.hidden is True


# ---- the form --------------------------------------------------------------------------


def test_form_shows_the_match_and_saves_after_the_confirmation(
    admin_client: TestClient, db: Session
) -> None:
    first = _made(admin_client, {**ADULT, "phone": PHONE})
    third = _made(admin_client, {**OTHER, "last_name": "Ткач", "phone": "0671234567"})
    data = {**OTHER, "phone": LOCAL}
    r = admin_client.post("/athletes/new", data=data)
    assert r.status_code == 409
    assert f'data-duplicate="{first}"' in r.text and f'href="/athletes/{first}"' in r.text
    assert 'value="Мельник"' in r.text  # what was typed is kept
    token = _token(r.text)
    # Another phone typed after the warning is a new question.
    changed = {**data, "phone": "0671234567", "confirm_duplicate": token}
    r = admin_client.post("/athletes/new", data=changed)
    assert r.status_code == 409 and f'data-duplicate="{third}"' in r.text
    assert _count(db) == 2
    # So is another athlete with that phone, added since the warning.
    late = _made(
        admin_client, {**ADULT, "last_name": "Пізній", "phone": PHONE}, confirm_duplicate=1
    )
    data["confirm_duplicate"] = token
    r = admin_client.post("/athletes/new", data=data)
    assert r.status_code == 409 and f'data-duplicate="{late}"' in r.text
    data["confirm_duplicate"] = _token(r.text)
    r = admin_client.post("/athletes/new", data=data, follow_redirects=False)
    assert r.status_code == 303 and _count(db) == 4
    assert len(_confirmed(db)) == 2


def test_edit_form_and_restore_button(admin_client: TestClient) -> None:
    old = _made(admin_client, {**ADULT, "phone": PHONE})
    admin_client.delete(f"{API}/{old}")
    second = _made(admin_client, OTHER)
    data = {**OTHER, "phone": LOCAL}
    r = admin_client.post(f"/athletes/{second}/edit", data=data)
    assert r.status_code == 409 and f'action="/athletes/{old}/restore"' in r.text
    r = admin_client.post(
        f"/athletes/{second}/edit",
        data={**data, "confirm_duplicate": _token(r.text)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = admin_client.post(f"/athletes/{second}/edit", data=data, follow_redirects=False)
    assert r.status_code == 303  # nothing changed: nothing to ask


# ---- proposals -------------------------------------------------------------------------


def test_proposal_carries_the_warning_to_the_approver(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    club = _club(admin_client, "Північ", [seed.coach.id])
    other = _club(admin_client, "Південь")
    hidden = _made(admin_client, {**ADULT, "phone": PHONE, "member_club": other})
    for resource in ("athlete.core", "athlete.contacts"):
        set_level(admin_client, seed, resource, "propose")
    data = {**OTHER, "phone": LOCAL, "member_club": club}
    assert _new(coach_client, data).status_code == 409
    r = _new(coach_client, data, confirm_duplicate="true")
    assert r.status_code == 202, r.text
    change = r.json()["change_id"]
    [entry] = _confirmed(db)
    assert entry.entity_id is None and entry.summary == f"change_request:{change}"

    # The author sees no more than before; the administrator sees who it is.
    own = coach_client.get(f"/changes/{change}").text
    assert hidden not in own and "Шевченко" not in own and "data-duplicate-warning" not in own
    page = admin_client.get(f"/changes/{change}").text
    assert "data-duplicate-warning" in page and f'data-duplicate="{hidden}"' in page

    url = f"/api/v1/changes/{change}/approve"
    r = admin_client.post(url, json={})
    assert r.status_code == 409 and r.json()["duplicates"][0]["id"] == hidden
    typed = {"note": "Перевірено"}
    r = admin_client.post(f"/changes/{change}/approve", data=typed, follow_redirects=False)
    assert r.status_code == 409 and "data-duplicate-warning" in r.text
    assert "Перевірено</textarea>" in r.text  # the note is not lost
    assert _count(db) == 1
    r = admin_client.post(
        f"/changes/{change}/approve", data={"confirm": _token(page)}, follow_redirects=False
    )
    assert r.status_code == 303 and _count(db) == 2
    assert [e.actor_name for e in _confirmed(db)] == ["Coach", "Admin"]
    assert _confirmed(db)[1].entity_id is not None


def test_the_same_person_proposed_twice_warns_at_the_second_approval(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Північ", [seed.coach.id])
    set_level(admin_client, seed, "athlete.core", "propose")
    ids = [_new(coach_client, {**OTHER, "member_club": club}).json()["change_id"] for _ in "ab"]
    first, second = (f"/api/v1/changes/{i}/approve" for i in ids)
    assert admin_client.post(first, json={}).status_code == 200
    assert admin_client.post(second, json={}).status_code == 409
    assert admin_client.post(second, json={"confirm": True}).status_code == 200


# ---- CSV import ------------------------------------------------------------------------

HEAD = "Прізвище;Ім'я;Дата народження;Телефон;Електронна пошта"


def test_import_leaves_possible_duplicates_out_until_confirmed(
    admin_client: TestClient, db: Session
) -> None:
    first = _made(admin_client, {**ADULT, "phone": PHONE})
    gone = _made(admin_client, {**OTHER, "email": "old@example.com"})
    admin_client.delete(f"{API}/{gone}")
    data = _csv(
        HEAD,
        "Бойко;Ольга;05.03.1995;0501112233;",
        "Ткач;Ігор;06.03.1995;;old@example.com",
        "Лис;Анна;07.03.1995;0671234567;",
        "Лис;Петро;08.03.1997;+380671234567;",
    )
    rows = _import(admin_client, data)["rows"]
    assert [r["outcome"] for r in rows] == ["duplicate", "duplicate", "create", "duplicate"]
    assert rows[0]["duplicates"][0]["id"] == first
    assert rows[1]["duplicates"][0]["deleted"] is True
    # The sister of the same file: named by its line, not by a record a dry run undoes.
    assert rows[3]["duplicates"] == [] and rows[3]["same_lines"] == [rows[2]["line"]]

    body = _import(
        admin_client, data, dry_run="false", confirm_line=[rows[0]["line"], rows[3]["line"]]
    )
    assert body["summary"] == {"create": 3, "propose": 0, "duplicate": 1, "error": 0}
    assert len(_confirmed(db)) == 2 and _count(db) == 5
    body = _import(admin_client, data, dry_run="false", confirm_duplicate="true")
    assert body["summary"]["create"] == 4


def test_a_confirmed_row_does_not_push_out_a_later_one(admin_client: TestClient) -> None:
    """The third row shares its e-mail with the first, which is left out unless ticked:
    the preview says so before anybody ticks anything."""
    _made(admin_client, {**ADULT, "phone": PHONE})
    data = _csv(
        HEAD,
        "Бойко;Ольга;05.03.1995;0501112233;home@example.com",
        "Лис;Анна;07.03.1995;0671234567;",
        "Бойко;Петро;08.03.1997;;home@example.com",
    )
    rows = _import(admin_client, data)["rows"]
    assert [r["outcome"] for r in rows] == ["duplicate", "create", "duplicate"]
    first, _middle, third = (r["line"] for r in rows)
    assert rows[2]["same_lines"] == [first] and rows[2]["duplicates"] == []
    done = _import(admin_client, data, dry_run="false", confirm_line=[first, third])["rows"]
    assert all(r["athlete_id"] for r in done)


def test_import_page_confirms_rows(admin_client: TestClient, db: Session) -> None:
    first = _made(admin_client, {**ADULT, "phone": PHONE})
    data = _csv(HEAD, "Бойко;Ольга;05.03.1995;0501112233;")
    page = admin_client.post("/athletes/import", files={"file": ("a.csv", data, "text/csv")}).text
    assert f'data-duplicate="{first}"' in page
    line = re.search(r'name="confirm_line" value="(\d+)"', page)
    payload = re.search(r'name="payload" value="([^"]+)"', page)
    assert line and payload
    form = {"commit": "1", "payload": payload.group(1)}
    # Nothing ticked: nothing to import, and the file is still there to tick a row.
    r = admin_client.post("/athletes/import", data=form)
    assert payload.group(1) in r.text and _count(db) == 1
    # The page sends every ticked row in one field: a form may have a thousand at most.
    many = " ".join([*(str(n) for n in range(5000, 7000)), line.group(1)])
    r = admin_client.post("/athletes/import", data={**form, "confirm_line": many})
    assert 'id="import-done"' in r.text and _count(db) == 2


def test_import_of_a_coach_does_not_name_a_hidden_match(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = _club(admin_client, "Північ", [seed.coach.id])
    other = _club(admin_client, "Південь")
    hidden = _made(admin_client, {**ADULT, "phone": PHONE, "member_club": other})
    for resource in ("athlete.core", "athlete.contacts"):
        set_level(admin_client, seed, resource, "write")
    data = _csv(HEAD, "Бойко;Ольга;05.03.1995;0501112233;")
    body = _import(coach_client, data, default_club=mine)
    [row] = body["rows"]
    assert row["outcome"] == "duplicate" and row["hidden_match"] is True
    assert row["duplicates"] == [] and hidden not in str(body)


# ---- exchange packages -----------------------------------------------------------------


def test_exchange_preview_skips_a_possible_duplicate_by_default(
    admin_client: TestClient, db: Session
) -> None:
    home = _club(admin_client, "Північ")
    aid = _made(admin_client, {**ADULT, "phone": PHONE})
    package = _export(admin_client, [aid], columns=["full_name", "phone"], files=[])
    # The same phone now belongs to somebody else and the exported person is gone.
    admin_client.patch(f"{API}/{aid}", json={"phone": ""})
    admin_client.delete(f"{API}/{aid}")
    other = _made(admin_client, {**OTHER, "phone": PHONE})
    preview = _preview(admin_client, package)
    [row] = preview["rows"]
    assert row["status"] == "new" and row["default_action"] == "skip"
    assert {m["id"] for m in row["duplicates"]} == {aid, other}
    body = {
        "token": preview["token"],
        "actions": {row["source_id"]: "create"},
        "columns": ["full_name", "phone"],
        "target_member_club_id": home,
    }
    r = admin_client.post(COMMIT, json=body)
    assert r.status_code == 409 and r.json()["detail"] == "possible_duplicate"
    assert _count(db) == 2 and _confirmed(db) == []
    r = admin_client.post(COMMIT, json={**body, "confirm_duplicates": [row["confirm_token"]]})
    assert r.status_code == 200 and r.json()["created"] == 1, r.text
    found = {i for e in _confirmed(db) for i in e.changes["duplicate_of"]}
    assert found == {aid, other}


def test_exchange_warns_about_two_rows_of_one_package(
    admin_client: TestClient, db: Session, tmp_path: Path, template_db: Path
) -> None:
    """Two siblings with one phone, neither in the club yet: the second row says so."""
    ids = [_made(admin_client, {**ADULT, "phone": PHONE})]
    ids.append(_made(admin_client, {**OTHER, "phone": PHONE}, confirm_duplicate="true"))
    package = _export(admin_client, ids, columns=["full_name", "phone"], files=[])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        preview = _preview(b, package)
        plain, doubtful = sorted(preview["rows"], key=lambda r: len(r["same_rows"]))
        assert plain["default_action"] == "create" and plain["confirm_token"] == ""
        assert doubtful["default_action"] == "skip" and doubtful["duplicates"] == []
        assert doubtful["same_rows"] == [" ".join(plain["name"].split()[:2])]
        form = {
            "token": preview["token"],
            "target_member_club_id": target,
            "columns": ["full_name", "phone"],
            **{f"action_{r['source_id']}": "create" for r in preview["rows"]},
        }
        page = b.post("/exchange/import/commit", data=form)
        assert page.status_code == 409 and "data-same-rows" in page.text
        assert _count(session) == 0
        # An athlete added after the preview is a new question for the same form.
        late = {"last_name": "Пізній", "first_name": "Іван", "birth_date": _birth(40)}
        form["confirm_duplicates"] = doubtful["confirm_token"]
        added = _made(b, {**late, "phone": PHONE})
        page = b.post("/exchange/import/commit", data=form)
        assert page.status_code == 409 and f'data-duplicate="{added}"' in page.text
        assert _count(session) == 1 and _confirmed(session) == []
        shown = re.search(r'name="confirm_duplicates" value="([0-9a-f ]+)"', page.text)
        assert shown
        form["confirm_duplicates"] = shown.group(1)
        assert b.post("/exchange/import/commit", data=form).status_code == 200
        assert _count(session) == 3 and len(_confirmed(session)) == 2


def test_exchange_preview_of_a_coach_does_not_name_a_hidden_match(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = _club(admin_client, "Північ", [seed.coach.id])
    other = _club(admin_client, "Південь")
    aid = _made(admin_client, {**ADULT, "phone": PHONE, "member_club": mine})
    package = _export(admin_client, [aid], columns=["full_name", "phone"], files=[])
    admin_client.patch(f"{API}/{aid}", json={"phone": "", "last_name": "Інакший"})
    hidden = _made(admin_client, {**OTHER, "phone": PHONE, "member_club": other})
    for resource in ("athlete.core", "athlete.contacts", "exchange"):
        set_level(admin_client, seed, resource, "write")

    def preview() -> Any:
        return coach_client.post(
            "/api/v1/exchange/import/preview",
            files={"file": ("p.gce", package, "application/octet-stream")},
            data={"passphrase": PASS},
        )

    r = preview()
    [row] = r.json()["rows"]
    assert row["hidden_match"] is True and row["duplicates"] == [] and row["confirm_token"]
    assert hidden not in r.text and "Мельник" not in r.text
    # The row matches the coach's own athlete: the same for creating another one from it.
    back = {"phone": PHONE, "last_name": ADULT["last_name"]}
    r = admin_client.patch(f"{API}/{aid}", json=back, params={"confirm_duplicate": "true"})
    assert r.status_code == 200, r.text
    r = preview()
    [row] = r.json()["rows"]
    assert row["match_id"] == aid and row["hidden_match"] is False
    assert row["create_hidden_match"] is True and row["create_duplicates"] == []
    assert hidden not in r.text and "Мельник" not in r.text


# ---- the change log --------------------------------------------------------------------


def test_the_log_says_it_in_words(admin_client: TestClient) -> None:
    first = _made(admin_client, {**ADULT, "phone": PHONE})
    second = _made(admin_client, {**OTHER, "phone": PHONE}, confirm_duplicate="true")
    page = admin_client.get("/admin/audit", params={"action": "duplicate_confirmed"}).text
    assert "Підтверджено: не дублікат" in page and "Підтверджено, що це інша людина" in page
    assert "Шевченко Тарас" in page and "телефон" in page
    assert first != second
