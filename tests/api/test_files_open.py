"""Files come out as they went in: the bytes, the type and a name a person can read; what
the program writes itself opens as a table, and a cell never becomes a formula."""

from __future__ import annotations

import csv
import io
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.context import Actor, ClubContext
from app.core.models import Role
from app.core.storage import current_storage
from app.modules.mail.service import MailService
from app.modules.medical.models import MedicalCertificate
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_expenses import API as EXPENSES
from tests.api.test_expenses import _add
from tests.api.test_insurance import _policy
from tests.api.test_medical import PDF, TODAY, _cert, _png
from tests.conftest import Seed, page_csrf

LONG = PDF[:-6] + "Україна ".encode() * 5000 + b"\n%%EOF\n"


def _name(r: Response) -> str:
    return unquote(r.headers["content-disposition"].split("filename*=UTF-8''")[1])


def _saved(r: Response, name: str, data: bytes = LONG) -> None:
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert _name(r) == name


def test_pdfs_of_every_kind_come_back_whole_under_a_readable_name(
    admin_client: TestClient, db: Session
) -> None:
    a = athlete(admin_client, "Д'яченко", club(admin_client, "Дім"), first="Ґалина")
    file = ("скан.pdf", LONG, "application/pdf")
    cert = _cert(admin_client, a, TODAY, file=file)
    _saved(admin_client.get(f"/medical/{cert['id']}/file"), "Медична довідка Д'яченко Ґалина.pdf")

    policy = _policy(admin_client, a)["id"]
    url = f"/athletes/{a}/insurance/{policy}/scan"
    token = page_csrf(admin_client, f"/athletes/{a}")
    r = admin_client.post(
        url, data={"csrf_token": token}, files={"scan": file}, follow_redirects=False
    )
    assert r.status_code == 303
    _saved(admin_client.get(url), "Страховий поліс Д'яченко Ґалина.pdf")
    # A download opens no tab of its own: it would stay empty.
    page = admin_client.get(f"/athletes/{a}").text
    assert f'href="{url}" target' not in page and f'href="{url}"' in page

    r = admin_client.post(
        f"/athletes/{a}/edit",
        data={
            "csrf_token": token,
            "last_name": "Д'яченко",
            "first_name": "Ґалина",
            "birth_date": "1999-01-01",
            "consent_given": "true",
        },
        files={"consent_doc": file},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    url = f"/athletes/{a}/consent-doc"
    _saved(admin_client.get(url), "Згода Д'яченко Ґалина.pdf")
    page = admin_client.get(f"/athletes/{a}").text
    link = next(x for x in page.split("<a ") if f'href="{url}"' in x)
    assert "_blank" not in link.split(">")[0]

    spent = _add(admin_client, "2026-02-10", "100")
    r = admin_client.post(f"{EXPENSES}/{spent['id']}/receipt", files={"file": file})
    _saved(admin_client.get(r.json()["receipt_url"]), "Чек 10.02.2026.pdf")


@pytest.mark.parametrize(
    ("name", "data", "error"),
    [
        ("порожній.pdf", b"", "error.upload.empty"),
        ("обірваний.pdf", LONG[:4000], "error.upload.damaged"),
        ("обірване.png", _png()[:60], "error.upload.damaged"),
        ("таблиця.pdf", b"PK\x03\x04" + b"\0" * 100, "error.upload.bad_type"),
        ("сторінка.pdf", b"<html><script>1</script></html>", "error.upload.bad_type"),
    ],
)
def test_a_file_that_would_not_open_is_refused_in_words(
    admin_client: TestClient, name: str, data: bytes, error: str
) -> None:
    spent = _add(admin_client, "2026-02-10", "100")
    r = admin_client.post(
        f"{EXPENSES}/{spent['id']}/receipt", files={"file": (name, data, "application/pdf")}
    )
    assert r.status_code == 422 and error in r.text


def test_an_empty_file_is_told_about_and_nothing_is_saved(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Порожній", None)
    token = page_csrf(admin_client, f"/athletes/{a}")
    empty = ("скан.pdf", b"", "application/pdf")
    dates = {"valid_until": "2099-01-01", "csrf_token": token}
    r = admin_client.post(
        "/medical/new",
        data={**dates, "athlete_id": a, "issued_on": TODAY.isoformat()},
        files={"file": empty},
    )
    assert r.status_code == 422 and "Файл порожній" in r.text
    assert admin_client.get(f"/api/v1/medical/athletes/{a}").json() == []
    r = admin_client.post(
        f"/athletes/{a}/insurance", data={**dates, "provider": "Компанія"}, files={"scan": empty}
    )
    assert "Файл порожній" in r.text
    assert admin_client.get(f"/api/v1/athletes/{a}/insurance").json() == []
    r = admin_client.post(
        f"/athletes/{a}/edit",
        data={**dates, "last_name": "Інше", "first_name": "Ім'я"},
        files={"consent_doc": empty},
    )
    assert r.status_code == 422 and "Файл порожній" in r.text


def test_a_picture_named_as_a_pdf_is_kept_as_a_picture(admin_client: TestClient) -> None:
    spent = _add(admin_client, "2026-02-10", "100")
    r = admin_client.post(
        f"{EXPENSES}/{spent['id']}/receipt", files={"file": ("чек.pdf", _png(), "application/pdf")}
    )
    got = admin_client.get(r.json()["receipt_url"])
    assert got.headers["content-type"] == "image/jpeg" and got.content.startswith(b"\xff\xd8")
    assert _name(got) == "Чек 10.02.2026.jpg"


def _table(r: Response) -> list[list[str]]:
    """The file as Excel with Ukrainian settings reads it: the mark says it is UTF-8."""
    assert r.status_code == 200 and r.content.startswith(b"\xef\xbb\xbf")
    assert r.headers["content-type"].startswith("text/csv")
    assert ".csv" in r.headers["content-disposition"]
    text = r.content.decode("utf-8-sig")
    assert "\n" not in text.replace("\r\n", "")
    return list(csv.reader(io.StringIO(text, newline=""), delimiter=";"))


def test_weight_categories_go_out_safe_and_come_back_the_same(admin_client: TestClient) -> None:
    table = (
        "discipline;federation;sex;age_group;attire;name;min_kg;max_kg\n"
        'bjj_gi;IBJJF;male;Adult;gi;"=HYPERLINK(""http://x"";""Легка"")";30,10;64,5\n'
        'bjj_gi;IBJJF;male;Adult;gi;"Півважка ""Б""; юнаки";64,5;70\n'
    ).encode()
    url = "/api/v1/weight-categories"

    def send(data: bytes) -> dict[str, Any]:
        r = admin_client.post(f"{url}/import", files={"file": ("ваги.csv", data, "text/csv")})
        assert r.status_code == 200, r.text
        return dict(r.json())

    assert (send(table)["created"], len(send(table)["errors"])) == (2, 0)
    before = admin_client.get(url).json()
    r = admin_client.get("/admin/weight-categories/export.csv")
    rows = _table(r)
    assert all(len(row) == len(rows[0]) for row in rows)
    names = {row[5]: row[6:8] for row in rows}
    assert names['\'=HYPERLINK("http://x";"Легка")'] == ["30,1", "64,5"]
    assert 'Півважка "Б"; юнаки' in names
    again = send(r.content)
    assert again["created"] == 0 and again["errors"] == []
    assert admin_client.get(url).json() == before


def test_athletes_go_out_and_come_back_with_quotes_in_the_cells(admin_client: TestClient) -> None:
    club(admin_client, 'СК "Лідер"; Київ')
    table = (
        "Прізвище;Ім'я;Дата народження;Стать;Клуб\r\n"
        'Лапкін;Іван;01.02.2000;чоловіча;"СК ""Лідер""; Київ"\r\n'
    )
    r = admin_client.post(
        "/api/v1/athletes/import",
        params={"dry_run": "false"},
        files={"file": ("люди.csv", table.encode("utf-8-sig"), "text/csv")},
    )
    assert r.status_code == 200, r.text
    (found,) = admin_client.get("/api/v1/athletes").json()["items"]
    assert found["last_name"] == "Лапкін"
    page = admin_client.get("/athletes/export.csv")
    rows = _table(page)
    assert any('СК "Лідер"; Київ' in cell for cell in rows[1])


@pytest.mark.parametrize("url", ["/api/v1/weight-categories/import", "/api/v1/athletes/import"])
@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"PK\x03\x04" + b"\x14\0\x06\0" * 40, "error.upload.workbook"),
        ("name;Прізвище\nа;б".encode("utf-16"), "error.upload.workbook"),
        (b'name;last_name;first_name\n"' + b"x" * 200_000, "error.upload.csv_broken"),
    ],
)
def test_what_is_not_a_table_is_refused_in_words(
    admin_client: TestClient, url: str, data: bytes, error: str
) -> None:
    r = admin_client.post(url, files={"file": ("таблиця.csv", data, "text/csv")})
    assert r.status_code == 422 and error in r.text, r.text


