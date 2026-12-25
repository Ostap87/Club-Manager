"""Expenses of the club («Витрати», 1.3.0 C2): records and categories, the month's total,
the receipt, the CSV, the card of the monthly summary and its letter, and every access
rule from the side that must be refused. The club's clock is held at 1 March 2026."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from app.core import clock, options, timezones
from app.core.backup import create_backup
from app.core.models import AuditLog, Club, ClubRole, RoleGrant, UserClub
from app.core.money import NBSP
from app.core.rbac.defaults import BUILT_IN, built_in_level
from app.core.rbac.permissions import Level, resources
from app.core.rbac.presets import PRESETS, level_for
from app.core.storage import current_storage
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.cloud.areas import can_read_key
from app.modules.expenses.models import Expense, ExpenseCategory
from app.modules.expenses.service import STANDARD, ExpenseService
from app.modules.notifications import delivery as notify
from app.modules.notifications.models import Delivery, NotificationPref
from app.modules.summary import delivery
from tests.api.conftest_b import athlete, club, disable_module, nav_hrefs, set_level
from tests.api.test_membership import _membership, _plan
from tests.conftest import Seed, page_csrf

API = "/api/v1/expenses"
NOW = datetime(2026, 3, 1, 6, 30, tzinfo=UTC)
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def _first_of_march(monkeypatch: pytest.MonkeyPatch, db: Session, seed: Seed) -> Iterator[None]:
    """The clock, and a club that has worked for a while: the summary has nothing to say of
    the months before the club was added."""
    db.execute(
        update(Club)
        .where(Club.id == seed.club.id)
        .values(created_at=datetime(2025, 6, 1, tzinfo=UTC))
    )
    db.commit()
    monkeypatch.setattr(clock, "_utcnow", lambda: NOW)
    monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone="Europe/Kyiv"))
    options.reset_cache()
    yield
    options.reset_cache()


def _png(size: tuple[int, int] = (40, 60)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def _names(html: str, amount: str) -> bool:
    """Whether a page names the sum, however it is written: «4 321,09» has a no-break space.
    Give a sum with kopiykas: bare digits also turn up in the version of a static file."""
    return amount in html.replace(NBSP, "").replace(" ", "").replace(",", ".")


def _categories(client: TestClient) -> dict[str, str]:
    r = client.get(f"{API}/categories")
    assert r.status_code == 200, r.text
    return {c["code"] or c["name"]: c["id"] for c in r.json()}


def _add(
    client: TestClient, on: str, amount: str, code: str = "rent", note: str | None = None
) -> dict[str, Any]:
    body = {"spent_on": on, "amount": amount, "category_id": _categories(client)[code]}
    r = client.post(API, json={**body, "note": note})
    assert r.status_code == 201, r.text
    return dict(r.json())


def _month(client: TestClient, month: str = "", **params: str) -> dict[str, Any]:
    r = client.get(API, params={"month": month, **params})
    assert r.status_code == 200, r.text
    return dict(r.json())


def _card(client: TestClient, month: str) -> dict[str, Any] | None:
    r = client.get("/api/v1/summary", params={"month": month})
    assert r.status_code == 200, r.text
    return next((s["data"] for s in r.json()["sections"] if s["key"] == "expenses"), None)


def _other_club(db: Session) -> tuple[Expense, ExpenseCategory]:
    other = Club(name="Інший клуб", slug="other-club")
    db.add(other)
    db.flush()
    cat = ExpenseCategory(club_id=other.id, code="rent", name="Чужа оренда", sort_order=10)
    db.add(cat)
    db.flush()
    e = Expense(
        club_id=other.id, spent_on=date(2026, 2, 3), category_id=cat.id, amount=Decimal("999")
    )
    db.add(e)
    db.commit()
    return e, cat


# ---- records and the month --------------------------------------------------------------------


def test_month_total_is_the_sum_of_its_records(admin_client: TestClient) -> None:
    # Amounts whose binary floats do not add up exactly, around both borders of February.
    amounts = ["0.10", "0.20", "1200,55", "99999.99"]
    for i, amount in enumerate(amounts):
        _add(admin_client, f"2026-02-{(1, 1, 14, 28)[i]:02d}", amount, STANDARD[i])
    _add(admin_client, "2026-01-31", "500")
    _add(admin_client, "2026-03-01", "7")
    m = _month(admin_client, "2026-02")
    assert m["total"] == "101200.84" and m["previous"] == "500.00" and m["change"] == "100700.84"
    assert sum(Decimal(e["amount"]) for e in m["expenses"]) == Decimal(m["total"])
    assert sum(Decimal(c["amount"]) for c in m["by_category"]) == Decimal(m["total"])
    assert m["expenses"][0]["spent_on"] == "2026-02-28"  # the newest first
    rent = _categories(admin_client)["rent"]
    assert _month(admin_client, "2026-02", category_id=rent)["total"] == "0.10"
    assert _month(admin_client)["month"] == "2026-03"
    html = admin_client.get("/expenses?month=2026-02").text
    assert 'data-expenses-total="101200.84"' in html and 'data-expenses-previous="500.00"' in html


def test_change_and_delete_and_the_change_log(admin_client: TestClient, db: Session) -> None:
    e = _add(admin_client, "2026-02-10", "100", note="Тренеру Приклад")
    url = f"{API}/{e['id']}"
    r = admin_client.patch(url, json={"amount": "150.5"})
    assert r.status_code == 200 and r.json()["amount"] == "150.50"
    assert r.json()["note"] == "Тренеру Приклад"  # a field not sent keeps its value
    assert admin_client.patch(url, json={"note": ""}).json()["note"] is None
    assert admin_client.delete(url).status_code == 204
    assert admin_client.get(url).status_code == 404
    assert _month(admin_client, "2026-02")["total"] == "0.00"
    log = list(
        db.scalars(
            select(AuditLog).where(AuditLog.entity_id == e["id"]).order_by(AuditLog.created_at)
        )
    )
    assert [a.action for a in log] == ["create", "update", "update", "delete"]
    assert "150.5" in str(log[1].changes)
    assert not any("Приклад" in f"{a.changes}{a.summary}" for a in log)  # the note is private
    # Restored from the deleted records, it counts again.
    r = admin_client.post(f"/api/v1/admin/trash/expense/{e['id']}/restore")
    assert r.status_code in (200, 204), r.text
    assert _month(admin_client, "2026-02")["total"] == "150.50"


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("spent_on", "", "required"),
        ("spent_on", "2026-02-30", "date"),
        ("spent_on", "1999-12-31", "date"),
        ("spent_on", "2026-03-02", "future"),
        ("amount", "", "required"),
        ("amount", "0", "amount"),
        ("amount", "-5", "amount"),
        ("amount", "0.001", "amount"),
        ("amount", "abc", "amount"),
        ("amount", "1000000000", "amount"),
        ("category_id", "", "category"),
        ("category_id", "nope", "category"),
        ("note", "я" * 1001, "too_long"),
    ],
)
def test_bad_values_are_refused(
    admin_client: TestClient, db: Session, field: str, value: str, error: str
) -> None:
    body = {
        "spent_on": "2026-02-10",
        "amount": "5",
        "category_id": _categories(admin_client)["rent"],
    }
    r = admin_client.post(API, json={**body, field: value})
    assert r.status_code == 422, r.text
    page = admin_client.post(
        "/expenses/new",
        data={**body, field: value, "csrf_token": page_csrf(admin_client, "/expenses/new")},
    )
    assert page.status_code == 422 and f'id="{field}-error"' in page.text
    assert db.scalar(select(Expense.id)) is None


def test_a_note_of_many_lines_from_a_browser(admin_client: TestClient, db: Session) -> None:
    """A browser counts a line break as one character and sends two."""
    note = "\n".join(["я" * 99] * 10)  # 999 characters
    data = {
        "spent_on": "2026-02-10",
        "amount": "5",
        "category_id": _categories(admin_client)["rent"],
        "note": note.replace("\n", "\r\n"),
        "csrf_token": page_csrf(admin_client, "/expenses/new"),
    }
    r = admin_client.post("/expenses/new", data=data, follow_redirects=False)
    assert r.status_code == 303
    assert db.scalar(select(Expense.note)) == note


def test_month_of_the_address(admin_client: TestClient) -> None:
    for bad in ("2026-13", "26-1", "2026-04", "1999-12", "abc", "²026-02"):
        assert admin_client.get(API, params={"month": bad}).status_code == 422, bad
        page = admin_client.get("/expenses", params={"month": bad, "category": "nope"})
        assert page.status_code == 200 and 'value="2026-03"' in page.text
    first = admin_client.get("/expenses", params={"month": "2000-01"})
    assert 'value="2000-01"' in first.text and "month=1999-12" not in first.text


def _shown(html: str) -> set[str]:
    return set(re.findall(r'data-expense="([^"]+)"', html))


def test_filters_of_the_month(admin_client: TestClient, db: Session) -> None:
    rent = _add(admin_client, "2026-02-10", "1200.50", note="Зал на Садовій")["id"]
    other = _add(admin_client, "2026-02-11", "40", "other", note="Аптечка")["id"]
    things = _add(admin_client, "2026-02-12", "300", "equipment")["id"]
    _add(admin_client, "2026-01-12", "100")
    receipt = {"file": ("r.png", _png(), "image/png")}
    assert admin_client.post(f"{API}/{rent}/receipt", files=receipt).status_code == 201
    ids = _categories(admin_client)
    for asked, found, total in (
        ("", {rent, other, things}, "1540.50"),
        (f"&category={ids['rent']}", {rent}, "1200.50"),
        (f"&category={ids['rent']}&category={ids['other']}", {rent, other}, "1240.50"),
        ("&q=садов", {rent}, "1200.50"),
        ("&q=обладнання", {things}, "300.00"),  # the name of a category
        ("&receipt=yes", {rent}, "1200.50"),
        ("&receipt=no", {other, things}, "340.00"),
        ("&amount.min=40&amount.max=300", {other, things}, "340.00"),
        ("&amount.min=300&receipt=no", {things}, "300.00"),
        ("&category=nope", {rent, other, things}, "1540.50"),
        ("&q=немає", set(), "0"),
    ):
        html = admin_client.get(f"/expenses?month=2026-02{asked}").text
        assert _shown(html) == found, asked
        assert f'data-expenses-total="{total}' in html, asked
    # The file has what the page shows, and the arrows of the months keep the filters.
    html = admin_client.get("/expenses?month=2026-02&receipt=no&amount.min=100").text
    link = re.search(r'href="(/expenses/export\.csv[^"]+)"', html)
    assert link is not None
    rows = admin_client.get(link[1].replace("&amp;", "&")).content.decode("utf-8-sig").split("\r\n")
    assert len([r for r in rows if r]) == 2 and "Обладнання" in rows[1]
    assert "/expenses?month=2026-01&amp;receipt=no&amp;amount.min=100" in html
    assert "Сума: від 99,99 UAH" in admin_client.get("/expenses?amount.min=99.99").text
    # The month before is counted by the same filters; «Скинути все» stays in the month.
    assert 'data-expenses-previous="100.00"' in html
    assert 'href="/expenses?month=2026-02" data-filter-reset' in html
    # A category of the summary leaves the other filters on.
    html = admin_client.get("/expenses?month=2026-02&receipt=no").text
    assert f"/expenses?month=2026-02&amp;receipt=no&amp;category={ids['other']}" in html
    # ...and leads to that category alone, also from a list of one category.
    html = admin_client.get(f"/expenses?month=2026-02&category={ids['other']}").text
    assert f"category={ids['other']}&amp;category=" not in html
    empty = admin_client.get("/expenses?month=2026-02&q=немає").text
    assert "За цей місяць таких витрат немає." in empty and "export.csv" not in empty


def test_currency_changed_later_is_listed_and_not_added(
    admin_client: TestClient, db: Session
) -> None:
    _add(admin_client, "2026-02-10", "100")
    e = _add(admin_client, "2026-02-11", "50")
    row = db.get(Expense, e["id"])
    assert row is not None
    row.currency = "EUR"
    db.commit()
    m = _month(admin_client, "2026-02")
    assert (m["total"], m["foreign"], len(m["expenses"])) == ("100.00", 1, 2)
    assert "в іншій валюті: 1" in admin_client.get("/expenses?month=2026-02").text


# ---- categories -------------------------------------------------------------------------------


def test_standard_categories_and_editing_them(admin_client: TestClient, db: Session) -> None:
    rows = admin_client.get(f"{API}/categories").json()
    assert [c["name"] for c in rows] == ["Оренда", "Обладнання", "Турніри", "Зарплати", "Інше"]
    assert len(admin_client.get(f"{API}/categories").json()) == 5  # made once
    e = _add(admin_client, "2026-02-10", "100")
    rent = _categories(admin_client)["rent"]
    r = admin_client.patch(f"{API}/categories/{rent}", json={"name": "Оренда залу"})
    assert r.status_code == 200 and r.json()["name"] == "Оренда залу"
    assert admin_client.get(f"{API}/{e['id']}").json()["category"] == "Оренда залу"
    r = admin_client.post(f"{API}/categories", json={"name": "  Аптечка  "})
    assert r.status_code == 201 and r.json()["name"] == "Аптечка" and r.json()["code"] is None
    for name in ("аптечка", "", "x" * 81):
        r = admin_client.post(f"{API}/categories", json={"name": name})
        assert r.status_code == 422, name
    assert {a.action for a in db.scalars(select(AuditLog)) if a.entity_type == "expense_category"}
    # Switched off: not for a new expense, kept (and savable) on the recorded one.
    admin_client.patch(f"{API}/categories/{rent}", json={"is_active": False})
    body = {"spent_on": "2026-02-10", "amount": "5", "category_id": rent}
    assert admin_client.post(API, json=body).status_code == 422
    assert f'value="{rent}"' not in admin_client.get("/expenses/new").text
    assert f'value="{rent}" selected' in admin_client.get(f"/expenses/{e['id']}/edit").text
    r = admin_client.patch(f"{API}/{e['id']}", json={"category_id": rent, "amount": "6"})
    assert r.status_code == 200


def test_category_pages(admin_client: TestClient) -> None:
    csrf = page_csrf(admin_client, "/expenses/categories")
    url = "/expenses/categories"
    r = admin_client.post(url, data={"name": "Аптечка", "csrf_token": csrf}, follow_redirects=False)
    assert r.status_code == 303
    new = _categories(admin_client)["Аптечка"]
    bad = {"name": "оренда", "sort_order": "-1", "is_active": "1", "csrf_token": csrf}
    r = admin_client.post(f"{url}/{new}", data=bad)
    assert r.status_code == 422
    assert 'id="name-error"' in r.text and 'id="sort_order-error"' in r.text
    ok = {"name": "Ліки", "sort_order": "5", "csrf_token": csrf}
    r = admin_client.post(f"{url}/{new}", data=ok, follow_redirects=False)
    assert r.status_code == 303
    first = admin_client.get(f"{API}/categories").json()[0]
    assert (first["name"], first["sort_order"], first["is_active"]) == ("Ліки", 5, False)


def test_a_viewer_never_creates_the_standard_categories(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    assert set_level(admin_client, seed, "expense", "read") == 204
    assert coach_client.get("/expenses").status_code == 200
    assert coach_client.get(f"{API}/categories").json() == []
    assert db.scalar(select(ExpenseCategory.id)) is None


# ---- the receipt ------------------------------------------------------------------------------


def test_receipt_upload_replace_remove_and_limits(
    admin_client: TestClient, db: Session, app: FastAPI
) -> None:
    e = _add(admin_client, "2026-02-10", "100")
    url = f"{API}/{e['id']}/receipt"
    assert admin_client.get(url).status_code == 404
    r = admin_client.post(url, files={"file": ("r.pdf", PDF, "application/pdf")})
    assert r.status_code == 201, r.text
    link = r.json()["receipt_url"]
    got = admin_client.get(link)
    assert got.content == PDF and "receipt-2026-02-10.pdf" in got.headers["content-disposition"]
    row = db.get(Expense, e["id"])
    assert row is not None and row.receipt_key
    old = row.receipt_key
    # Neither a script with a picture's name nor a file over the limit.
    for data in (b"<script>alert(1)</script>", b""):
        r = admin_client.post(url, files={"file": ("r.png", data, "image/png")})
        assert r.status_code == 422
    limit = app.state.settings.max_upload_mb * 1024 * 1024
    r = admin_client.post(url, files={"file": ("r.pdf", PDF + b"0" * limit, "application/pdf")})
    assert r.status_code in (413, 422)
    r = admin_client.post(url, files={"file": ("r.png", _png(), "image/png")})
    assert r.status_code == 201 and r.json()["receipt_url"] != link
    assert not current_storage().exists(old)
    db.expire_all()
    new = row.receipt_key
    assert new and current_storage().exists(new)
    assert admin_client.delete(url).status_code == 204
    assert not current_storage().exists(new)
    log = db.scalars(select(AuditLog).where(AuditLog.entity_id == e["id"]))
    assert old not in str([a.changes for a in log])


def test_receipt_chosen_before_an_error_is_kept(admin_client: TestClient, db: Session) -> None:
    csrf = page_csrf(admin_client, "/expenses/new")
    data = {
        "spent_on": "2026-02-10",
        "amount": "",
        "category_id": _categories(admin_client)["rent"],
        "csrf_token": csrf,
    }
    r = admin_client.post(
        "/expenses/new", data=data, files={"receipt": ("r.pdf", PDF, "application/pdf")}
    )
    assert r.status_code == 422 and "вибирати його ще раз не потрібно" in r.text
    token = r.text.split('name="receipt_held" value="')[1].split('"')[0]
    r = admin_client.post(
        "/expenses/new",
        data={**data, "amount": "12,30", "receipt_held": token},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/expenses?month=2026-02")
    e = db.scalar(select(Expense))
    assert e is not None and e.receipt_key and e.amount == Decimal("12.30")
    # «Прибрати чек» in the form.
    r = admin_client.post(
        f"/expenses/{e.id}/edit",
        data={**data, "amount": "12,30", "receipt_remove": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    assert e.receipt_key is None


@pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")
def test_receipt_is_in_the_backup_and_leaves_with_the_purge(
    admin_client: TestClient, db: Session, app: FastAPI
) -> None:
    e = _add(admin_client, "2026-02-10", "100")
    files = {"file": ("r.pdf", PDF, "application/pdf")}
    assert admin_client.post(f"{API}/{e['id']}/receipt", files=files).status_code == 201
    row = db.get(Expense, e["id"])
    assert row is not None and row.receipt_key
    key = row.receipt_key
    with zipfile.ZipFile(create_backup(app.state.settings).path) as z:
        assert z.read(f"uploads/{key}") == PDF
    admin_client.delete(f"{API}/{e['id']}")
    assert current_storage().exists(key)  # deleted records keep the scan
    assert admin_client.get(f"{API}/{e['id']}/receipt").status_code == 404
    assert admin_client.delete(f"/api/v1/admin/trash/expense/{e['id']}").status_code in (200, 204)
    assert not current_storage().exists(key)


# ---- the CSV ----------------------------------------------------------------------------------


def test_csv(admin_client: TestClient, db: Session) -> None:
    _add(admin_client, "2026-02-10", "1200.5", note="=1+1;x")
    _add(admin_client, "2026-02-01", "3", "other")
    _add(admin_client, "2026-01-10", "9")
    for url in (f"{API}/export.csv?month=2026-02", "/expenses/export.csv?month=2026-02"):
        r = admin_client.get(url)
        assert r.status_code == 200 and r.content.startswith(b"\xef\xbb\xbf")
        assert "expenses-2026-02.csv" in r.headers["content-disposition"]
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig")), delimiter=";"))
        assert rows[0] == ["Дата", "Категорія", "Сума", "Валюта", "Примітка", "Чек"]
        assert rows[1] == ["01.02.2026", "Інше", "3,00", "UAH", "", "Ні"]
        assert rows[2][2] == "1200,50" and rows[2][4] == "'=1+1;x"
        assert len(rows) == 3
    log = db.scalars(select(AuditLog).where(AuditLog.action == "export")).all()
    assert len(log) == 2 and log[0].summary == "expenses.csv month=2026-02 rows=2"


# ---- rights, from the refused side ------------------------------------------------------------


def _refused(client: TestClient, e: dict[str, Any]) -> None:
    """Nothing of the module answers this client."""
    one, cat = f"{API}/{e['id']}", f"{API}/categories/{e['category_id']}"
    for url in (
        API,
        one,
        f"{one}/receipt",
        f"{API}/categories",
        f"{API}/export.csv",
        "/expenses",
        "/expenses/new",
        "/expenses/categories",
        "/expenses/export.csv",
        f"/expenses/{e['id']}/edit",
        f"/expenses/{e['id']}/receipt",
    ):
        assert client.get(url).status_code in (403, 404), url
    _refused_writes(client, e, one, cat)


def _refused_writes(client: TestClient, e: dict[str, Any], one: str, cat: str) -> None:
    body = {"spent_on": "2026-02-10", "amount": "5", "category_id": e["category_id"]}
    assert client.post(API, json=body).status_code in (403, 404)
    assert client.patch(one, json={"amount": "1"}).status_code in (403, 404)
    assert client.delete(one).status_code in (403, 404)
    files = {"file": ("r.pdf", PDF, "application/pdf")}
    assert client.post(f"{one}/receipt", files=files).status_code in (403, 404)
    assert client.delete(f"{one}/receipt").status_code in (403, 404)
    assert client.post(f"{API}/categories", json={"name": "Х"}).status_code in (403, 404)
    assert client.patch(cat, json={"name": "Х"}).status_code in (403, 404)
    csrf = {"csrf_token": page_csrf(client, "/account/password")}
    for url in (
        "/expenses/new",
        f"/expenses/{e['id']}/edit",
        f"/expenses/{e['id']}/delete",
        "/expenses/categories",
        f"/expenses/categories/{e['category_id']}",
    ):
        r = client.post(url, data={**body, "name": "Х", **csrf}, follow_redirects=False)
        assert r.status_code in (403, 404), url


def test_coach_without_the_right_sees_nothing(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    e = _add(admin_client, "2026-02-10", "4321.09")
    files = {"file": ("r.pdf", PDF, "application/pdf")}
    admin_client.post(f"{API}/{e['id']}/receipt", files=files)
    assert 'href="/expenses"' in nav_hrefs(admin_client)
    assert 'href="/expenses"' not in nav_hrefs(coach_client)
    _refused(coach_client, e)
    # The summary, with the right to it and to the payments, says nothing of expenses.
    for resource in ("summary", "membership", "membership.payment"):
        assert set_level(admin_client, seed, resource, "read") == 204
    assert _card(admin_client, "2026-02") is not None
    assert _card(coach_client, "2026-02") is None
    assert _names(admin_client.get("/summary?month=2026-02").text, "4321.09")
    page = coach_client.get("/summary?month=2026-02")
    assert page.status_code == 200 and not _names(page.text, "4321.09")
    assert "data-summary-expenses" not in page.text


def test_coach_with_read_only_looks(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    e = _add(admin_client, "2026-02-10", "4321")
    assert set_level(admin_client, seed, "expense", "propose") == 422
    assert set_level(admin_client, seed, "expense", "read") == 204
    assert 'href="/expenses"' in nav_hrefs(coach_client)
    html = coach_client.get("/expenses?month=2026-02").text
    assert e["id"] in html
    for hidden in ("/expenses/new", "/edit", "/expenses/categories", "export.csv"):
        assert hidden not in html
    assert _month(coach_client, "2026-02")["total"] == "4321.00"
    assert coach_client.get(f"{API}/export.csv").status_code == 403
    assert coach_client.get("/expenses/export.csv").status_code == 403
    _refused_writes(coach_client, e, f"{API}/{e['id']}", f"{API}/categories/{e['category_id']}")


def test_coach_with_write_records_but_never_deletes(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(admin_client, seed, "expense", "write") == 204
    e = _add(coach_client, "2026-02-10", "10")
    assert coach_client.patch(f"{API}/{e['id']}", json={"amount": "11"}).status_code == 200
    assert coach_client.get(f"{API}/export.csv?month=2026-02").status_code == 200
    assert coach_client.delete(f"{API}/{e['id']}").status_code == 403
    assert "data-expense-delete" not in coach_client.get(f"/expenses/{e['id']}/edit").text
    assert "data-expense-delete" in admin_client.get(f"/expenses/{e['id']}/edit").text


def test_no_role_or_preset_gets_expenses_by_default(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    resource = resources.get("expense")
    assert resource is not None
    for preset in PRESETS:
        assert level_for(preset, resource) == Level.NONE, preset.key
    for role in BUILT_IN:
        assert built_in_level(role, resource) == Level.NONE, role
    e = _add(admin_client, "2026-02-10", "10")
    link = db.scalar(select(UserClub).where(UserClub.user_id == seed.coach.id))
    assert link is not None
    link.club_role = ClubRole.HEAD_COACH.value
    link.inherit_defaults = True
    db.commit()
    _refused(coach_client, e)
    # The club's own level for the role is what opens it.
    db.add(
        RoleGrant(
            club_id=seed.club.id, role=ClubRole.HEAD_COACH.value, resource="expense", level="read"
        )
    )
    db.commit()
    assert coach_client.get(API).status_code == 200


def test_another_club_is_never_seen(admin_client: TestClient, db: Session) -> None:
    foreign, cat = _other_club(db)
    _add(admin_client, "2026-02-10", "10")
    m = _month(admin_client, "2026-02")
    assert m["total"] == "10.00" and len(m["expenses"]) == 1
    assert "Чужа оренда" not in admin_client.get("/expenses?month=2026-02").text
    assert admin_client.get(f"{API}/{foreign.id}").status_code == 404
    assert admin_client.patch(f"{API}/{foreign.id}", json={"amount": "1"}).status_code == 404
    assert admin_client.delete(f"{API}/{foreign.id}").status_code == 404
    assert admin_client.get(API, params={"category_id": cat.id}).status_code == 404
    assert admin_client.patch(f"{API}/categories/{cat.id}", json={"name": "Х"}).status_code == 404
    body = {"spent_on": "2026-02-10", "amount": "5", "category_id": cat.id}
    assert admin_client.post(API, json=body).status_code == 422


def test_module_off(admin_client: TestClient, coach_client: TestClient, seed: Seed) -> None:
    e = _add(admin_client, "2026-02-10", "10")
    assert set_level(admin_client, seed, "expense", "write") == 204
    disable_module(admin_client, "expenses", "coach")
    _refused(coach_client, e)
    assert admin_client.get(API).status_code == 200
    disable_module(admin_client, "expenses")
    for url in (API, "/expenses", f"{API}/{e['id']}"):
        assert admin_client.get(url).status_code in (403, 404)
    assert 'href="/expenses"' not in nav_hrefs(admin_client)
    assert _card(admin_client, "2026-02") is None


def test_receipt_in_the_cloud_follows_the_right(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.core.context import Actor
    from app.core.models import Role

    e = _add(admin_client, "2026-02-10", "10")
    files = {"file": ("r.pdf", PDF, "application/pdf")}
    admin_client.post(f"{API}/{e['id']}/receipt", files=files)
    row = db.get(Expense, e["id"])
    assert row is not None and row.receipt_key

    def readable() -> bool:
        db.expire_all()
        assert row is not None and row.receipt_key is not None
        actor = Actor(seed.coach.id, "coach", seed.club.id, Role.COACH)
        return can_read_key(db, clock.club_context(db, seed.club.id, actor), row.receipt_key)

    assert readable() is False
    assert set_level(admin_client, seed, "expense", "read") == 204
    assert readable() is True
    admin_client.delete(f"{API}/{e['id']}")
    assert readable() is False


# ---- the monthly summary ----------------------------------------------------------------------


def _income(admin: TestClient, amount: str, on: str) -> None:
    person = athlete(admin, f"Платник{on.replace('-', '')}", club(admin, f"Зал {on}"))
    m = _membership(admin, person, _plan(admin, name=f"План {on}"), start_date=on)
    url = f"/api/v1/membership/{m['id']}/payments"
    r = admin.post(url, json={"amount": amount, "paid_on": on, "method": "cash"})
    assert r.status_code == 201, r.text


def test_summary_card_of_an_administrator(admin_client: TestClient) -> None:
    assert _card(admin_client, "2026-02") is None  # no expenses: the page of today
    _income(admin_client, "1000", "2026-02-05")
    _income(admin_client, "300", "2026-01-05")
    assert _card(admin_client, "2026-02") is None
    _add(admin_client, "2026-02-10", "1200.50")
    _add(admin_client, "2026-01-10", "100", "other")
    card = _card(admin_client, "2026-02")
    assert card is not None

    def figures(key: str) -> tuple[str, ...]:
        assert card is not None
        return tuple(card[key][k] for k in ("value", "previous", "change", "trend"))

    assert figures("income") == ("1000.00", "300.00", "700.00", "up")
    assert figures("expenses") == ("1200.50", "100.00", "1100.50", "up")
    assert figures("balance") == ("-200.50", "200.00", "-400.50", "down")
    assert card["expenses"]["value"] == _month(admin_client, "2026-02")["total"]
    assert [c["name"] for c in card["by_category"]] == ["Оренда"]
    html = admin_client.get("/summary?month=2026-02").text
    assert "Доходи й витрати" in html and 'href="/expenses?month=2026-02"' in html
    # Without the memberships there is no income to compare with; the expenses stay.
    disable_module(admin_client, "membership")
    card = _card(admin_client, "2026-02")
    assert card is not None and card["income"] is None and card["balance"] is None


def test_coach_with_the_right_sees_expenses_without_the_income_of_the_club(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _income(admin_client, "777.13", "2026-02-05")
    _add(admin_client, "2026-02-10", "100")
    for resource in ("summary", "membership", "membership.payment", "expense"):
        assert set_level(admin_client, seed, resource, "read") == 204
    card = _card(coach_client, "2026-02")
    assert card is not None and card["expenses"]["value"] == "100.00"
    assert card["income"] is None and card["balance"] is None
    assert _names(admin_client.get("/summary?month=2026-02").text, "777.13")
    assert not _names(coach_client.get("/summary?month=2026-02").text, "777.13")


def test_letters_name_expenses_only_to_those_with_the_right(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _add(admin_client, "2026-02-10", "4321", note="Тренеру Приклад")
    athlete(admin_client, "Перший", club(admin_client, "Зал", [seed.coach.id]))
    r = admin_client.put(
        "/api/v1/admin/options", json={"key": "summary.recipients", "value": "admins_coaches"}
    )
    assert r.status_code in (200, 204), r.text
    assert set_level(admin_client, seed, "summary", "read") == 204

    def letters() -> dict[str, str]:
        db.expire_all()
        found = delivery.letters(db, app.state.settings, seed.club.id, date(2026, 2, 1))
        return {x.recipient.user_id: x.text for x in found}

    text = letters()[seed.admin.id]
    assert "Доходи й витрати" in text and "- Витрати: 4" in text and "Різниця: \u2212" in text
    assert "Приклад" not in text and "Оренда" not in text  # totals only
    assert "итрат" not in letters().get(seed.coach.id, "")
    assert set_level(admin_client, seed, "expense", "read") == 204
    coach = letters()[seed.coach.id]
    assert "- Витрати: 4" in coach and "Доходи: " not in coach and "Різниця" not in coach


def test_a_queued_telegram_letter_is_held_when_the_right_is_taken_away(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _add(admin_client, "2026-02-10", "4321")
    r = admin_client.put(
        "/api/v1/admin/options", json={"key": "summary.recipients", "value": "admins_coaches"}
    )
    assert r.status_code in (200, 204), r.text
    for resource in ("summary", "expense"):
        assert set_level(admin_client, seed, resource, "read") == 204
    chat = NotificationPref(
        user_id=seed.coach.id, channels=["telegram"], telegram_chat_id="100200300"
    )
    db.add(chat)
    db.commit()
    found = delivery.letters(db, app.state.settings, seed.club.id, date(2026, 2, 1))
    delivery.deliver(db, app.state.settings, seed.club.id, found, date(2026, 2, 1), "x")
    db.commit()
    d = db.scalar(select(Delivery).where(Delivery.recipient_user_id == seed.coach.id))
    assert d is not None and "Витрати: 4" in d.body
    assert notify.still_allowed(db, d, {}) is True
    assert set_level(admin_client, seed, "expense", "none") == 204
    db.expire_all()
    assert notify.still_allowed(db, d, {}) is False


def test_a_letter_of_an_administrator_who_is_a_coach_now_is_held(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The coach has payments of the coach's own club, so every section is still there; the
    income of the whole club and the difference are not the coach's to read."""
    person = athlete(admin_client, "Свій", club(admin_client, "Зал", [seed.coach.id]))
    m = _membership(admin_client, person, _plan(admin_client), start_date="2026-02-05")
    r = admin_client.post(
        f"/api/v1/membership/{m['id']}/payments",
        json={"amount": "777", "paid_on": "2026-02-05", "method": "cash"},
    )
    assert r.status_code == 201, r.text
    _add(admin_client, "2026-02-10", "4321")
    r = admin_client.put(
        "/api/v1/admin/options", json={"key": "summary.recipients", "value": "admins_coaches"}
    )
    assert r.status_code == 200, r.text
    for resource in ("summary", "expense", "membership", "membership.payment", "attendance"):
        assert set_level(admin_client, seed, resource, "read") == 204
    db.expire_all()
    february = date(2026, 2, 1)
    letters = {
        x.recipient.user_id: x.text
        for x in delivery.letters(db, app.state.settings, seed.club.id, february)
    }
    link = delivery.page_path(february)

    def allowed(text: str) -> bool:
        return delivery.still_allowed(db, seed.club.id, seed.coach.id, link, text)

    assert "Оплати" in letters[seed.coach.id] and allowed(letters[seed.coach.id]) is True
    assert "Різниця" in letters[seed.admin.id] and allowed(letters[seed.admin.id]) is False


