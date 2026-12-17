"""Documents and consents of the athlete profile (spec 2.9, task P2): the tiles, their
status rule, the notes, the actions by permission and who sees the block at all."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jinja2 import pass_context
from markupsafe import Markup
from sqlalchemy.orm import Session

from app.core.i18n import load_catalog
from app.core.web.templating import Page, templates
from app.modules.athletes import documents
from app.modules.athletes.models import Athlete
from tests.api.conftest_b import athlete, club, set_level
from tests.conftest import Seed, club_day
from tests.unit.test_i18n import LOCALE_DIRS

TODAY = club_day()
DOC_NO = "ЖЖЖЮЮЮ"  # a document number of letters: never a part of an id


@pytest.fixture(autouse=True)
def doc_tiles(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The profile route passes ``doc_tiles`` once P1 wires it in; until then the same
    call is made here, exactly as the route will make it. Tests named ``*fallback*``
    see the page as the route renders it today."""
    if "fallback" in request.node.name:
        yield
        return
    original = Page.render

    def render(self: Page, name: str, *args: Any, **extra: Any) -> Any:
        if name == "athletes/profile.html" and "doc_tiles" not in extra:
            extra["doc_tiles"] = documents.tiles(
                extra["a"], extra["v"], extra["pending"], extra["today"]
            )
        return original(self, name, *args, **extra)

    monkeypatch.setattr(Page, "render", render)
    yield


# ---- the tiles without HTTP ------------------------------------------------------------


def _a(**kw: Any) -> Any:
    fields = {
        "id": "A1",
        "deleted_at": None,
        "id_doc_type": None,
        "id_doc_number": None,
        "id_doc_valid_until": None,
        "birth_cert_number": None,
        "sport_passport_number": None,
        "sport_passport_issued_on": None,
        "consent_given": False,
        "consent_date": None,
        "consent_doc_key": None,
    }
    return SimpleNamespace(**{**fields, **kw})


def _v(identity: bool = True, docs: bool = True, minor: bool = False) -> Any:
    return SimpleNamespace(can_identity=identity, can_documents=docs, minor=minor)


def _cr(payload: dict[str, Any], entity_id: str = "A1", status: str = "pending") -> Any:
    cr = SimpleNamespace(
        id="CR1", entity_type="athlete", entity_id=entity_id, payload=payload, status=status
    )
    return SimpleNamespace(cr=cr)


def _by_key(a: Any, v: Any = None, pending: list[Any] | None = None) -> dict[str, Any]:
    return {t.key: t for t in documents.tiles(a, v or _v(), pending or [], TODAY)}


def _notes(t: Any) -> list[str]:
    return [n.text.key for n in t.notes]


def _acts(t: Any) -> list[str]:
    return [x.key for x in t.actions]


def test_nothing_saved_is_missing_with_the_enter_actions() -> None:
    tiles = documents.tiles(_a(), _v(), [], TODAY)
    assert [t.key for t in tiles] == ["identity", "sport_passport", "consent"]
    for t in tiles:
        assert t.status == "missing" and t.tone == "muted" and t.icon == "x"
        assert [f.key for f in t.facts] == ["athletes.doc.none"] and not t.notes
    ident, passport, consent = tiles
    assert ident.status_key == "athletes.doc.status.missing.m"
    assert _acts(ident) == _acts(passport) == ["enter"]
    assert consent.status_key == "athletes.consent_missing"
    assert _acts(consent) == ["form", "enter"]


