"""Club options: the store, who may change it, the audit trail, the cache, the settings
page and the API."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from sqlalchemy import event, insert, select, update
from sqlalchemy.orm import Session

from app.core import i18n, options, timezones
from app.core.auth.deps import ActorDep
from app.core.context import Actor
from app.core.db import get_db, utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, Club, ClubOptionValue, Role, User
from app.core.options import ClubOptions, OptionKind
from app.core.rbac.service import PermissionDenied
from app.core.web.templating import PageDep, templates
from tests.api.conftest_b import disable_module
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, page_csrf, web_login

API = "/api/v1/admin/options"
PAGE = "/admin/options"
ZONE = "core.timezone"


@pytest.fixture(autouse=True)
def _clean_options(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Nothing cached from another test, and the installation in Kyiv whatever the
    machine's own ``.env`` says."""
    monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone="Europe/Kyiv"))
    options.reset_cache()
    yield
    options.reset_cache()


def _put(client: TestClient, key: str, value: Any, expect: int = 200) -> Any:
    r = client.put(API, json={"key": key, "value": value})
    assert r.status_code == expect, r.text
    return r.json()


def _listed(client: TestClient) -> dict[str, dict[str, Any]]:
    r = client.get(API)
    assert r.status_code == 200, r.text
    return {o["key"]: o for o in r.json()}


def _read(club_id: str, key: str) -> Any:
    """What another request reads: a session of its own, through the cache."""
    with get_db().session() as session:
        return ClubOptions(session, club_id).get(key)


def _stored(db: Session, club_id: str) -> dict[str, Any]:
    db.expire_all()
    rows = db.scalars(select(ClubOptionValue).where(ClubOptionValue.club_id == club_id))
    return {r.key: r.value for r in rows}


def _admin(seed: Seed) -> Actor:
    return Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)


def _other_club(db: Session) -> tuple[Club, User]:
    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.flush()
    return other, add_user(db, other, "admin2", ADMIN_PASSWORD, Role.ADMIN)


def _row(html: str, key: str) -> str:
    """The part of the page about one option."""
    start = html.index(f'data-option="{key}"')
    return html[start : html.index("</li>", start)]


def _headings(html: str) -> list[str]:
    """The headings the options stand under, in the order of the page."""
    return re.findall(r"data-option-group>\s*<h2[^>]*>([^<]+)</h2>", html)


# ---- declarations of the installed modules --------------------------------------------------


def test_every_declared_option_is_complete(app: FastAPI) -> None:
    """Over the real registry: keys are unique (``declared`` raises otherwise), every
    text is translated, every default is a value of its option."""
    t = i18n.get_translator("uk")
    found = options.declared()
    assert ZONE in found and found[ZONE].module is None
    assert found["sample.flag"].module == "sample"  # contributed through "club.option"
    for declared in found.values():
        o = declared.option
        for key in (o.label_key, o.hint_key, o.group):
            assert t.has(key), f"{o.key}: no text for {key}"
        assert o.accepts(o.default_value()), o.key
        if o.kind is OptionKind.CHOICE:
            choices = o.choice_list()
            assert len({c.value for c in choices}) == len(choices) > 1, o.key
            for c in choices:
                assert all(t.has(k) for k in (c.label_key, c.group_key) if k), (o.key, c.value)


# ---- reading and writing --------------------------------------------------------------------


