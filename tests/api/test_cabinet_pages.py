"""The pages of the personal cabinet: a short first page, one subject on each of the others,
and the child that stays chosen between them."""

from __future__ import annotations

import re
from datetime import date, timedelta
from html import unescape
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import ChangeRequest, User
from app.modules.athletes.extensions import (
    PORTAL_CARD,
    PORTAL_PROFILE,
    PORTAL_SECTIONS,
    PortalCard,
)
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.competitions.models import Registration, Tournament
from app.modules.groups.models import (
    TrainingGroup,
    TrainingGroupMember,
    TrainingSessionChange,
    TrainingSlot,
)
from app.modules.insurance.models import InsurancePolicy, PolicyUpload
from app.modules.medical.models import CertificateUpload, MedicalCertificate
from app.modules.portal.models import DECLINED
from app.modules.portal.pages import CHILD_COOKIE
from app.modules.private_training.models import PrivateTraining, PrivateTrainingAthlete
from tests.api.conftest_b import disable_module
from tests.api.test_portal import PASSWORD, TODAY, _athlete, _born, _invite, _join, _link
from tests.conftest import Seed, page_csrf

PAGES = ("training", "payment", "documents", "results", "profile")


def _summary(client: TestClient, aid: str) -> dict[str, Any]:
    r = client.get(f"/api/v1/my/athletes/{aid}/summary")
    assert r.status_code == 200, r.text
    return dict(r.json())


def _group(db: Session, seed: Seed, aid: str, day: date, start: str = "18:00") -> TrainingSlot:
    home = MemberClub(club_id=seed.club.id, name="Оболонь", color="blue")
    db.add(home)
    db.flush()
    group = TrainingGroup(
        club_id=seed.club.id,
        member_club_id=home.id,
        name="Вечірня",
        coach_user_id=seed.coach.id,
    )
    db.add(group)
    db.flush()
    since = TODAY - timedelta(days=30)
    slot = TrainingSlot(
        club_id=seed.club.id,
        group_id=group.id,
        weekday=day.isoweekday(),
        starts_at=start,
        ends_at="19:30",
        place="Зал 2",
        started_on=since,
    )
    db.add(slot)
    db.add(
        TrainingGroupMember(
            club_id=seed.club.id, group_id=group.id, athlete_id=aid, joined_on=since
        )
    )
    db.commit()
    return slot


@pytest.fixture
def family(app: FastAPI, admin_client: TestClient, db: Session) -> tuple[TestClient, str, str]:
    first = _athlete(admin_client, "Абрамчук", _born(9))
    second = _athlete(admin_client, "Яковенко", _born(12))
    parent = _join(app, _invite(admin_client, first, "parent")["url"], "mama")
    user = db.scalar(select(User).where(User.username == "mama"))
    assert user is not None
    _link(admin_client, second, user_id=user.id, relation="parent")
    return parent, first, second


def test_every_card_is_on_a_page_of_the_cabinet(app: FastAPI) -> None:
    from app.core.modules.registry import registry

    cards = [c for _m, c in registry.extensions(PORTAL_CARD) if isinstance(c, PortalCard)]
    assert cards
    for c in cards:
        if c.template:
            assert c.context is not None, c.key
            # The cards of «Особисті дані» are not in the API of the sections: such a module
            # answers with routes of its own.
            assert c.section == PORTAL_PROFILE or (c.section in PORTAL_SECTIONS and c.out), c.key
        else:  # a module with a page of its own gives only a line
            assert c.brief is not None, c.key


def test_the_first_page_has_no_cards_and_no_personal_data(family: tuple[Any, str, str]) -> None:
    parent, first, _second = family
    page = parent.get("/my").text
    assert "data-portal-card=" not in page and "+380501112233" not in page
    assert "+380501112233" in parent.get("/my/profile").text
    assert 'href="tel:+380501112233"' in parent.get("/my/profile").text
    # No certificate and no insurance: two lines that lead to the page of the documents.
    lines = _summary(parent, first)["lines"]
    assert [(x["tone"], x["href"]) for x in lines] == [
        ("warning", f"/my/documents?a={first}"),
        ("warning", f"/my/documents?a={first}"),
    ]
    assert _summary(parent, first)["sections"] == ["documents"]
    for name in PAGES:
        assert parent.get(f"/my/{name}").status_code == 200, name


def test_nothing_to_do_is_said_in_one_line(
    admin_client: TestClient, family: tuple[Any, str, str]
) -> None:
    parent, first, _second = family
    for module in ("medical", "insurance"):
        disable_module(admin_client, module, "athlete")
    page = parent.get("/my").text
    assert "data-portal-calm" in page and "data-portal-brief" not in page
    # The club took the cards away: the page is in neither menu, but still answers.
    assert 'href="/my/documents' not in page
    assert "data-portal-nothing" in parent.get("/my/documents").text
    assert _summary(parent, first)["sections"] == []