def test_present_documents_and_their_facts() -> None:
    a = _a(
        id_doc_type="id_card",
        id_doc_number=DOC_NO,
        id_doc_valid_until=TODAY + timedelta(days=400),
        sport_passport_number=DOC_NO,
        sport_passport_issued_on=TODAY - timedelta(days=90),
        consent_given=True,
        consent_date=TODAY - timedelta(days=10),
        consent_doc_key="k",
    )
    t = _by_key(a)
    assert all(x.status == "present" and x.tone == "success" for x in t.values())
    assert t["identity"].status_key == "athletes.doc.status.present.m"
    assert [(f.key, f.date) for f in t["identity"].facts] == [
        ("athletes.id_doc_type.id_card", None),
        ("athletes.doc.valid_until", a.id_doc_valid_until),
    ]
    assert [f.key for f in t["sport_passport"].facts] == [
        "athletes.doc.issued",
        "athletes.doc.no_expiry",
    ]
    assert t["consent"].status_key == "athletes.consent_recorded"
    assert [f.key for f in t["consent"].facts] == ["athletes.doc.issued", "athletes.doc.no_expiry"]
    assert _acts(t["identity"]) == ["details", "change"]
    assert _acts(t["consent"]) == ["scan", "change"]
    assert t["consent"].actions[0].new_tab
    assert not any(x.notes for x in t.values())


def test_birth_certificate_stands_for_the_identity_document() -> None:
    t = _by_key(_a(birth_cert_number=DOC_NO))["identity"]
    assert t.status == "present"
    assert [f.key for f in t.facts] == ["athletes.identity.birth_cert", "athletes.doc.no_expiry"]


@pytest.mark.parametrize(
    ("days", "status", "note", "n"),
    [
        (31, "present", None, None),
        (30, "present", "athletes.doc.expires_in", 30),
        (12, "present", "athletes.doc.expires_in", 12),
        (0, "present", "athletes.doc.expires_today", None),
        (-1, "expired", "athletes.doc.expired_note", None),
    ],
)
def test_validity_of_the_identity_document(
    days: int, status: str, note: str | None, n: int | None
) -> None:
    until = TODAY + timedelta(days=days)
    t = _by_key(_a(id_doc_number=DOC_NO, id_doc_valid_until=until))["identity"]
    assert t.status == status
    assert _notes(t) == ([note] if note else [])
    if note == "athletes.doc.expires_in":
        assert t.notes[0].text.n == n and t.notes[0].tone == "amber"
    if status == "expired":
        assert t.tone == "danger" and t.icon == "alert"
        assert t.notes[0].tone == "rose" and t.notes[0].text.date == until


def test_pending_request_status_rule() -> None:
    pend = [_cr({"id_doc_number": DOC_NO, "sport_passport_number": DOC_NO, "consent_given": True})]
    # nothing saved + pending -> unconfirmed
    t = _by_key(_a(), pending=pend)
    for key in ("identity", "sport_passport", "consent"):
        assert t[key].status == "unconfirmed" and t[key].tone == "warning"
        assert t[key].status_key == "athletes.doc.status.unconfirmed"
        assert "athletes.doc.pending" in _notes(t[key]) and t[key].change_id == "CR1"
        assert "pending" in _acts(t[key]) and "enter" not in _acts(t[key])
    assert t["identity"].actions[0].href == "/changes/CR1"
    # present + pending -> present with the note; "change" becomes "open the request"
    t = _by_key(_a(id_doc_number=DOC_NO), pending=pend)["identity"]
    assert t.status == "present" and _notes(t) == ["athletes.doc.pending"]
    assert _acts(t) == ["details", "pending"]
    # expired + pending -> unconfirmed
    a = _a(id_doc_number=DOC_NO, id_doc_valid_until=TODAY - timedelta(days=3))
    t = _by_key(a, pending=pend)["identity"]
    assert t.status == "unconfirmed" and "athletes.doc.pending" in _notes(t)


def test_unrelated_requests_do_not_count() -> None:
    other = [
        _cr({"nickname": "x"}),  # no field of a tile
        _cr({"id_doc_number": DOC_NO}, entity_id="A2"),  # another athlete
        _cr({"id_doc_number": DOC_NO}, status="approved"),
    ]
    t = _by_key(_a(), pending=other)
    assert {x.status for x in t.values()} == {"missing"}
    # a request on the consent only marks the consent tile
    t = _by_key(_a(), pending=[_cr({"consent_doc": "k"})])
    assert t["consent"].status == "unconfirmed" and t["identity"].status == "missing"