# ---- schema and seed --------------------------------------------------------------------------


def test_partial_index_on_postgresql_and_one_set_of_categories(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from sqlalchemy.dialects import postgresql

    index = next(
        i for i in ExpenseCategory.__table__.indexes if i.name == "uq_expense_category_club_code"
    )
    sql = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "UNIQUE" in sql and sql.rstrip().endswith("WHERE code IS NOT NULL")
    # A second first visit at the same moment is refused by the index, not by an error page.
    _categories(admin_client)
    from app.core.context import Actor, ClubContext
    from app.core.models import Role

    ctx = ClubContext(seed.club.id, Actor(seed.admin.id, "a", seed.club.id, Role.ADMIN))
    svc = ExpenseService(db, ctx)
    svc.session = _Blind(db)  # type: ignore[assignment]
    svc.ensure_categories()
    assert len(_categories(admin_client)) == 5


class _Blind:
    """A session whose first question «are there categories?» finds none yet."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def scalar(self, *_: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


def test_seed_and_trash_kind(db: Session, seed: Seed) -> None:
    from app.core.context import Actor
    from app.core.models import Role
    from app.core.modules.registry import registry
    from app.modules.expenses.seed import seed as demo

    ctx = clock.club_context(db, seed.club.id, Actor(seed.admin.id, "a", seed.club.id, Role.ADMIN))
    demo(db, ctx, 10)
    demo(db, ctx, 10)  # twice: nothing is doubled
    db.commit()
    rows = db.scalars(select(Expense)).all()
    assert len(rows) == 6 and all(e.spent_on <= date(2026, 3, 1) for e in rows)
    kind = next(k for _m, k in registry.extensions(TRASH_EXTENSION_POINT) if k.key == "expense")
    assert "Оренда" in kind.title(db, rows[1])
