"""What stands in front of every route: the limit on the body of a request, the answer to
an error nobody handled, and the answer of a database that is not at this version."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from app.core import migrate
from app.core.db import get_db
from app.main import create_app
from tests.conftest import Seed, make_settings, page_csrf

MB = 1024 * 1024
SECURITY_HEADERS = (
    "content-security-policy",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
    "cache-control",
)


@pytest.fixture
def spooled(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """How many bytes of uploaded files the application wrote to the temporary folder."""
    written = {"n": 0}
    original = UploadFile.write

    async def counting(self: UploadFile, data: bytes) -> None:
        written["n"] += len(data)
        await original(self, data)

    monkeypatch.setattr(UploadFile, "write", counting)
    return written


def _chunks(size: int, piece: int = 256 * 1024) -> Iterator[bytes]:
    for _ in range(size // piece):
        yield b"\0" * piece


# ---- the body of a request -----------------------------------------------------------


def test_a_stranger_cannot_fill_the_temporary_folder(
    client: TestClient, spooled: dict[str, int]
) -> None:
    r = client.post(
        "/login",  # nobody signed in, no token: the form used to be read first
        files={"junk": ("junk.bin", b"\0" * (40 * MB), "application/octet-stream")},
        follow_redirects=False,
    )
    assert r.status_code == 413
    assert spooled["n"] == 0
    for name in SECURITY_HEADERS:
        assert name in r.headers, name
    assert "text/html" in r.headers["content-type"] and "20" in r.text  # the limit, in MB


def test_a_body_without_a_length_is_counted_as_it_comes(
    client: TestClient, spooled: dict[str, int]
) -> None:
    boundary = "x-boundary"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="junk"; filename="j.bin"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()

    def body() -> Iterator[bytes]:
        yield head
        yield from _chunks(40 * MB)
        yield f"\r\n--{boundary}--\r\n".encode()

    r = client.post(
        "/login",
        content=body(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        follow_redirects=False,
    )
    assert "content-length" not in r.request.headers
    assert r.status_code == 413
    assert spooled["n"] <= 21 * MB  # stopped at the limit, not at the end
    assert "content-security-policy" in r.headers


def test_a_route_that_reads_the_form_before_its_fields_is_cut_off_too(
    tmp_path: Path, template_db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The check of the token reads the form; what it raises when the body is cut off
    is neither raised on to the server nor logged as a failure."""
    (tmp_path / "scm.db").write_bytes(template_db.read_bytes())
    for env in ("test", "prod"):
        application = create_app(make_settings(tmp_path, env=env))
        try:
            with TestClient(application) as c, caplog.at_level("ERROR", logger="scm"):
                r = c.post(
                    "/exchange/import",
                    content=_chunks(40 * MB),
                    headers={"Content-Type": "multipart/form-data; boundary=x"},
                )
            assert r.status_code == 413 and "content-security-policy" in r.headers
            assert not [record for record in caplog.records if "Unhandled" in record.getMessage()]
        finally:
            get_db().engine.dispose()


def test_the_api_is_refused_in_its_own_words(client: TestClient) -> None:
    r = client.post("/api/v1/auth/login", content=b"x" * (21 * MB))
    assert r.status_code == 413 and r.json() == {"detail": "too_large"}
    assert "content-security-policy" in r.headers


def test_a_wrong_length_is_a_bad_request(client: TestClient) -> None:
    r = client.post("/login", content=b"x", headers={"Content-Length": "many"})
    assert r.status_code in (400, 413)


def test_a_file_a_little_too_large_is_still_answered_by_the_form(
    admin_client: TestClient,
) -> None:
    """Between the limit of a file and the limit of a request the page says it itself."""
    files = {"file": ("a.png", b"\x89PNG" + b"\0" * (16 * MB), "image/png")}
    r = admin_client.post("/admin/branding/logo", files=files)
    assert r.status_code != 413
    assert "Файл завеликий" in r.text


