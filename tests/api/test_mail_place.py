"""The mail pages keep a person's place: the list with its filters, page and row after a
letter was read, and what was chosen in a letter that was refused."""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.storage import current_storage
from app.modules.athletes.models import Athlete
from app.modules.mail import service as mail_service
from app.modules.mail import sync
from app.modules.mail.fake import FakeServer
from app.modules.mail.models import MailFolder, MailMessage
from app.modules.mail.settings import MailEnv
from app.modules.medical.models import MedicalCertificate
from tests.api.test_athletes import ADULT
from tests.api.test_mail_sync import PASSWORD, connect, full_sync, inbox_raw
from tests.conftest import club_day, page_csrf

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


def test_moving_a_letter_that_is_on_another_page_by_now_keeps_the_page(
    admin_client: TestClient, box: dict[str, str]
) -> None:
    """Opened from the second page; it is on the first one by the time of the click."""
    first = _links(admin_client.get("/mail", params=box).text)
    letter = _state(first[10])["m"]
    r = admin_client.post(
        f"/mail/messages/{letter}/move",
        data={
            "csrf_token": page_csrf(admin_client, "/mail"),
            "target": "archive",
            "list": urlencode({**box, "offset": "50"}),
        },
        follow_redirects=False,
    )
    assert _state(r.headers["location"]) == {**box, "offset": "50"}
    assert len(_links(admin_client.get(r.headers["location"]).text)) == TOTAL - 51


@pytest.mark.parametrize("q", ["", "Лист"])
def test_a_page_far_behind_the_list_leads_to_its_last_one_at_once(
    admin_client: TestClient, box: dict[str, str], monkeypatch: pytest.MonkeyPatch, q: str
) -> None:
    letter = _state(_links(admin_client.get("/mail", params=box).text)[3])["m"]
    reads: list[int] = []
    original = mail_service.MailService.messages

    def counted(self: mail_service.MailService, *args: object, **kw: object) -> object:
        reads.append(1)
        return original(self, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(mail_service.MailService, "messages", counted)
    place = {**box, "offset": "5000", **({"q": q} if q else {})}
    r = admin_client.post(
        f"/mail/messages/{letter}/move",
        data={
            "csrf_token": page_csrf(admin_client, "/mail/compose"),
            "target": "archive",
            "list": urlencode(place),
        },
        follow_redirects=False,
    )
    assert _state(r.headers["location"]) == {**place, "offset": "50"}
    assert len(reads) <= 2
    for url, refused in (("/mail", 400), (f"/api/v1/mail/mailboxes/{box['mb']}/messages", 422)):
        assert admin_client.get(url, params={"offset": "9" * 30}).status_code == refused


def test_a_folder_that_is_gone_leads_to_the_inbox(
    admin_client: TestClient, box: dict[str, str]
) -> None:
    """The settings were changed or the server renamed the folder while a letter was open."""
    letter = _state(_links(admin_client.get("/mail", params=box).text)[3])["m"]
    gone = {**box, "folder": "01ARZ3NDEKTSV4RRFFQ69G5FAV", "offset": "50"}
    data = {"csrf_token": page_csrf(admin_client, "/mail"), "list": urlencode(gone)}
    for action, more in (("flags", {"flagged": "1"}), ("move", {"target": "archive"})):
        r = admin_client.post(f"/mail/messages/{letter}/{action}", data={**data, **more})
        assert r.status_code == 200, action
        assert _state(_links(r.text)[0])["folder"] == box["folder"]
    # Folders of the API stay exact.
    url = f"/api/v1/mail/mailboxes/{box['mb']}/messages"
    assert admin_client.get(url, params={"folder": gone["folder"]}).status_code == 404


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


# ---- a refused letter --------------------------------------------------------------------


def test_a_refused_letter_keeps_the_documents_and_names_the_lost_files(
    admin_client: TestClient, db: Session, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)["id"]
    one, other = (
        admin_client.post("/api/v1/athletes", json={**ADULT, "last_name": name}).json()["id"]
        for name in ("Перший", "Другий")
    )
    today = club_day()
    keys = {}
    for who, n in ((one, 1), (one, 2), (one, 3), (other, 4)):
        athlete = db.get(Athlete, who)
        assert athlete is not None
        key = f"{athlete.club_id}/medical/scan{n}.pdf"
        current_storage().put(key, b"%PDF-1.4 scan")
        db.add(
            MedicalCertificate(
                club_id=athlete.club_id,
                athlete_id=who,
                issued_on=today,
                valid_until=today + timedelta(days=100),
                file_key=key,
            )
        )
        keys[n] = key
    db.commit()
    name = "<b>план</b> " + "д" * 300 + ".txt"

    def send(documents: list[str], to: str) -> str:
        r = admin_client.post(
            "/mail/compose",
            data={
                "csrf_token": page_csrf(admin_client, "/mail"),
                "mailbox_id": mb,
                "athlete_id": one,
                "to": to,
                "subject": "Довідки",
                "body": "Текст",
                "documents": documents,
            },
            files=[("files", (name, b"plan", "text/plain"))],
        )
        assert r.status_code == 422
        return r.text

    page = send([keys[1], keys[2]], "not-an-address")
    ticked = re.findall(r'name="documents" value="([^"]+)" checked', page)
    assert sorted(ticked) == [keys[1], keys[2]]
    lost = _attr(page, r"(?s)<div[^>]*data-files-again>(.*?)</div>")
    assert "план" in lost and "<b>план" not in lost and "д" * 150 not in lost
    # Somebody else's document is never offered back, the allowed one stays chosen.
    page = send([keys[1], keys[4]], "a@example.org")
    assert re.findall(r'name="documents" value="([^"]+)" checked', page) == [keys[1]]
    assert keys[4] not in page