def test_a_document_goes_into_a_letter_under_a_readable_name(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = athlete(admin_client, "Листовий", None)
    _cert(admin_client, a, TODAY, file=("скан.pdf", PDF, "application/pdf"))
    ctx = ClubContext(seed.club.id, Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN))
    (doc,) = MailService(db, ctx, get_settings()).athlete_documents(a)
    assert doc["name"] == "Медична довідка Листовий Тест.pdf"


def test_a_file_that_is_gone_is_not_an_empty_page(admin_client: TestClient, db: Session) -> None:
    a = athlete(admin_client, "Зниклий", None)
    cert = _cert(admin_client, a, TODAY, file=("скан.pdf", PDF, "application/pdf"))
    row = db.get(MedicalCertificate, cert["id"])
    assert row is not None and row.file_key
    current_storage().delete(row.file_key)
    r = admin_client.get(f"/medical/{cert['id']}/file", headers={"accept": "text/html"})
    assert r.status_code == 404 and "<html" in r.text and "Цього файлу немає" in r.text
    r = admin_client.get(f"/medical/{cert['id']}/file", headers={"sec-fetch-dest": "image"})
    assert (r.status_code, r.content) == (404, b"")


def test_the_scan_of_a_proposal_is_saved_too(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    a = athlete(admin_client, "Пропоз", club(admin_client, "Дім", [seed.coach.id]))
    assert set_level(admin_client, seed, "medical", "propose") == 204
    file = ("скан.pdf", LONG, "application/pdf")
    change = _cert(coach_client, a, TODAY, file=file, expect=202)["change_id"]
    _saved(admin_client.get(f"/medical/changes/{change}/file"), "Медична довідка.pdf")
