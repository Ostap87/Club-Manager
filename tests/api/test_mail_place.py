"""The mail pages keep a person's place: the list with its filters, page and row after a
letter was read."""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterator
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.mail import service as mail_service
from app.modules.mail import sync
from app.modules.mail.fake import FakeServer
from app.modules.mail.models import MailFolder, MailMessage
from app.modules.mail.settings import MailEnv
from tests.api.test_athletes import ADULT
from tests.api.test_mail_sync import PASSWORD, connect, full_sync, inbox_raw
from tests.conftest import page_csrf

TOTAL = 60


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    queue: list[Callable[[], None]] = []
    monkeypatch.setattr(sync, "launcher", queue.append)
    return queue


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    e = MailEnv(_env_file=None, initial_max=500, prefetch_bodies=0)  # type: ignore[call-arg]
    monkeypatch.setattr(sync, "mail_env", lambda: e)
    monkeypatch.setattr(mail_service, "mail_env", lambda: e)
    s = FakeServer(password=PASSWORD)
    s.install()
    yield s
    FakeServer.uninstall()


@pytest.fixture
def box(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> dict[str, str]:
    """A mailbox with 60 unread letters: the second page of the list has ten."""
    for n in range(TOTAL):
        server.add("INBOX", inbox_raw(n, days_ago=n / 24))
    mb = connect(admin_client)["id"]
    full_sync(db, settings, mb)
    jobs.clear()
    inbox = db.query(MailFolder).filter_by(mailbox_id=mb, role="inbox").one()
    return {"mb": mb, "folder": inbox.id}


def _links(page: str) -> list[str]:
    found = re.findall(r'href="([^"]+)"[^>]*data-message="', page)
    return [html.unescape(h) for h in found]


def _attr(page: str, pattern: str) -> str:
    found = re.search(pattern, page)
    assert found, pattern
    return html.unescape(found[1])


def _state(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def _filters(box: dict[str, str], **more: str) -> dict[str, str]:
    return {**box, "mb": box["mb"], "q": "Лист", "unread": "True", "offset": "50", **more}


def _open(c: TestClient, box: dict[str, str], row: int = 3) -> tuple[str, str]:
    """A letter opened from the second page of a filtered list: its page and its id."""
    listing = c.get("/mail", params=_filters(box)).text
    links = _links(listing)
    assert len(links) == TOTAL - 50
    page = c.get(links[row])
    assert page.status_code == 200
    return page.text, _state(links[row])["m"]


def test_back_returns_to_the_same_list_page_and_row(
    admin_client: TestClient, box: dict[str, str]
) -> None:
    page, letter = _open(admin_client, box)
    back = _attr(page, r'href="([^"]+)" data-back-to-list')
    assert _state(back) == _filters(box, keep=letter)
    assert urlsplit(back).fragment == f"m-{letter}"
    listing = admin_client.get(back).text
    # The letter is read now and no longer "unread": it stays in its place and says why.
    assert _state(_links(listing)[3])["m"] == letter
    assert f'id="m-{letter}"' in listing and listing.count("data-kept") == 1
    # The letters beside the open one keep the list too.
    assert all(_state(h)["offset"] == "50" for h in _links(page))
    # The filter submitted again starts anew, without the letter that was kept.
    assert 'name="keep"' not in listing


def test_actions_in_a_letter_keep_the_list(
    admin_client: TestClient, box: dict[str, str], db: Session
) -> None:
    page, letter = _open(admin_client, box)
    listing = _attr(page, r'name="list" value="([^"]*)"')
    form = {"csrf_token": page_csrf(admin_client, "/mail"), "list": listing}
    athlete = admin_client.post("/api/v1/athletes", json=ADULT).json()["id"]

    def post(url: str, **data: str) -> str:
        r = admin_client.post(url, data={**form, **data}, follow_redirects=False)
        assert r.status_code == 303, r.text
        return str(r.headers["location"])

    here = _filters(box, m=letter)
    act = f"/mail/messages/{letter}"
    assert _state(post(f"{act}/flags", flagged="1")) == here
    assert _state(post(f"{act}/links", entity_type="athlete", entity_id=athlete)) == here
    linked = admin_client.get(f"/mail?m={letter}").text
    link = _attr(linked, r'action="(/mail/links/[^"]+/delete)"')
    assert _state(post(link)) == here
    assert _state(post(f"{act}/body/retry")) == here
    unread = post(f"{act}/flags", seen="0")
    assert _state(unread) == _filters(box, keep=letter) and unread.endswith(f"#m-{letter}")
    # A letter moved away: the same page, at the letter that took its place.
    order = [_state(h)["m"] for h in _links(page)]
    moved = post(f"{act}/move", target="archive")
    assert _state(moved) == _filters(box) and moved.endswith(f"#m-{order[4]}")
    # The last letter of the last page goes: the page before it, not an empty one.
    for m in db.query(MailMessage).filter(MailMessage.id.in_(order[:-1])):
        m.removed = True
    db.commit()
    last = post(f"/mail/messages/{order[-1]}/move", target="trash")
    assert "offset" not in _state(last) and _links(admin_client.get(last).text)


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example/",
        "//evil.example/mail",
        "mb=//evil.example&folder=%0d%0aX&offset=-5&next=//evil.example",
        "offset=abc&q=" + "x" * 500,
    ],
)
def test_the_list_named_by_a_request_is_checked(
    admin_client: TestClient, box: dict[str, str], bad: str
) -> None:
    _page, letter = _open(admin_client, box)
    data = {"csrf_token": page_csrf(admin_client, "/mail"), "flagged": "1"}
    for name in ("list", "back"):
        r = admin_client.post(
            f"/mail/messages/{letter}/flags", data={**data, name: bad}, follow_redirects=False
        )
        location = r.headers["location"]
        assert r.status_code == 303 and location.startswith("/mail?")
        assert "evil" not in location and "offset" not in location
        assert admin_client.get(location).status_code == 200
    page = admin_client.get("/mail/compose", params={"list": bad}).text
    assert 'name="list"' not in page and 'href="/mail?mb=' in page
