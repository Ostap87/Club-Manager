"""The pages of the personal cabinet: a short first page, one subject on each of the others,
and the child that stays chosen between them."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import User
from app.modules.athletes.extensions import PORTAL_CARD, PORTAL_SECTIONS, PortalCard
from app.modules.athletes.models import MemberClub
from app.modules.groups.models import (
    TrainingGroup,
    TrainingGroupMember,
    TrainingSessionChange,
    TrainingSlot,
)
from app.modules.portal.pages import CHILD_COOKIE
from app.modules.private_training.models import PrivateTraining, PrivateTrainingAthlete
from tests.api.conftest_b import disable_module
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join, _link
from tests.conftest import Seed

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
            assert c.context is not None and c.section in PORTAL_SECTIONS and c.out, c.key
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
    _group(db, seed, first, day + timedelta(days=1))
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
