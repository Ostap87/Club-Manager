"""The filter bar of the administration's lists: the accounts, the change requests, the
trash and the deliveries of notices."""

from __future__ import annotations

import html as h
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from app.core.clock import club_context
from app.core.context import Actor
from app.core.db import get_db, utcnow
from app.core.filters import back_to
from app.core.models import ChangeRequest, Club, Role, User, UserClub
from app.core.trash import TrashService
from app.modules.athletes.models import Athlete
from app.modules.medical.models import MedicalCertificate
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_admin_rights import _signed_in, _staff
from tests.api.test_admin_rights_followups import _give
from tests.conftest import Seed, club_day, page_csrf

ACCOUNTS = "/admin/users"


@contextmanager
def queries() -> Iterator[list[str]]:
    """The statements sent to the database meanwhile."""
    seen: list[str] = []

    def watch(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", watch)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", watch)


def _people(db: Session, club: Club, names: list[str], role: str = "athlete") -> list[User]:
    """Accounts of people who have signed in once."""
    made = [
        User(username=f"{role}{n:02}", display_name=name, password_hash="x", last_login_at=utcnow())
        for n, name in enumerate(names)
    ]
    db.add_all(made)
    db.flush()
    db.add_all(UserClub(user_id=u.id, club_id=club.id, role=role) for u in made)
    db.commit()
    return made


def _cards(html: str) -> list[str]:
    return re.findall(r'data-user-card="([^"]+)"', html)


def test_accounts_by_name_login_and_page(admin_client: TestClient, db: Session, seed: Seed) -> None:
    _people(db, seed.club, ["Ґалаґан Мар’яна", *(f"Кабінетна {n:02}" for n in range(24))])
    first = admin_client.get(f"{ACCOUNTS}?kind=cabinet").text
    assert len(_cards(first)) == 20 and "Знайдено: 25" in first
    # The Ukrainian order: «Ґ» goes first; the filter stays on the next page.
    assert _cards(first)[0] == "athlete00" and "kind=cabinet&amp;page=2" in first
    assert len(_cards(admin_client.get(f"{ACCOUNTS}?kind=cabinet&page=2").text)) == 5
    for q in ("галаган мар'яна", "мар`ян", "ATHLETE00"):
        assert _cards(admin_client.get(ACCOUNTS, params={"q": q}).text) == ["athlete00"], q
    assert _cards(admin_client.get(f"{ACCOUNTS}?kind=staff").text) == ["admin", "coach"]
    nobody = admin_client.get(f"{ACCOUNTS}?q=немає").text
    assert "За цими умовами нікого не знайдено." in nobody and "data-filter-reset" in nobody