def test_an_upload_within_the_limits_still_works(admin_client: TestClient) -> None:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (300, 200), "red").save(out, "PNG")
    files = {"file": ("a.png", out.getvalue(), "image/png")}
    assert admin_client.post("/admin/branding/logo", files=files).status_code == 200


def test_a_module_names_the_larger_limit_of_its_own_routes(
    admin_client: TestClient, app: FastAPI
) -> None:
    from app.core.web.body_limit import limit_for

    limits = app.state.body_limits
    default = 20 * MB
    assert limit_for(limits, "/login") == default
    assert limit_for(limits, "/athletes/import") == default
    # An exchange package: 200 MB (SCM_EXCHANGE_MAX_PACKAGE_MB) and the fields of the form.
    for path in ("/exchange/import", "/api/v1/exchange/import/preview"):
        assert limit_for(limits, path) == 205 * MB, path
    assert limit_for(limits, "/exchange/import/commit") == default
    # A letter with attachments, a post with a file, the photos of a catalogue, the
    # photo and the consent of an athlete in one form.
    assert limit_for(limits, "/mail/compose") == 25 * MB
    assert limit_for(limits, "/telegram/posts") == 25 * MB
    assert limit_for(limits, "/shop/import") == limit_for(limits, "/api/v1/shop/import")
    assert 25 * MB < limit_for(limits, "/shop/import") <= 26 * MB
    assert limit_for(limits, "/athletes/new") == 35 * MB
    assert limit_for(limits, "/athletes/0123-abc/edit") == 35 * MB
    assert limit_for(limits, "/athletes/0123-abc/edit/more") == default

    # 30 MB of somebody signed in pass the gate of the exchange import (and are refused
    # as a package there).
    token = page_csrf(admin_client, "/exchange/import")
    r = admin_client.post(
        "/exchange/import",
        data={"csrf_token": token},
        files={"file": ("p.scmx", b"\0" * (30 * MB), "application/octet-stream")},
    )
    assert r.status_code != 413


def test_the_larger_limit_is_for_those_who_signed_in(
    client: TestClient, seed: Seed, spooled: dict[str, int]
) -> None:
    """A stranger gets the limit of the installation on every path, and so does a
    session that is made up or has ended."""
    files = {"file": ("p.scmx", b"\0" * (30 * MB), "application/octet-stream")}
    assert client.post("/exchange/import", files=files).status_code == 413
    client.cookies.set("scm_session", "made-up")
    assert client.post("/exchange/import", files=files).status_code == 413
    assert spooled["n"] == 0
    # Reading the page is nobody's upload: nothing is asked of the database for it.
    assert client.get("/exchange/import", follow_redirects=False).status_code != 413


def test_the_limit_follows_the_setting(tmp_path: Path, template_db: Path) -> None:
    (tmp_path / "scm.db").write_bytes(template_db.read_bytes())
    application = create_app(make_settings(tmp_path, max_upload_mb=1))
    try:
        with TestClient(application) as c:
            assert c.post("/login", content=b"x" * (7 * MB)).status_code == 413
            assert c.post("/login", content=b"x" * (5 * MB)).status_code != 413
    finally:
        get_db().engine.dispose()


# ---- an error nobody handled ----------------------------------------------------------


def _boom(app: FastAPI) -> None:
    @app.get("/zz-boom")
    def boom() -> None:
        raise RuntimeError("secret of Olena Koval, +380501234567")

    @app.get("/api/v1/zz-boom")
    def api_boom() -> None:
        raise RuntimeError("secret of Olena Koval, +380501234567")


def test_an_unhandled_error_is_answered_with_the_headers(app: FastAPI, seed: Seed) -> None:
    _boom(app)
    with TestClient(app, raise_server_exceptions=False) as c:
        page = c.get("/zz-boom")
        api = c.get("/api/v1/zz-boom")
    for r in (page, api):
        assert r.status_code == 500
        for name in SECURITY_HEADERS:
            assert name in r.headers, name
        assert "Olena" not in r.text and "Traceback" not in r.text
    assert 'data-error-page="500"' in page.text
    assert api.json() == {"detail": "internal_error"}


