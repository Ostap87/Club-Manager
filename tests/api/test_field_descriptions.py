"""On real pages every id named in an aria-describedby is there exactly once, also with two
forms of the same fields (core/partials/_form.html)."""

from __future__ import annotations

from collections import Counter

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.api.test_admin_rights import _routes
from tests.api.test_shop import _item
from tests.conftest import page_csrf
from tests.unit.test_page_behaviour import _parse


def _wrong(html: str) -> list[str]:
    page = _parse(html)
    ids = Counter(a["id"] for _, a in page.tags if a.get("id"))
    named = {i for _, a in page.tags for i in a.get("aria-describedby", "").split()}
    return sorted(f"{i} x{ids[i]}" for i in named if ids[i] != 1)


def test_every_page_without_parameters(app: FastAPI, admin_client: TestClient) -> None:
    checked, wrong = 0, {}
    for path in sorted({p for p, methods, _ in _routes(app) if "GET" in methods}):
        if "{" in path or path.startswith(("/api/", "/static")):
            continue
        r = admin_client.get(path, follow_redirects=False)
        if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
            continue
        checked += 1
        if found := _wrong(r.text):
            wrong[path] = found
    assert checked > 60 and wrong == {}


def test_two_forms_of_the_same_fields_with_an_error(admin_client: TestClient) -> None:
    item = _item(admin_client, sizes=["S", "M"])
    url = f"/shop/items/{item['id']}/stock"
    csrf = page_csrf(admin_client, url)
    admin_client.post(f"{url}/count", data={"csrf_token": csrf})
    html = admin_client.get(url).text
    assert html.count("data-correct-form") == 2 and _wrong(html) == []
    size = html.split('id="size-', 1)[1].split('"', 1)[0]
    data = {"number": "", "note": "", "was": "0", "csrf_token": csrf}
    r = admin_client.post(f"{url}/sizes/{size}/correct", data=data)
    assert r.status_code == 422 and _wrong(r.text) == []
    assert f'id="c-{size}-error"' in r.text or f'id="cn-{size}-error"' in r.text