def test_accounts_by_state_role_and_sign_in(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    off, gone, new = _people(db, seed.club, ["Вимкнена", "Видалена", "Нова"], "coach")
    off.is_active = False
    gone.is_active, gone.deleted_at = False, utcnow()
    new.last_login_at = None
    db.commit()
    page = admin_client.get(ACCOUNTS).text
    assert 'name="state"' in page and 'name="signed"' in page and 'name="kind"' not in page
    assert _cards(admin_client.get(f"{ACCOUNTS}?state=off").text) == ["coach00"]
    found = admin_client.get(f"{ACCOUNTS}?state=off&deleted=true").text
    assert _cards(found) == ["coach00"] and 'name="deleted" value="true"' in found
    assert "coach01" in _cards(admin_client.get(f"{ACCOUNTS}?deleted=true&q=видалена").text)
    assert "coach02" in _cards(admin_client.get(f"{ACCOUNTS}?signed=never").text)
    assert "coach00" not in _cards(admin_client.get(f"{ACCOUNTS}?signed=never").text)
    assert _cards(admin_client.get(f"{ACCOUNTS}?role=admin").text) == ["admin"]


def test_invitations_answer_the_filters(admin_client: TestClient, seed: Seed) -> None:
    for name, role in (("Мар'ян", "coach"), ("Олена", "reception")):
        body = {"display_name": name, "role": role}
        assert admin_client.post("/api/v1/admin/invitations", json=body).status_code == 201
    every = admin_client.get(ACCOUNTS).text
    assert every.count('data-invitation="pending"') == 2
    page = admin_client.get(f"{ACCOUNTS}?invite=pending&role=reception").text
    assert not _cards(page) and page.count("data-invitation=") == 1 and "Знайдено: 1" in page
    assert "data-invitation=" not in admin_client.get(f"{ACCOUNTS}?invite=expired").text
    assert admin_client.get(f"{ACCOUNTS}?q=мар’ян").text.count("data-invitation=") == 1
    assert "data-invitation=" not in admin_client.get(f"{ACCOUNTS}?state=active&q=олена").text


def test_filters_do_not_name_the_hidden_accounts(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The super-administrator and the people of another club are not found, counted or
    offered as a choice."""
    other = Club(name="Інший", slug="other")
    db.add(other)
    db.commit()
    _people(db, other, ["Чужа Людина"])
    seed.admin.last_login_at = None
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    seed.coach.last_login_at = utcnow()
    db.commit()
    page = deputy.get(ACCOUNTS).text
    assert "Знайдено: 2" in page and "Чужа" not in page
    assert 'name="signed"' not in page and 'name="kind"' not in page
    for query in ("q=admin", "q=чужа", "signed=never", "kind=cabinet", "state=off"):
        page = deputy.get(f"{ACCOUNTS}?{query}").text
        assert not _cards(page) and "Знайдено: 0" in page, query


def test_accounts_ask_the_database_the_same_for_many(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _people(db, seed.club, ["Перша", "Друга"])
    admin_client.get(ACCOUNTS)
    with queries() as few:
        admin_client.get(ACCOUNTS)
    _people(db, seed.club, [f"Людина {n}" for n in range(60)], Role.COACH.value)
    with queries() as many:
        assert len(_cards(admin_client.get(ACCOUNTS).text)) == 20
    assert len(many) <= len(few) + 1


# ---- the change requests -----------------------------------------------------------------


def _request(
    db: Session, seed: Seed, author: User, entity: str, entity_id: str, **extra: object
) -> None:
    db.add(
        ChangeRequest(
            club_id=seed.club.id,
            entity_type=entity,
            entity_id=entity_id,
            action="update",
            payload={"nickname": "Нове"},
            before={"nickname": None},
            requested_by=author.id,
            requested_by_name=author.display_name,
            **extra,
        )
    )
    db.commit()


def _requests(html: str) -> list[str]:
    return re.findall(r'<p class="break-words font-medium sm:truncate">([^<]*)</p>', html)


def test_requests_by_person_author_kind_and_page(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    mine = athlete(admin_client, "Дар'євська", home)
    other = athlete(admin_client, "Чужинська", home)
    for _n in range(32):
        _request(db, seed, seed.coach, "athlete", mine)
    _request(db, seed, seed.admin, "athlete", other)
    _request(db, seed, seed.admin, "athlete_weight", other, status="approved")

    page = admin_client.get("/admin/changes").text
    assert len(_requests(page)) == 30 and "Знайдено: 33" in page
    found = admin_client.get("/admin/changes?q=дарєвськ").text
    assert "Знайдено: 32" in found and set(_requests(found)) == {"Дар&#39;євська Тест"}
    assert "&amp;page=2" in found
    assert len(_requests(admin_client.get("/admin/changes?q=дарєвськ&page=2").text)) == 2
    assert "Знайдено: 32" in admin_client.get("/admin/changes?q=coach").text  # the author
    assert _requests(admin_client.get("/admin/changes?q=чужин").text) == ["Чужинська Тест"]
    every = admin_client.get("/admin/changes?q=чужин&status=all").text
    assert len(_requests(every)) == 2 and 'name="status" value="all"' in every
    weight = admin_client.get("/admin/changes?status=all&kind=athlete_weight").text
    assert len(_requests(weight)) == 1
    nothing = admin_client.get("/admin/changes?q=немає").text
    assert "За цими умовами запитів не знайдено." in nothing

    # A coach without the right to decide has only the requests of their own, and is not
    # offered the kinds of the others.
    page = coach_client.get("/changes?status=all").text
    assert "Знайдено: 32" in page and 'name="kind"' not in page
    for query in ("q=чужин", "q=admin", "kind=athlete_weight&status=approved"):
        assert "Чужинська" not in coach_client.get(f"/changes?status=all&{query}").text


def test_a_request_of_an_unknown_kind_does_not_stop_the_list(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    known = athlete(admin_client, "Відома", None)
    _request(db, seed, seed.coach, "athlete", known)
    _request(db, seed, seed.coach, "gone_module_record", known)
    for query in ("", "?q=відома", "?status=all"):
        r = admin_client.get(f"/admin/changes{query}")
        assert r.status_code == 200 and _requests(r.text) == ["Відома Тест"], query


def test_a_line_of_a_request_says_that_the_record_changed(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    one = athlete(admin_client, "Конфліктна", club(admin_client, "Дім"))
    _request(db, seed, seed.coach, "athlete", one)
    assert "Конфлікт<" not in admin_client.get("/admin/changes").text
    person = db.get(Athlete, one)
    assert person is not None
    person.nickname = "Інше"
    db.commit()
    assert "Конфлікт<" in admin_client.get("/admin/changes").text


def test_requests_ask_the_database_once_for_the_names(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    people = [athlete(admin_client, f"Людина{n:02}", home) for n in range(12)]
    for one in people[:2]:
        _request(db, seed, seed.coach, "athlete", one, status="rejected")
    address = "/admin/changes?status=rejected&q=людина"
    admin_client.get(address)
    with queries() as few:
        admin_client.get(address)
    for one in people[2:]:
        _request(db, seed, seed.coach, "athlete", one, status="rejected")
    with queries() as many:
        assert len(_requests(admin_client.get(address).text)) == 12
    assert len(many) == len(few)


def test_a_decision_leads_back_to_the_list_as_it_was(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete", "propose")
    home = club(admin_client, "Дім", [seed.coach.id])
    one = athlete(admin_client, "Дар'євська", home)
    for _n in range(5):
        _request(db, seed, seed.coach, "athlete", one)
    ids = list(db.scalars(select(ChangeRequest.id).order_by(ChangeRequest.id)))
    asked = "status=pending&kind=athlete&q=%D0%B4%D0%B0%D1%80"
    listed = admin_client.get(f"/admin/changes?{asked}").text
    links = {h.unescape(x) for x in re.findall(r'href="(/changes/[^"]+)"', listed)}
    assert len(links) == 5
    opened = next(x for x in links if ids[0] in x)
    page = admin_client.get(opened).text
    end = opened.partition("?")[2]
    assert "kind=athlete" in end and "q=%D0%B4%D0%B0%D1%80" in end
    assert f'href="/admin/changes?{end}"' in h.unescape(page)

    def post(client: TestClient, id_: str, what: str, query: str = end) -> str:
        r = client.post(
            f"/changes/{id_}/{what}?{query}",
            data={"csrf_token": page_csrf(client)},
            follow_redirects=False,
        )
        assert r.status_code == 303, (what, r.text)
        return str(r.headers["location"])

    assert post(admin_client, ids[0], "approve") == f"/admin/changes?{end}"
    assert post(admin_client, ids[1], "reject") == f"/admin/changes?{end}"
    # Somebody was first: the page of the request, which still knows the list.
    assert post(admin_client, ids[1], "reject") == f"/changes/{ids[1]}?{end}"
    assert post(admin_client, ids[2], "close") == f"/changes/{ids[2]}?{end}"
    assert post(coach_client, ids[3], "withdraw") == f"/changes?{end}"
    # Nothing but the filters of the list is taken from the address.
    away = "next=//evil.example&status=pending&page=2%0d%0aX:1"
    assert post(admin_client, ids[4], "reject", away) == (
        "/admin/changes?status=pending&page=2%0D%0AX%3A1"
    )


# ---- the trash -----------------------------------------------------------------------------


def _trashed(html: str) -> list[str]:
    return re.findall(r'data-trash-item="([^"]+)"', html)


def test_trash_by_title_person_and_page(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _staff(admin_client, db, "deputy", "admin")
    home = club(admin_client, "Дім")
    kept = athlete(admin_client, "Жива", home)
    gone = athlete(admin_client, "Лук'яненко", home)
    now = utcnow()
    deputy_id = db.scalar(select(User.id).where(User.username == "deputy"))
    db.add_all(
        MedicalCertificate(
            club_id=seed.club.id,
            athlete_id=kept,
            issued_on=club_day(),
            valid_until=club_day(),
            deleted_at=now,
            deleted_by=seed.admin.id,
        )
        for _n in range(60)
    )
    # The oldest of all: it was beyond the end of the list.
    old = {"deleted_at": now - timedelta(days=5), "deleted_by": deputy_id}
    db.execute(update(Athlete).where(Athlete.id == gone).values(**old))
    db.commit()

    first = admin_client.get("/admin/trash").text
    assert len(_trashed(first)) == 50 and "Знайдено: 61" in first
    assert len(_trashed(admin_client.get("/admin/trash?page=2").text)) == 11
    kind = "/admin/trash?kind=medical_certificate"
    assert "kind=medical_certificate&amp;page=2" in admin_client.get(kind).text
    assert _trashed(admin_client.get("/admin/trash?q=лукяненк").text) == ["athlete"]
    assert "Знайдено: 60" in admin_client.get("/admin/trash?q=жива").text
    assert _trashed(admin_client.get(f"/admin/trash?who={deputy_id}").text) == ["athlete"]
    nothing = admin_client.get(f"{kind}&q=лукяненк").text
    assert "видалених записів не знайдено" in nothing and not _trashed(nothing)

    # What empties the whole trash is not offered beside a part of it.
    assert "data-trash-purge-all" in first
    for query in ("?q=жива", "?kind=athlete", f"?who={deputy_id}"):
        assert "data-trash-purge-all" not in admin_client.get(f"/admin/trash{query}").text

    # The super-administrator stays a neutral word for the others, in the choice as well.
    page = _signed_in(app, "deputy").get("/admin/trash").text
    assert seed.admin.id not in page
    assert 'value="admin">адміністратор' in page

    # A button of a row leads back to the list as it was filtered, and nowhere else.
    r = admin_client.post(
        f"/admin/trash/athlete/{gone}/restore",
        headers={"referer": "http://testserver/admin/trash?kind=athlete&q=x"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/admin/trash?kind=athlete&q=x"


def test_a_record_restored_while_the_trash_opens_is_left_out(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    ids = [athlete(admin_client, name, home) for name in ("Перша", "Друга")]
    db.execute(update(Athlete).where(Athlete.id.in_(ids)).values(deleted_at=utcnow()))
    db.commit()
    svc = TrashService(
        db, club_context(db, seed.club.id, Actor(seed.admin.id, "A", seed.club.id, Role.ADMIN))
    )
    found = svc.deleted("athlete")
    db.execute(update(Athlete).where(Athlete.id == ids[0]).values(deleted_at=None))
    db.commit()
    assert [i.id for i in svc.load(found)] == [ids[1]]
    assert [key[1] for key in svc.titles(found)] == [ids[1]]


def test_the_way_back_to_a_list_is_that_list_only() -> None:
    def back(referer: str) -> str:
        headers = [(b"referer", referer.encode())]
        request = Request({"type": "http", "headers": headers})
        return back_to(request, "/lessons")

    assert back("https://club.example/lessons?q=a&page=2") == "/lessons?q=a&page=2"
    assert back("https://club.example/lessons/new?q=a") == "/lessons"
    assert back("") == "/lessons"
    assert back("https://other.example/x?/lessons") == "/lessons"


def test_trash_asks_the_database_the_same_for_many(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")

    def bin_one(n: int) -> None:
        one = athlete(admin_client, f"Людина{n:02}", home)
        db.add(
            MedicalCertificate(
                club_id=seed.club.id,
                athlete_id=one,
                issued_on=club_day(),
                valid_until=club_day(),
                deleted_at=utcnow(),
            )
        )
        db.commit()

    for n in range(2):
        bin_one(n)
    for address in ("/admin/trash", "/admin/trash?q=людина"):
        admin_client.get(address)
    with queries() as few:
        admin_client.get("/admin/trash?q=людина")
    for n in range(2, 14):
        bin_one(n)
    with queries() as many:
        assert len(_trashed(admin_client.get("/admin/trash?q=людина").text)) == 14
    assert len(many) == len(few)


# ---- the deliveries of notices -------------------------------------------------------------


def _deliveries(html: str) -> int:
    return (
        html.split("data-deliveries", 1)[1].count('class="row-head')
        if ("data-deliveries" in html)
        else 0
    )


def test_deliveries_by_recipient_kind_and_page(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    log = "/admin/notifications"
    person = _people(db, seed.club, ["В'ячеслав Поштовий"])[0]

    def add(n: int, **values: object) -> None:
        row = {"kind": "birthday", "channel": "email", "title": f"Подія {n}", "status": "sent"}
        row |= {"recipient": f"box{n:02}@example.com", "dedup_key": f"key-{n}", **values}
        db.add(Delivery(club_id=seed.club.id, **row))

    for n in range(23):
        add(n)
    mine = {"channel": "in_app", "recipient": person.id, "recipient_user_id": person.id}
    add(30, kind="my.birthday", status="failed", **mine)
    head = {"channel": "in_app", "recipient": seed.admin.id, "recipient_user_id": seed.admin.id}
    add(31, kind="medical_expiring", **head)
    other = Club(name="Інший", slug="other")
    db.add(other)
    db.flush()
    db.add(
        Delivery(
            club_id=other.id,
            kind="custom",
            channel="email",
            recipient="box99@example.com",
            title="Чуже",
            dedup_key="other",
        )
    )
    db.commit()

    page = admin_client.get(log).text
    assert _deliveries(page) == 20 and "Знайдено: 25" in page
    assert 'value="custom"' not in page.split('id="log"', 1)[1]  # of another club
    found = admin_client.get(f"{log}?q=EXAMPLE.com&kind=birthday").text
    assert "Знайдено: 23" in found and "kind=birthday&amp;page=2#log" in found
    assert _deliveries(admin_client.get(f"{log}?q=example.com&kind=birthday&page=2").text) == 3
    assert _deliveries(admin_client.get(f"{log}?q=box99").text) == 0
    assert _deliveries(admin_client.get(f"{log}?q=100%25").text) == 0
    by_name = admin_client.get(f"{log}?q=вячеслав&status=failed").text
    assert _deliveries(by_name) == 1 and "Поштовий" in by_name
    assert _deliveries(admin_client.get(f"{log}?q=вячеслав&status=sent").text) == 0
    assert _deliveries(admin_client.get(f"{log}?channel=in_app").text) == 2

    # The super-administrator is neither named nor found by name for the others.
    _staff(admin_client, db, "deputy", "admin")
    assert _deliveries(admin_client.get(f"{log}?q=admin").text) == 1
    deputy_id = db.scalar(select(User.id).where(User.username == "deputy"))
    assert deputy_id
    _give(admin_client, deputy_id, "admin.options", "write")
    deputy = _signed_in(app, "deputy")
    assert deputy.get(log).status_code == 200
    assert _deliveries(deputy.get(f"{log}?q=admin").text) == 0

    # A notice about the program's own failure is the owner's: no search, no number and no
    # choice tells the others that there is one.
    number = re.compile(r"Знайдено: \d+")
    before = number.findall(deputy.get(log).text)
    add(40, kind="program_trouble", recipient="owner@example.com")
    db.commit()
    assert _deliveries(admin_client.get(f"{log}?q=owner@&kind=program_trouble").text) == 1
    page = deputy.get(log).text
    assert before and number.findall(page) == before
    assert "program_trouble" not in page.split('id="log"', 1)[1]
    assert _deliveries(deputy.get(f"{log}?q=owner@").text) == 0