def test_the_developer_still_sees_the_error(app: FastAPI, seed: Seed) -> None:
    _boom(app)
    with TestClient(app) as c, pytest.raises(RuntimeError, match="Olena"):
        c.get("/zz-boom")


def test_production_logs_where_it_failed_and_not_what_was_said(
    tmp_path: Path, template_db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "scm.db").write_bytes(template_db.read_bytes())
    application = create_app(make_settings(tmp_path, env="prod"))
    _boom(application)
    try:
        # Nothing is raised to the server: its own log would print the message.
        with TestClient(application) as c, caplog.at_level("ERROR", logger="scm"):
            r = c.get("/api/v1/zz-boom?name=Olena")
        assert r.status_code == 500 and "content-security-policy" in r.headers
        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert "RuntimeError" in logged and "GET /api/v1/zz-boom" in logged
        assert "in api_boom" in logged
        assert "Olena" not in logged and "380501234567" not in logged
    finally:
        get_db().engine.dispose()


# ---- a database that is not at this version -------------------------------------------


def _behind(tmp_path: Path, target: str = "core@head") -> FastAPI:
    data = tmp_path / "data"
    data.mkdir()
    settings = make_settings(data)
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    settings.ensure_dirs()
    command.upgrade(cfg, target)  # the tables of the modules are not there
    return create_app(settings)


def test_a_database_behind_the_code_is_not_healthy(tmp_path: Path) -> None:
    application = _behind(tmp_path)
    try:
        with TestClient(application) as c:
            health = c.get("/healthz")
            page = c.get("/login", follow_redirects=False)
            api = c.get("/api/v1/auth/me")
            static = c.get("/static/css/app.css")
            post = c.post("/login", data={"username": "a", "password": "b"})
        assert health.status_code == 503
        assert health.json() == {"status": "error", "reason": "database_version"}
        for r in (page, post):
            assert r.status_code == 503 and "text/html" in r.headers["content-type"]
            assert "оновлюється" in r.text and "alembic" not in r.text.lower()
            assert r.headers["retry-after"] and "content-security-policy" in r.headers
        assert api.status_code == 503 and api.json() == {"detail": "updating"}
        assert static.status_code in (200, 404)  # the files of the page are not held back
    finally:
        get_db().engine.dispose()


def test_an_empty_database_is_not_healthy_either(tmp_path: Path) -> None:
    application = create_app(make_settings(tmp_path))
    try:
        with TestClient(application) as c:
            assert c.get("/healthz").status_code == 503
            assert c.get("/", follow_redirects=False).status_code == 503
    finally:
        get_db().engine.dispose()


def test_a_migrated_database_is_healthy(client: TestClient, app: FastAPI) -> None:
    assert app.state.database_current is True
    assert client.get("/healthz").json() == {"status": "ok"}
    # Before anybody exists the wizard is offered as before.
    assert client.get("/", follow_redirects=False).headers["location"] == "/setup"


def test_a_module_that_was_taken_out_does_not_hold_the_program(
    tmp_path: Path, template_db: Path
) -> None:
    """Its revision stays in the database; the installed code is all there."""
    from app.core.config import DEFAULT_MODULES

    (tmp_path / "scm.db").write_bytes(template_db.read_bytes())
    application = create_app(make_settings(tmp_path, modules=list(DEFAULT_MODULES)))
    try:
        with TestClient(application) as c:
            assert c.get("/healthz").json() == {"status": "ok"}
    finally:
        get_db().engine.dispose()


def test_the_check_does_not_load_the_modules_again(app: FastAPI) -> None:
    from app.core.config import Settings
    from app.core.modules.registry import registry

    settings: Settings = app.state.settings
    before = registry.generation
    assert migrate.database_current(settings) is True
    assert registry.generation == before