def test_defaults_then_a_value_of_every_kind(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    club = seed.club.id
    svc = ClubOptions(db, club)
    assert svc.get(ZONE) == "Europe/Kyiv"  # the installation's zone
    assert svc.get("sample.flag") is False and svc.get("sample.limit") == 5
    assert svc.get("sample.mode") == "list" and svc.get("sample.note") == ""
    with pytest.raises(KeyError):  # nobody declared it: a mistake in the code
        svc.get("sample.nothing")
    assert _stored(db, club) == {}

    listed = _listed(admin_client)
    assert list(listed) == [ZONE, "sample.flag", "sample.limit", "sample.mode", "sample.note"]
    zone = listed[ZONE]
    assert zone["kind"] == "choice" and zone["value"] == zone["default"] == "Europe/Kyiv"
    assert zone["is_default"] is True
    assert zone["label"] == "Часовий пояс клубу" and zone["group"] == "Загальні"
    assert zone["hint"].endswith("Діє на всіх користувачів клубу.")
    names = [c["value"] for c in zone["choices"]]
    assert names[0] == "Europe/Kyiv" and "America/New_York" in names and len(names) > 300
    assert {c["group"] for c in zone["choices"]} == {"Найближчі", "Усі часові пояси"}
    assert listed["sample.limit"]["min"] == 1 and listed["sample.limit"]["max"] == 10
    assert listed["sample.note"]["max_length"] == 20
    assert [c["label"] for c in listed["sample.mode"]["choices"]] == ["Списком", "Картками"]

    assert _put(admin_client, ZONE, "Europe/Warsaw")["value"] == "Europe/Warsaw"
    assert _put(admin_client, "sample.flag", True)["value"] is True
    assert _put(admin_client, "sample.limit", "7")["value"] == 7  # a form sends text
    assert _put(admin_client, "sample.mode", "cards")["value"] == "cards"
    answer = _put(admin_client, "sample.note", "  привіт  ")
    assert answer["value"] == "привіт" and answer["is_default"] is False
    expected = {
        ZONE: "Europe/Warsaw",
        "sample.flag": True,
        "sample.limit": 7,
        "sample.mode": "cards",
        "sample.note": "привіт",
    }
    assert _stored(db, club) == expected
    assert {k: _read(club, k) for k in expected} == expected
    assert {k: o["value"] for k, o in _listed(admin_client).items()} == expected


def test_bad_values_are_refused_with_the_reason(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    cases = [
        (ZONE, "Mars/Olympus", "admin.options.error.choice", "Оберіть значення зі списку."),
        (ZONE, "Europe/Kiev", "admin.options.error.choice", "Оберіть значення зі списку."),
        (ZONE, 2, "admin.options.error.choice", "Оберіть значення зі списку."),
        ("sample.mode", "grid", "admin.options.error.choice", "Оберіть значення зі списку."),
        ("sample.limit", 11, "admin.options.error.int", "Введіть ціле число від 1 до 10."),
        ("sample.limit", "abc", "admin.options.error.int", "Введіть ціле число від 1 до 10."),
        ("sample.limit", 2.5, "admin.options.error.int", "Введіть ціле число від 1 до 10."),
        ("sample.limit", True, "admin.options.error.int", "Введіть ціле число від 1 до 10."),
        ("sample.note", "x" * 21, "admin.options.error.text", "Текст задовгий (до 20 символів)."),
        ("sample.note", ["a"], "validation.invalid_choice", "Недопустиме значення."),
        ("sample.flag", "maybe", "validation.invalid_choice", "Недопустиме значення."),
    ]
    for key, value, error, message in cases:
        detail = _put(admin_client, key, value, expect=422)["detail"]
        assert detail == {"errors": {"value": error}, "message": message}, (key, value)
    assert _stored(db, seed.club.id) == {}
    # A key nobody declared is not a bad value: there is no such option.
    _put(admin_client, "sample.nothing", 1, expect=404)
    assert admin_client.delete(f"{API}/sample.nothing").status_code == 404


def test_the_default_is_no_row(admin_client: TestClient, seed: Seed, db: Session) -> None:
    club = seed.club.id
    _put(admin_client, "sample.limit", 7)
    _put(admin_client, ZONE, "Europe/Warsaw")
    assert _stored(db, club) == {"sample.limit": 7, ZONE: "Europe/Warsaw"}
    # Choosing the default again removes the row...
    answer = _put(admin_client, "sample.limit", 5)
    assert answer["value"] == 5 and answer["is_default"] is True
    assert _stored(db, club) == {ZONE: "Europe/Warsaw"}
    # ...and so does the reset.
    assert admin_client.delete(f"{API}/{ZONE}").status_code == 204
    assert _stored(db, club) == {}
    assert _read(club, ZONE) == "Europe/Kyiv" and _listed(admin_client)[ZONE]["is_default"]
    assert admin_client.delete(f"{API}/{ZONE}").status_code == 204  # nothing to remove: fine


# ---- who may ------------------------------------------------------------------------------


def test_only_administrators_of_the_club(
    app: FastAPI,
    client: TestClient,
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
) -> None:
    club = seed.club.id
    form = {"key": ZONE, "value": "Europe/Warsaw"}
    # A coach.
    assert coach_client.get(API).status_code == 403
    assert coach_client.put(API, json=form).status_code == 403
    assert coach_client.delete(f"{API}/{ZONE}").status_code == 403
    assert coach_client.get(PAGE).status_code == 403
    assert coach_client.post(PAGE, data=form).status_code == 403
    assert coach_client.post(f"{PAGE}/reset", data={"key": ZONE}).status_code == 403
    assert f'href="{PAGE}"' not in coach_client.get("/").text
    # An account of an athlete (a personal cabinet).
    kid = _athlete(admin_client, "Допитливий", _born(20))
    cabinet = _join(app, _invite(admin_client, kid, "self")["url"], "curious")
    assert cabinet.get(API).status_code == 403
    assert cabinet.put(API, json=form).status_code == 403
    assert cabinet.delete(f"{API}/{ZONE}").status_code == 403
    assert cabinet.get(PAGE).status_code == 403
    assert cabinet.post(PAGE, data=form).status_code == 403
    # Nobody signed in.
    assert client.get(API).status_code == 401
    assert client.put(API, json=form).status_code in (401, 403)
    r = client.get(PAGE, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert client.post(PAGE, data=form, follow_redirects=False).status_code in (303, 403)

    # The service refuses by itself, whoever calls it.
    svc = ClubOptions(db, club)
    coach = Actor(seed.coach.id, "Coach", club, Role.COACH)
    athlete = Actor("someone", "Athlete", club, Role.ATHLETE)
    stranger = Actor("stranger", "Admin elsewhere", "another-club", Role.ADMIN, is_superadmin=True)
    for actor in (coach, athlete, stranger, Actor(None, "system", None, None)):
        with pytest.raises(PermissionDenied):
            svc.set(ZONE, "Europe/Warsaw", actor)
        with pytest.raises(PermissionDenied):
            svc.reset(ZONE, actor)
    assert _stored(db, club) == {}
    assert _read(club, ZONE) == "Europe/Kyiv"


def test_a_club_neither_reads_nor_sets_another_clubs_value(
    app: FastAPI, admin_client: TestClient, seed: Seed, db: Session
) -> None:
    other, other_admin = _other_club(db)
    with TestClient(app) as second:
        web_login(second, "admin2", ADMIN_PASSWORD)
        _put(admin_client, ZONE, "Europe/Warsaw")
        _put(admin_client, "sample.limit", 9)
        # The other club still has the defaults, in the API and in the store.
        theirs = _listed(second)
        assert theirs[ZONE]["value"] == "Europe/Kyiv" and theirs["sample.limit"]["value"] == 5
        assert _read(other.id, ZONE) == "Europe/Kyiv"
        # Its own choice does not touch the first club.
        _put(second, ZONE, "Europe/Berlin")
        assert second.delete(f"{API}/sample.limit").status_code == 204
    assert _stored(db, seed.club.id) == {ZONE: "Europe/Warsaw", "sample.limit": 9}
    assert _stored(db, other.id) == {ZONE: "Europe/Berlin"}
    assert _read(seed.club.id, ZONE) == "Europe/Warsaw" and _read(other.id, ZONE) == "Europe/Berlin"
    # An administrator of one club is nobody in the store of the other.
    with pytest.raises(PermissionDenied):
        ClubOptions(db, other.id).set(ZONE, "Europe/Rome", _admin(seed))
    with pytest.raises(PermissionDenied):
        actor = Actor(other_admin.id, "Admin2", other.id, Role.ADMIN)
        ClubOptions(db, seed.club.id).reset(ZONE, actor)


def test_every_change_is_in_the_audit_log(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    _put(admin_client, ZONE, "Europe/Warsaw")
    _put(admin_client, ZONE, "Europe/Berlin")
    _put(admin_client, ZONE, "Europe/Berlin")  # the same again: nothing changed, no entry
    assert admin_client.delete(f"{API}/{ZONE}").status_code == 204
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "club_option").order_by(AuditLog.created_at)
    ).all()
    assert [r.action for r in rows] == ["create", "update", "purge"]
    assert {(r.club_id, r.actor_id) for r in rows} == {(seed.club.id, seed.admin.id)}
    created, changed, removed = (r.changes or {} for r in rows)
    assert created["key"] == [None, ZONE] and created["value"] == [None, "Europe/Warsaw"]
    assert changed == {"value": ["Europe/Warsaw", "Europe/Berlin"]}
    assert removed["key"] == [ZONE, None] and removed["value"] == ["Europe/Berlin", None]
    assert len({r.entity_id for r in rows}) == 1  # one row of the store all along
    # The administrator reads it on the audit page, under a name in plain words.
    journal = admin_client.get("/admin/audit?entity_type=club_option").text
    assert "Параметр клубу" in journal
    assert "Europe/Warsaw" in journal and "Europe/Berlin" in journal


# ---- options of a module that is switched off -----------------------------------------------


def test_options_of_a_switched_off_module(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    club = seed.club.id
    _put(admin_client, "sample.limit", 7)
    disable_module(admin_client, "sample")
    # Not listed, not on the page, not settable, not resettable.
    assert list(_listed(admin_client)) == [ZONE]
    page = admin_client.get(PAGE).text
    assert f'data-option="{ZONE}"' in page and 'data-option="sample.limit"' not in page
    assert _headings(page) == ["Загальні"]
    _put(admin_client, "sample.limit", 3, expect=404)
    assert admin_client.delete(f"{API}/sample.limit").status_code == 404
    token = page_csrf(admin_client, PAGE)
    form = {"key": "sample.limit", "value": "3", "csrf_token": token}
    assert admin_client.post(PAGE, data=form).status_code == 404
    assert admin_client.post(f"{PAGE}/reset", data=form).status_code == 404
    with pytest.raises(KeyError):
        ClubOptions(db, club).set("sample.limit", 3, _admin(seed))
    # What was stored is kept, and counts again when the module is back.
    assert _stored(db, club) == {"sample.limit": 7}
    r = admin_client.put(
        "/api/v1/admin/modules", json={"module": "sample", "role": "*", "enabled": True}
    )
    assert r.status_code == 204, r.text
    assert _listed(admin_client)["sample.limit"]["value"] == 7


# ---- the cache ------------------------------------------------------------------------------


def test_reading_costs_one_query_per_club_and_then_none(app: FastAPI, seed: Seed) -> None:
    club = seed.club.id
    seen: list[str] = []

    def watch(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if "club_option" in statement:
            seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", watch)
    try:
        assert _read(club, "sample.limit") == 5
        assert len(seen) == 1
        # Other options of the club, other sessions: all from the same answer.
        assert _read(club, ZONE) == "Europe/Kyiv" and _read(club, "sample.flag") is False
        assert _read(club, "sample.limit") == 5
        assert options.cached_value(club, ZONE) == "Europe/Kyiv"
        assert len(seen) == 1
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    assert options.cached_value("a-club-nobody-asked-about", ZONE) is None


def test_a_change_is_seen_at_once_and_only_when_committed(app: FastAPI, seed: Seed) -> None:
    club = seed.club.id
    assert _read(club, "sample.limit") == 5
    with get_db().session() as writer:
        ClubOptions(writer, club).set("sample.limit", 7, _admin(seed))
        # Not committed yet: the writer reads its own value, nobody else does, and the
        # cache does not learn it.
        assert ClubOptions(writer, club).get("sample.limit") == 7
        assert _read(club, "sample.limit") == 5
        writer.rollback()
        assert ClubOptions(writer, club).get("sample.limit") == 5
        assert _read(club, "sample.limit") == 5

        ClubOptions(writer, club).set("sample.limit", 8, _admin(seed))
        assert _read(club, "sample.limit") == 5  # cached again while the change waits
        writer.commit()
        # The commit drops what was cached: no waiting for the 30 seconds.
        assert _read(club, "sample.limit") == 8
        assert ClubOptions(writer, club).get("sample.limit") == 8


def test_a_change_from_another_process_is_seen_after_30_seconds(
    app: FastAPI, seed: Seed, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    club = seed.club.id
    now = [1000.0]
    monkeypatch.setattr(options, "_monotonic", lambda: now[0])
    assert options.CACHE_SECONDS == 30
    assert _read(club, "sample.limit") == 5
    # Another process (the command line, a second worker) writes: nobody tells this one.
    row = {"id": new_id(), "club_id": club, "key": "sample.limit", "value": 9}
    db.execute(insert(ClubOptionValue).values(updated_at=utcnow(), **row))
    db.commit()
    assert _read(club, "sample.limit") == 5
    now[0] += 29.9
    assert _read(club, "sample.limit") == 5
    now[0] += 0.2
    assert _read(club, "sample.limit") == 9
    # Tests (and a new application) can forget everything at once.
    db.execute(update(ClubOptionValue).where(ClubOptionValue.club_id == club).values(value=3))
    db.commit()
    assert _read(club, "sample.limit") == 9
    options.reset_cache()
    assert _read(club, "sample.limit") == 3


def test_a_stored_value_the_option_does_not_accept_is_the_default(
    admin_client: TestClient, seed: Seed, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """A row edited by hand, or a choice a later version removed, breaks nothing."""
    club = seed.club.id
    bad = {"sample.limit": 99, "sample.mode": "grid", "sample.flag": "yes", "sample.note": 5}
    for key, value in bad.items():
        row = {"id": new_id(), "club_id": club, "key": key, "value": value}
        db.execute(insert(ClubOptionValue).values(updated_at=utcnow(), **row))
    db.commit()
    with caplog.at_level(logging.WARNING, logger="app.core.options"):
        for _ in range(2):
            assert _read(club, "sample.limit") == 5 and _read(club, "sample.mode") == "list"
            assert _read(club, "sample.flag") is False and _read(club, "sample.note") == ""
            options.reset_cache(club)  # read again from the table: no second warning
    warned = [r.getMessage() for r in caplog.records if "is not valid" in r.getMessage()]
    assert len(warned) == 4 and all(club in message for message in warned)
    # The page works, offers the reset, and the reset removes the bad row.
    listed = _listed(admin_client)
    assert listed["sample.limit"]["value"] == 5 and listed["sample.limit"]["is_default"] is False
    assert "data-option-reset" in _row(admin_client.get(PAGE).text, "sample.limit")
    assert admin_client.delete(f"{API}/sample.limit").status_code == 204
    assert "sample.limit" not in _stored(db, club)


# ---- the page -------------------------------------------------------------------------------


def test_the_page_lists_and_saves_through_the_form(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    club = seed.club.id
    html = admin_client.get(PAGE).text
    assert "Параметри клубу" in html and "які діють на весь клуб" in html
    assert _headings(html) == ["Загальні", "Тестовий модуль"]
    zone = _row(html, ZONE)
    assert "Часовий пояс клубу" in zone and "Діє на всіх користувачів клубу." in zone
    assert '<option value="Europe/Kyiv" selected>' in zone and zone.count(" selected>") == 1
    offered = re.findall(r'<option value="([^"]+)"', zone)
    assert offered[0] == "Europe/Kyiv" and "Europe/Warsaw" in offered[:20]
    assert len(offered) == len(set(offered)) > 300
    assert re.findall(r'<optgroup label="([^"]+)"', zone) == ["Найближчі", "Усі часові пояси"]
    assert "за замовчуванням" in zone and "data-option-reset" not in zone
    assert 'type="checkbox"' in _row(html, "sample.flag")
    assert 'type="number"' in _row(html, "sample.limit")
    assert 'type="text"' in _row(html, "sample.note")
    assert f'href="{PAGE}"' in html  # the tab

    # A form needs the CSRF token.
    token = page_csrf(admin_client, PAGE)
    del admin_client.headers["X-CSRF-Token"]

    def post(path: str = PAGE, **data: str) -> Any:
        return admin_client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)

    form = {"key": ZONE, "value": "Europe/Warsaw"}
    assert admin_client.post(PAGE, data=form, follow_redirects=False).status_code == 403
    assert _stored(db, club) == {}
    r = post(**form)
    assert r.status_code == 303 and r.headers["location"] == PAGE
    assert _stored(db, club) == {ZONE: "Europe/Warsaw"}
    zone = _row(admin_client.get(PAGE).text, ZONE)
    assert '<option value="Europe/Warsaw" selected>' in zone and zone.count(" selected>") == 1
    assert "data-option-reset" in zone and "data-option-default" not in zone

    # A switch: a ticked box sends its value, an unticked one sends nothing.
    assert post(key="sample.flag", value="true").status_code == 303
    assert _read(club, "sample.flag") is True
    assert " checked" in _row(admin_client.get(PAGE).text, "sample.flag")
    assert post(key="sample.flag").status_code == 303
    assert _read(club, "sample.flag") is False and "sample.flag" not in _stored(db, club)

    # A refused value: the page again, the reason under the field, what was typed in it.
    r = post(key="sample.limit", value="99")
    assert r.status_code == 422
    limit = _row(r.text, "sample.limit")
    assert "Введіть ціле число від 1 до 10." in limit and 'value="99"' in limit
    assert "Введіть ціле число" not in _row(r.text, "sample.note")
    assert "sample.limit" not in _stored(db, club)
    assert post(key="sample.nothing", value="1").status_code == 404

    # The reset brings the default back.
    r = post(f"{PAGE}/reset", key=ZONE)
    assert r.status_code == 303 and r.headers["location"] == PAGE
    assert _stored(db, club) == {}
    assert "data-option-default" in _row(admin_client.get(PAGE).text, ZONE)
    assert post(f"{PAGE}/reset", key="sample.nothing").status_code == 404


def test_a_change_on_the_page_answers_with_the_option_alone(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """With scripts the form is sent on change and only the changed option is redrawn."""
    htmx = {"HX-Request": "true"}
    r = admin_client.post(PAGE, data={"key": "sample.limit", "value": "8"}, headers=htmx)
    assert r.status_code == 200 and "<html" not in r.text
    assert r.text.lstrip().startswith("<li") and r.text.count("data-option=") == 1
    assert 'value="8"' in r.text and "data-option-reset" in r.text
    assert "toast" in r.headers["HX-Trigger"] and r.headers["HX-Trigger"].isascii()
    assert _stored(db, seed.club.id) == {"sample.limit": 8}

    r = admin_client.post(PAGE, data={"key": "sample.note", "value": "x" * 21}, headers=htmx)
    assert r.status_code == 422 and "<html" not in r.text
    assert "Текст задовгий (до 20 символів)." in r.text and "HX-Trigger" not in r.headers
    assert _stored(db, seed.club.id) == {"sample.limit": 8}

    r = admin_client.post(f"{PAGE}/reset", data={"key": "sample.limit"}, headers=htmx)
    assert r.status_code == 200 and r.text.count("data-option=") == 1
    assert 'value="5"' in r.text and "data-option-default" in r.text
    assert _stored(db, seed.club.id) == {}


# ---- templates ------------------------------------------------------------------------------


def test_templates_and_pages_read_options(
    app: FastAPI, client: TestClient, admin_client: TestClient, coach_client: TestClient
) -> None:
    source = (
        '{% if option("sample.flag") %}on{% else %}off{% endif %}'
        '|{{ option("sample.limit") }}|{{ option("core.timezone") }}'
    )

    @app.get("/probe-options")
    def probe(page: PageDep, actor: ActorDep) -> HTMLResponse:
        html = templates().env.from_string(source).render(page.context())
        return HTMLResponse(f"{html}|{page.option('sample.mode')}")

    @app.get("/probe-public")  # nobody is signed in: the declared defaults
    def public_probe(page: PageDep) -> HTMLResponse:
        return HTMLResponse(templates().env.from_string(source).render(page.context()))

    assert admin_client.get("/probe-options").text == "off|5|Europe/Kyiv|list"
    _put(admin_client, "sample.flag", True)
    _put(admin_client, "sample.limit", 3)
    _put(admin_client, "sample.mode", "cards")
    _put(admin_client, ZONE, "Europe/Rome")
    # Everybody of the club reads the value, not only who may change it.
    for member in (admin_client, coach_client):
        assert member.get("/probe-options").text == "on|3|Europe/Rome|cards"
    assert client.get("/probe-public").text == "off|5|Europe/Kyiv"

    @app.get("/probe-unknown")
    def unknown(page: PageDep, actor: ActorDep) -> HTMLResponse:
        return HTMLResponse(str(page.option("sample.nothing")))

    with pytest.raises(KeyError):
        admin_client.get("/probe-unknown")
