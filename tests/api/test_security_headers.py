"""The headers of the pages, and the description of the API that production keeps closed."""

from __future__ import annotations

import base64
import hashlib
import io
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.db import get_db
from app.core.storage import LocalStorage, file_response
from app.core.storage.images import PICTURE_POLICY
from app.main import create_app
from tests.conftest import make_settings


def test_styles_come_from_our_own_files_only(admin_client: TestClient) -> None:
    csp = admin_client.get("/").headers["content-security-policy"]
    assert "style-src 'self';" in csp and "unsafe-inline" not in csp


def test_the_offline_page_names_the_hash_of_its_styles(client: TestClient) -> None:
    r = client.get("/offline")
    style = re.search(r"<style>(.*?)</style>", r.text, re.S)
    assert style is not None
    digest = base64.b64encode(hashlib.sha256(style.group(1).encode()).digest()).decode()
    csp = r.headers["content-security-policy"]
    assert f"style-src 'sha256-{digest}'" in csp and "unsafe" not in csp


@pytest.mark.parametrize(
    ("env", "chosen", "status"),
    [("prod", None, 404), ("prod", True, 200), ("dev", None, 200), ("dev", False, 404)],
)
def test_the_description_of_the_api(
    tmp_path: Path, template_db: Path, env: str, chosen: bool | None, status: int
) -> None:
    (tmp_path / "scm.db").write_bytes(template_db.read_bytes())
    app = create_app(make_settings(tmp_path, env=env, api_docs_enabled=chosen))
    try:
        with TestClient(app) as c:
            assert c.get("/api/v1/openapi.json").status_code == status
            # The page asks for a session; without the setting there is no page at all.
            docs = c.get("/api/docs", follow_redirects=False).status_code
            assert docs == (404 if status == 404 else 401)
            # The API itself and the tools that ask the application are not concerned.
            assert c.get("/api/v1/auth/me").status_code == 401
        assert "/api/v1/athletes" in app.openapi()["paths"]
    finally:
        get_db().engine.dispose()


def test_a_file_where_a_text_belongs_is_a_mistake_not_a_failure(admin_client: TestClient) -> None:
    r = admin_client.post(
        "/api/v1/medical/certificates", files={"athlete_id": ("a.txt", b"x", "text/plain")}
    )
    assert r.status_code == 422 and r.json()["detail"] == "validation_error"


def _picture(kind: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (300, 200), "red").save(out, kind)
    return out.getvalue()


HTML = b"<!doctype html><script>alert(1)</script>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


def test_only_a_real_picture_has_the_policy_of_pictures(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)

    def policy(ext: str, data: bytes) -> str | None:
        storage.put(f"c/a/x.{ext}", data)
        r = file_response(storage, f"c/a/x.{ext}")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert not re.search("html|svg|xml", r.headers["content-type"])
        return r.headers.get("content-security-policy")

    for ext, kind in (("jpg", "JPEG"), ("png", "PNG"), ("webp", "WEBP")):
        assert policy(ext, _picture(kind)) == PICTURE_POLICY
        # Something else under the name of a picture, and another kind of picture.
        for other in (HTML, SVG, b"", _picture("GIF")):
            assert policy(ext, other) is None
    for ext in ("svg", "html", "htm", "xml", "pdf"):
        for data in (HTML, SVG, _picture("PNG")):
            assert policy(ext, data) is None
    # Without scripts, and nobody shows it in a frame.
    assert "script" not in PICTURE_POLICY and "default-src 'none'" in PICTURE_POLICY
    assert PICTURE_POLICY.endswith("; sandbox") and "frame-ancestors 'none'" in PICTURE_POLICY


def test_the_policy_of_a_picture_reaches_the_browser(admin_client: TestClient) -> None:
    files = {"file": ("a.png", _picture("PNG"), "image/png")}
    assert admin_client.post("/admin/branding/logo", files=files).status_code == 200
    r = admin_client.get("/branding/logo")
    assert r.headers["content-type"] == "image/png"
    assert r.headers["content-security-policy"] == PICTURE_POLICY