def test_minor_without_consent_and_consent_without_scan() -> None:
    t = _by_key(_a(), _v(minor=True))["consent"]
    assert _notes(t) == ["athletes.doc.required_minor"] and t.notes[0].tone == "rose"
    assert _notes(_by_key(_a(), _v(minor=False))["consent"]) == []
    t = _by_key(_a(consent_given=True))["consent"]
    assert [f.key for f in t.facts] == [
        "athletes.doc.no_date",
        "athletes.doc.no_expiry",
        "athletes.doc.no_scan",
    ]
    assert _acts(t) == ["scan_add", "form"] and all(x.edit for x in t.actions)


def test_visibility_and_trash() -> None:
    assert [t.key for t in documents.tiles(_a(), _v(identity=False), [], TODAY)] == ["consent"]
    assert [t.key for t in documents.tiles(_a(), _v(docs=False), [], TODAY)] == [
        "identity",
        "sport_passport",
    ]
    assert documents.tiles(_a(), _v(False, False), [], TODAY) == []
    gone = _a(deleted_at=TODAY, id_doc_number=DOC_NO, consent_given=True)
    assert all(t.actions == () for t in documents.tiles(gone, _v(), [], TODAY))
    # the route passes the date as an ISO string
    assert documents.tiles(_a(), _v(), [], TODAY.isoformat())[0].status == "missing"


def test_every_key_of_the_tiles_is_in_the_catalog() -> None:
    catalog = load_catalog("uk", LOCALE_DIRS)
    a = _a(
        id_doc_type="foreign",
        id_doc_number=DOC_NO,
        id_doc_valid_until=TODAY + timedelta(days=5),
        consent_given=True,
    )
    cases = [
        documents.tiles(a, _v(minor=True), [], TODAY),
        documents.tiles(_a(), _v(minor=True), [_cr({"id_doc_number": "x"})], TODAY),
        documents.tiles(
            _a(id_doc_number=DOC_NO, id_doc_valid_until=date(2000, 1, 1)), _v(), [], TODAY
        ),
    ]
    keys: set[str] = set()
    for tiles in cases:
        for t in tiles:
            keys |= {t.title_key, t.status_key, *(f.key for f in t.facts)}
            keys |= {n.text.key for n in t.notes} | {x.label_key for x in t.actions}
    plural = {k for k in keys if k + ".one" in catalog}
    assert not {k for k in keys - plural if k not in catalog}


# ---- the page ----------------------------------------------------------------------------

TILE = re.compile(r'data-doc-tile="([a-z_]+)" data-doc-status="([a-z]+)"')


def _page(client: TestClient, athlete_id: str) -> str:
    r = client.get(f"/athletes/{athlete_id}")
    assert r.status_code == 200, r.text
    return r.text


def _grid(html: str) -> str:
    return html.split('<ul class="doc-grid')[1].split("</ul>")[0]


def _tile(html: str, key: str) -> str:
    return _grid(html).split(f'data-doc-tile="{key}"')[1].split("</li>")[0]


def _fill(client: TestClient, athlete_id: str, **fields: Any) -> None:
    r = client.patch(f"/api/v1/athletes/{athlete_id}", json=fields)
    assert r.status_code == 200, r.text