def test_the_chosen_child_stays_on_the_other_pages(family: tuple[Any, str, str]) -> None:
    parent, first, second = family

    def current(path: str) -> str:
        found = re.search(
            r'\?a=(\w+)" aria-current="page"', parent.get(path).text.split("data-portal-switch")[1]
        )
        assert found, path
        return found.group(1)

    assert current("/my") == first
    assert current(f"/my/documents?a={second}") == second
    assert parent.cookies.get(CHILD_COOKIE) == second
    for path in ("/my", "/my/documents", "/my/profile", "/my/training"):
        assert current(path) == second, path
    # An athlete of another family, asked for or in the cookie, is not shown.
    assert current("/my?a=NOPE") == second
    parent.cookies.set(CHILD_COOKIE, "NOPE")
    assert current("/my") == first


def test_an_athlete_of_another_family_is_refused(
    admin_client: TestClient, coach_client: TestClient, family: tuple[Any, str, str], app: FastAPI
) -> None:
    parent, first, _second = family
    other = _athlete(admin_client, "Сторонній", _born(10))
    for path in ("summary", *(f"cards/{s}" for s in PORTAL_SECTIONS)):
        assert parent.get(f"/api/v1/my/athletes/{other}/{path}").status_code == 404, path
        assert coach_client.get(f"/api/v1/my/athletes/{first}/{path}").status_code == 404, path
        with TestClient(app) as guest:
            assert guest.get(f"/api/v1/my/athletes/{first}/{path}").status_code == 401, path
    for name in ("", *(f"/{p}" for p in PAGES)):
        assert "Сторонній" not in parent.get(f"/my{name}?a={other}").text
    assert parent.get(f"/api/v1/my/athletes/{first}/cards/nope").status_code == 404
    # The staff has no cabinet.
    r = coach_client.get("/my/payment", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_the_next_training_and_the_cancelled_one_before_it(
    db: Session, seed: Seed, family: tuple[Any, str, str]
) -> None:
    parent, first, second = family
    tomorrow = TODAY + timedelta(days=1)
    slot = _group(db, seed, first, tomorrow)
    [one] = _summary(parent, first)["trainings"]
    assert (one["day"], one["starts_at"], one["title"]) == (
        tomorrow.isoformat(),
        "18:00",
        "Вечірня",
    )
    assert (one["place"], one["coach"], one["off"], one["state"]) == ("Зал 2", "Coach", False, "")
    page = parent.get(f"/my?a={first}").text
    assert "Завтра, 18:00–19:30" in page and "Зал 2" in page
    assert _summary(parent, second)["trainings"] == []  # the other child does not train there

    db.add(
        TrainingSessionChange(
            club_id=seed.club.id,
            group_id=slot.group_id,
            slot_id=slot.id,
            held_on=tomorrow,
            kind="cancelled",
            reason="Ремонт залу",
        )
    )
    db.commit()
    off, following = _summary(parent, first)["trainings"]
    assert off["off"] and off["state"] and "Ремонт залу" in off["note"]
    assert following["day"] == (tomorrow + timedelta(days=7)).isoformat() and not following["off"]
    assert 'data-portal-training="off"' in parent.get(f"/my?a={first}").text


def test_a_private_training_may_be_the_next_one(
    db: Session, seed: Seed, family: tuple[Any, str, str]
) -> None:
    parent, first, _second = family
    day = TODAY + timedelta(days=2)
    slot = _group(db, seed, first, day + timedelta(days=1))
    group, athlete = db.get(TrainingGroup, slot.group_id), db.get(Athlete, first)
    assert group is not None and athlete is not None
    athlete.member_club_id = group.member_club_id
    training = PrivateTraining(
        club_id=seed.club.id,
        held_on=day,
        starts_at="09:00",
        duration_min=90,
        coach_user_id=seed.coach.id,
        note="Лише для тренера",
    )
    training.participants.append(PrivateTrainingAthlete(club_id=seed.club.id, athlete_id=first))
    db.add(training)
    db.commit()
    [one] = _summary(parent, first)["trainings"]
    assert (one["day"], one["starts_at"], one["ends_at"]) == (day.isoformat(), "09:00", "10:30")
    assert "Лише для тренера" not in str(one)
    assert one["key"] == "" and one["action"] is None  # an absence notice is about a group
    training.held_on = day + timedelta(days=1)  # the day of the group: both are named
    db.commit()
    both = _summary(parent, first)["trainings"]
    assert [(x["starts_at"], x["action"] is None) for x in both] == [
        ("09:00", True),
        ("18:00", False),
    ]
    cards = parent.get(f"/api/v1/my/athletes/{first}/cards/training").json()
    assert "private_training" in {c["key"] for c in cards}
    assert "Лише для тренера" not in str(cards)


def test_the_menu_and_the_bar_lead_to_the_daily_things(
    db: Session, seed: Seed, family: tuple[Any, str, str]
) -> None:
    parent, first, _second = family
    _group(db, seed, first, TODAY + timedelta(days=1))
    page = parent.get("/my").text
    bar = re.findall(r'class="bottom-nav-item[^"]*"[^>]*href="([^"]+)"', page) or re.findall(
        r'href="([^"]+)"[^>]*class="bottom-nav-item', page
    )
    assert bar[:3] == ["/my", "/my/training", "/my/messages"]


def test_a_guest_returns_to_the_page_of_the_same_child(
    app: FastAPI, family: tuple[Any, str, str]
) -> None:
    _parent, _first, second = family
    with TestClient(app) as phone:  # no cookie of a chosen child here
        r = phone.get(f"/my/payment?a={second}", follow_redirects=False)
        assert r.status_code == 303
        login = r.headers["location"]
        assert parse_qs(urlsplit(login).query)["next"] == [f"/my/payment?a={second}"]
        form = phone.get(login).text
        kept = re.search(r'name="next" value="([^"]*)"', form)
        assert kept is not None
        r = phone.post(
            "/login",
            data={
                "username": "mama",
                "password": PASSWORD,
                "next": unescape(kept.group(1)),
                "csrf_token": page_csrf(phone, login),
            },
            follow_redirects=False,
        )
        assert r.status_code == 303 and r.headers["location"] == f"/my/payment?a={second}"
    with TestClient(app) as phone:  # an address of another site is still not kept
        assert "evil" not in phone.get("/login?next=//evil.example/%3Fa=1").text


def test_the_calm_line_names_the_child_and_the_other_tab_is_marked(
    admin_client: TestClient, family: tuple[Any, str, str]
) -> None:
    parent, first, second = family
    disable_module(admin_client, "insurance", "athlete")
    r = admin_client.post(
        "/api/v1/medical/certificates",
        data={
            "athlete_id": first,
            "issued_on": TODAY.isoformat(),
            "valid_until": (TODAY + timedelta(days=200)).isoformat(),
        },
    )
    assert r.status_code == 201, r.text
    page = parent.get(f"/my?a={first}").text
    calm = page.split("data-portal-calm", 1)[1].split("</p>", 1)[0]
    assert "Абрамчук" in calm
    tabs = page.split("data-portal-switch", 1)[1].split("</nav>", 1)[0].split("<a ")[1:]
    marks = {("a=" + second) in tab: "data-portal-pressing" in tab for tab in tabs}
    assert marks == {False: False, True: True}  # only the other child needs something
    assert "(є важливе)" in tabs[1]


def test_a_request_and_its_decision_are_named_on_the_first_page(
    admin_client: TestClient, db: Session, family: tuple[Any, str, str]
) -> None:
    parent, first, second = family

    def lines(aid: str = first) -> list[tuple[str, str]]:
        found = _summary(parent, aid)["lines"]
        return [(x["tone"], x["text"]) for x in found if x["href"] == f"/my/profile?a={aid}"]

    assert lines() == []
    r = parent.post(f"/api/v1/my/athletes/{first}/changes", json={"email": "new@example.com"})
    assert r.is_success, r.text
    [(tone, text)] = lines()
    assert tone == "muted" and "чекає" in text and lines(second) == []
    change = db.scalar(select(ChangeRequest).where(ChangeRequest.entity_id == first))
    assert change is not None
    r = admin_client.post(f"/api/v1/changes/{change.id}/reject", json={"note": "Ні"})
    assert r.status_code == 200, r.text
    [(tone, text)] = lines()
    assert tone == "warning" and "відхилив" in text
    assert f'href="/my/profile?a={first}"' in parent.get(f"/my?a={first}").text
    # A decision is news for a week.
    db.expire_all()
    change = db.get(ChangeRequest, change.id)
    assert change is not None and change.decided_at is not None
    change.decided_at -= timedelta(days=8)
    db.commit()
    assert lines() == []


def test_the_pages_stay_cheap_with_three_children(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    family: tuple[Any, str, str],
) -> None:
    """The menu asks which pages have a card for some child: each card is drawn once a
    request, and none any more once a child has one on the page."""
    parent, first, _second = family
    engine = db.get_bind()

    def counted(path: str) -> int:
        seen: list[str] = []

        def watch(*args: Any) -> None:
            seen.append(args[2])

        event.listen(engine, "before_cursor_execute", watch)
        try:
            assert parent.get(path).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", watch)
        return len(seen)

    _group(db, seed, first, TODAY + timedelta(days=1))  # a page of trainings
    r = admin_client.put("/api/v1/membership/payment-details", json={"note": "На рецепції"})
    assert r.status_code == 200, r.text
    paths = ("/my", *(f"/my/{p}" for p in PAGES))
    two = {p: counted(f"{p}?a={first}") for p in paths}
    third = _athlete(admin_client, "Третя", _born(8))
    user = db.scalar(select(User).where(User.username == "mama"))
    assert user is not None
    _link(admin_client, third, user_id=user.id, relation="parent")
    more = {p: counted(f"{p}?a={first}") - n for p, n in two.items()}
    print("queries", two, more)
    assert more.pop("/my") <= 40, two  # its lines are looked for, to mark the tab
    assert max(more.values()) <= 20, more


@pytest.mark.parametrize(
    ("path", "section"),
    [
        ("/my/absence", "training"),
        ("/my/medical", "documents"),
        ("/my/insurance", "documents"),
        ("/my/tournaments", "results"),
    ],
)
def test_the_pages_of_the_modules_keep_the_child_and_lead_back_to_their_section(
    family: tuple[Any, str, str], path: str, section: str
) -> None:
    parent, _first, second = family
    parent.get(f"/my?a={second}")
    page = parent.get(path).text
    assert f'class="breadcrumb hit-area" href="/my/{section}?a={second}"' in page
    assert f'href="{path}?a={second}" aria-current="page"' in page


def test_a_photo_of_a_certificate_on_the_first_page(
    family: tuple[Any, str, str], seed: Seed, db: Session
) -> None:
    parent, first, _second = family

    def lines() -> list[tuple[str, str]]:
        found = _summary(parent, first)["lines"]
        return [(x["tone"], x["text"]) for x in found if "ото" in x["text"]]

    assert lines() == []
    photo = CertificateUpload(club_id=seed.club.id, athlete_id=first, author_name="Олена")
    db.add(photo)
    db.commit()
    assert lines() == [("muted", "Фото довідки чекає на перевірку клубом")]  # nothing to do
    photo.status, photo.decided_at, photo.decision_note = DECLINED, utcnow(), "Не видно дати"
    db.commit()
    assert lines() == [("warning", "Фото довідки не підійшло: надішліть інше")]
    data = parent.get(f"/api/v1/my/athletes/{first}/cards/documents").json()
    assert next(c["data"]["photo"] for c in data if c["key"] == "medical") == DECLINED


def test_only_a_near_tournament_the_athlete_is_entered_for_is_on_the_first_page(
    family: tuple[Any, str, str], seed: Seed, db: Session
) -> None:
    parent, first, second = family
    for name, days, entered in (("Кубок", 10, True), ("Далекий", 60, True), ("Чужий", 5, False)):
        t = Tournament(
            club_id=seed.club.id, name=name, starts_on=TODAY + timedelta(days=days), hidden=False
        )
        db.add(t)
        db.flush()
        if entered:
            db.add(Registration(club_id=seed.club.id, tournament_id=t.id, athlete_id=first))
    db.commit()

    def lines(aid: str) -> list[str]:
        return [x["text"] for x in _summary(parent, aid)["lines"] if "/my/results" in x["href"]]

    assert len(lines(first)) == 1 and "Кубок" in lines(first)[0]
    assert lines(second) == []
    html = parent.get(f"/my/results?a={second}").text  # all of them are on the page
    assert "Кубок" in html and "Далекий" in html and "Чужий" in html


@pytest.mark.parametrize("module", ["medical", "insurance"])
def test_a_document_entered_after_the_answer_asks_for_no_other_photo(
    family: tuple[Any, str, str], seed: Seed, db: Session, module: str
) -> None:
    parent, first, _second = family
    now = utcnow()
    whose = {"club_id": seed.club.id, "athlete_id": first}
    dates = {"valid_until": TODAY + timedelta(days=200), "created_at": now - timedelta(hours=2)}
    document: MedicalCertificate | InsurancePolicy
    photo: CertificateUpload | PolicyUpload
    if module == "medical":
        document = MedicalCertificate(**whose, **dates, issued_on=TODAY)
        photo = CertificateUpload(**whose, author_name="Олена")
    else:
        document = InsurancePolicy(**whose, **dates, provider="Демо", valid_from=TODAY)
        photo = PolicyUpload(**whose, author_name="Олена")
    photo.status, photo.decided_at = DECLINED, now - timedelta(hours=1)
    photo.decision_note = "Не видно дати"
    db.add_all([document, photo])
    db.commit()

    def asked() -> bool:
        return any("надішліть інше" in x["text"] for x in _summary(parent, first)["lines"])

    assert asked()  # the document was there before the photo: it was about another one
    document.created_at = now
    db.commit()
    assert not asked()
    assert "Не видно дати" not in parent.get(f"/my/documents?a={first}").text