def test_admin_sees_three_tiles_and_the_details(admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Документ", None)
    until = TODAY + timedelta(days=12)
    _fill(
        admin_client,
        aid,
        id_doc_type="id_card",
        id_doc_number=DOC_NO,
        id_doc_valid_until=until.isoformat(),
        consent_given=True,
    )
    html = _page(admin_client, aid)
    assert 'id="documents"' in html and "Документи та згоди" in html
    assert TILE.findall(html) == [
        ("identity", "present"),
        ("sport_passport", "missing"),
        ("consent", "present"),
    ]
    ident = _tile(html, "identity")
    assert "Особистий документ" in ident and "Наявний" in ident and "ID-картка" in ident
    assert "Закінчується через" in ident and "днів" in ident
    assert 'href="#doc-details"' in ident and f'href="/athletes/{aid}/edit#g-identity"' in ident
    passport = _tile(html, "sport_passport")
    assert "Відсутній" in passport and "Дані не внесено" in passport and "Внести дані" in passport
    consent = _tile(html, "consent")
    assert "Згода: наявна" in consent and "скан не додано" in consent
    assert "Додати скан" in consent and "data-consent-form" in consent
    # numbers are kept for the details, never on a tile
    assert DOC_NO not in _grid(html)
    details = html.split("data-doc-details")[1].split("</details>")[0]
    assert DOC_NO in details and "Реквізити документів" in html
    assert re.search(r'<details id="doc-details"[^>]*\bopen\b', html) is None


def test_expired_document(admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Прострочений", None)
    gone = TODAY - timedelta(days=2)
    _fill(admin_client, aid, id_doc_number=DOC_NO, id_doc_valid_until=gone.isoformat())
    html = _page(admin_client, aid)
    tile = _tile(html, "identity")
    assert ("identity", "expired") in TILE.findall(html)
    assert "Прострочений" in tile and "Строк дії минув" in tile and "badge-danger" in tile


def test_minor_without_consent_is_flagged(admin_client: TestClient, db: Session) -> None:
    aid = athlete(admin_client, "Малий", None)
    row = db.get(Athlete, aid)
    assert row is not None
    row.birth_date = TODAY.replace(year=TODAY.year - 10, day=1)
    db.commit()
    tile = _tile(_page(admin_client, aid), "consent")
    assert "Згода: відсутня" in tile and "Обов&#39;язково для неповнолітніх" in tile
    assert f'href="/athletes/{aid}/consent-form"' in tile and "Внести дані" in tile


def test_trash_has_no_actions(admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Кошик", None)
    _fill(admin_client, aid, consent_given=True)
    assert admin_client.delete(f"/api/v1/athletes/{aid}").status_code == 204
    html = _page(admin_client, aid)
    assert len(TILE.findall(html)) == 3 and "data-doc-action" not in html


def _coach_athlete(admin: TestClient, seed: Seed, last: str) -> str:
    home = club(admin, f"Клуб {last}", [seed.coach.id])
    return athlete(admin, last, home)


def test_coach_with_defaults_sees_no_documents(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    aid = _coach_athlete(admin_client, seed, "Тренерський")
    _fill(admin_client, aid, id_doc_number=DOC_NO, consent_given=True)
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    html = _page(coach_client, aid)
    assert 'id="documents"' not in html and "data-doc-tile" not in html
    assert "data-doc-details" not in html and DOC_NO not in html
    assert coach_client.get(f"/athletes/{aid}/consent-doc").status_code == 403


def test_coach_preset_sees_the_consent_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    aid = _coach_athlete(admin_client, seed, "Пресет")
    _fill(admin_client, aid, id_doc_number=DOC_NO, consent_given=True)
    r = admin_client.post(
        "/api/v1/admin/permissions/preset", json={"user_id": seed.coach.id, "preset": "coach"}
    )
    assert r.status_code in (200, 204), r.text
    html = _page(coach_client, aid)
    assert [k for k, _ in TILE.findall(html)] == ["consent"]
    assert "data-doc-details" not in html and "Реквізити документів" not in html
    assert DOC_NO not in html


def test_read_only_coach_sees_statuses_without_edit_actions(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    aid = _coach_athlete(admin_client, seed, "Читач")
    _fill(admin_client, aid, id_doc_number=DOC_NO)
    for res in ("athlete.core", "athlete.identity", "athlete.documents"):
        assert set_level(admin_client, seed, res, "read") == 204
    html = _page(coach_client, aid)
    assert [k for k, _ in TILE.findall(html)] == ["identity", "sport_passport", "consent"]
    assert 'data-doc-action="details"' in _tile(html, "identity")
    assert "data-doc-action" not in _tile(html, "sport_passport")
    assert [*re.findall(r'data-doc-action="([a-z_]+)"', _tile(html, "consent"))] == ["form"]
    assert "/edit#g-" not in _grid(html) and "data-doc-details" in html


def test_proposed_change_is_unconfirmed_until_decided(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    aid = _coach_athlete(admin_client, seed, "Запит")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "athlete.identity", "propose") == 204
    r = coach_client.patch(f"/api/v1/athletes/{aid}", json={"sport_passport_number": DOC_NO})
    assert r.status_code == 202, r.text
    change_id = r.json()["change_id"]
    for client in (coach_client, admin_client):
        html = _page(client, aid)
        assert ("sport_passport", "unconfirmed") in TILE.findall(html)
        assert ("identity", "missing") in TILE.findall(html)
        tile = _tile(html, "sport_passport")
        assert "Не підтверджено" in tile and "Зміна очікує схвалення" in tile
        assert f'href="/changes/{change_id}"' in tile and "Внести дані" not in tile
    # the proposer may still enter the other document
    assert "Внести дані" in _tile(_page(coach_client, aid), "identity")
    r = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    html = _page(coach_client, aid)
    assert ("sport_passport", "present") in TILE.findall(html)
    assert "Зміна очікує схвалення" not in html


def _stub_cloud_badge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cloud badge global, as the cloud module installs it, drawing a marker."""

    @pass_context
    def file_badge(context: Any, key: str) -> Markup:
        return Markup('<span data-stub-badge="{}"></span>').format(key)

    monkeypatch.setitem(templates().env.globals, "file_badge", file_badge)


def _scan(db: Session, athlete_id: str, key: str) -> None:
    row = db.get(Athlete, athlete_id)
    assert row is not None
    row.consent_given, row.consent_date, row.consent_doc_key = True, TODAY, key
    db.commit()


def test_cloud_badge_on_the_consent_tile(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_cloud_badge(monkeypatch)
    aid = _coach_athlete(admin_client, seed, "Хмара")
    _scan(db, aid, "athletes/consent-scan.pdf")
    html = _page(admin_client, aid)
    assert 'data-stub-badge="athletes/consent-scan.pdf"' in _tile(html, "consent")
    assert f'href="/athletes/{aid}/consent-doc"' in _tile(html, "consent")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert "data-stub-badge" not in _page(coach_client, aid)
    assert admin_client.delete(f"/api/v1/athletes/{aid}").status_code == 204
    assert "data-stub-badge" not in _page(admin_client, aid)


def test_fallback_without_tiles_keeps_the_consent_card(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before the route passes ``doc_tiles`` the page keeps main's consent card."""
    _stub_cloud_badge(monkeypatch)
    aid = _coach_athlete(admin_client, seed, "Запасний")
    row = db.get(Athlete, aid)
    assert row is not None
    row.birth_date = TODAY.replace(year=TODAY.year - 10, day=1)
    db.commit()
    html = _page(admin_client, aid)
    assert "data-doc-tile" not in html and "data-doc-fallback" in html
    card = html.split("data-doc-fallback")[1].split("data-consent-form")[0]
    assert "badge-warning" in card and "Обов&#39;язково для неповнолітніх" in card
    assert "data-consent-form" in html and "data-doc-details" in html
    assert f"/athletes/{aid}/consent-doc" not in html

    _scan(db, aid, "athletes/consent-scan.pdf")
    html = _page(admin_client, aid)
    assert f'href="/athletes/{aid}/consent-doc"' in html and "Дата згоди" in html
    assert 'data-stub-badge="athletes/consent-scan.pdf"' in html
    card = html.split("data-doc-fallback")[1].split("data-consent-form")[0]
    assert "Обов&#39;язково для неповнолітніх" not in card and "badge-success" in card
    # a coach without document read sees neither the card nor the scan
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    coach = _page(coach_client, aid)
    assert "data-doc-fallback" not in coach and "consent-doc" not in coach
    assert "data-stub-badge" not in coach
