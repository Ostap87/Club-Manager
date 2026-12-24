"""Renewing many memberships at once: who is proposed what and who is left out with the
reason, one confirmation that makes all of it or nothing, no second membership whoever
presses twice, one request of a coach who may only propose, and the limits of a role."""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.models import AuditLog, ChangeRequest, Role
from app.modules.athletes.models import Athlete
from app.modules.membership.domain import period_end
from app.modules.membership.models import Membership
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_membership_discounts import MOTHER, person, rule_
from tests.api.test_membership_money import API, _m, _plan, _text
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day, page_csrf

TODAY = club_day()
URL = f"{API}/renewals"
PAGE = "/membership/renewals"


def d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def _preview(c: TestClient, **body: Any) -> dict[str, Any]:
    r = c.post(f"{URL}/preview", json=body)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _chosen(seen: dict[str, Any], *, all_: bool = False) -> list[dict[str, str]]:
    return [
        {"membership_id": r["membership_id"], "token": r["token"]}
        for r in seen["rows"]
        if r["proposed"] or all_
    ]


def _count(db: Session) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).select_from(Membership)) or 0)


def _reasons(seen: dict[str, Any]) -> dict[str, str]:
    return {s["athlete_id"]: s["reason"].rsplit(".", 1)[-1] for s in seen["skipped"]}


@pytest.fixture
def three(admin_client: TestClient) -> dict[str, str]:
    """Three people whose memberships end in three days, and the plan."""
    home, plan = club(admin_client, "Дім"), _plan(admin_client)
    out = {"plan": plan, "home": home}
    for key, name in (("a", "Альфа"), ("b", "Бета"), ("c", "Гамма")):
        who = athlete(admin_client, name, home)
        out[key] = who
        out["m" + key] = _m(admin_client, who, plan, start_date=d(-26), end_date=d(3))["id"]
    return out


def _form(html: str) -> dict[str, Any]:
    """The fields of the renewal form as a browser would send them."""
    out: dict[str, Any] = {"keep": [], "blocked": []}
    form = html[html.index("data-renewals>") : html.rindex("</form>")]
    for tag in re.findall(r"<input[^>]*>", form):
        name = re.search(r' name="([^"]+)"', tag)
        value = re.search(r' value="([^"]*)"', tag)
        if not name:
            continue
        text = unescape(value.group(1)) if value else ""
        if name.group(1) == "blocked":
            out["blocked"].append(text)
        elif name.group(1) == "keep":
            if " checked" in tag:
                out["keep"].append(text)
        else:
            out[name.group(1)] = text
    for name, inner in re.findall(r'<select[^>]* name="([^"]+)"[^>]*>(.*?)</select>', form, re.S):
        picked = re.search(r'value="([^"]*)" selected', inner)
        first = re.search(r'value="([^"]*)"', inner)
        out[name] = (picked or first).group(1)  # type: ignore[union-attr]
    return out


# ---- the preview ---------------------------------------------------------------------------


def test_the_preview_says_who_gets_what_and_changes_nothing(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    before = _count(db)
    seen = _preview(admin_client, tab="expiring")
    assert [r["athlete_id"] for r in seen["rows"]] == [three["a"], three["b"], three["c"]]
    row = seen["rows"][0]
    start = TODAY + timedelta(days=4)
    assert (row["start_date"], row["end_date"]) == (
        start.isoformat(),
        period_end(start, 1).isoformat(),
    )
    assert (row["price"], row["currency"], row["debt"]) == (
        "1200.00",
        "UAH",
        {"UAH": "1200.00"},
    )
    assert row["proposed"] and not row["notes"] and not row["errors"]
    assert (seen["skipped"], seen["unavailable"], seen["needs_approval"]) == ([], 0, False)
    assert _count(db) == before


def test_one_confirmation_makes_the_chosen_ones(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    seen = _preview(admin_client, tab="expiring")
    rows = [r for r in _chosen(seen) if r["membership_id"] != three["mc"]]
    r = admin_client.post(URL, json={"rows": rows})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], len(r.json()["created"])) == ("done", 2)
    left = _preview(admin_client, tab="expiring")
    assert [x["athlete_id"] for x in left["rows"]] == [three["c"]]
    [new] = [
        m for m in admin_client.get(f"{API}/athletes/{three['a']}").json() if m["id"] != three["ma"]
    ]
    assert (new["start_date"], new["price"], new["debt"]) == (d(4), "1200.00", "1200.00")
    log = db.scalars(select(AuditLog).where(AuditLog.entity_type == "membership_batch")).all()
    assert len(log) == 1
    assert "Продовжено абонементів: 2" in _text(admin_client.get("/admin/audit").text)


def test_pressing_twice_makes_no_second_membership(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    rows = _chosen(_preview(admin_client, tab="expiring"))
    assert admin_client.post(URL, json={"rows": rows}).status_code == 200
    made = _count(db)
    again = admin_client.post(URL, json={"rows": rows})
    assert (again.status_code, again.json()["detail"]) == (409, "state_changed")
    assert _count(db) == made
    seen = _preview(admin_client, membership_ids=[three["ma"], three["mb"]])
    assert seen["rows"] == []
    assert _reasons(seen) == {three["a"]: "renewed", three["b"]: "renewed"}


def test_two_people_at_once(admin_client: TestClient, three: dict[str, str], db: Session) -> None:
    before = _count(db)
    rows = _chosen(_preview(admin_client, tab="expiring"))
    gate, answers = threading.Barrier(4), []

    def press() -> None:
        gate.wait()
        answers.append(admin_client.post(URL, json={"rows": rows}).status_code)

    threads = [threading.Thread(target=press) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(answers) == [200, 409, 409, 409]
    assert _count(db) == before + 3


def test_a_price_changed_meanwhile_stops_everything(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    rows = _chosen(_preview(admin_client, tab="expiring"))
    r = admin_client.patch(
        f"{API}/plans/{three['plan']}",
        json={"name": "Місячний", "price": "1500", "duration_months": 1},
    )
    assert r.status_code == 200, r.text
    before = _count(db)
    assert admin_client.post(URL, json={"rows": rows}).status_code == 409
    assert _count(db) == before


def test_a_row_can_be_changed(admin_client: TestClient, three: dict[str, str]) -> None:
    other = _plan(admin_client, "Квартальний", "3000", duration_months=3)
    change = {"membership_id": three["ma"], "plan_id": other, "start_date": d(5)}
    [row] = _preview(admin_client, membership_ids=[three["ma"]], changes=[change])["rows"]
    end = period_end(TODAY + timedelta(days=5), 3).isoformat()
    assert (row["plan_id"], row["end_date"], row["price"]) == (other, end, "3000.00")
    # The token is of the change: without it the row promises something else.
    alone = {"membership_id": three["ma"], "token": row["token"]}
    assert admin_client.post(URL, json={"rows": [alone]}).status_code == 409
    assert admin_client.post(URL, json={"rows": [{**change, **alone}]}).status_code == 200

    bad = {"membership_id": three["mb"], "start_date": d(5), "end_date": d(4)}
    [row] = _preview(admin_client, membership_ids=[three["mb"]], changes=[bad])["rows"]
    assert row["errors"] == {"end_date": "membership.error.period"} and not row["proposed"]
    r = admin_client.post(URL, json={"rows": [{**bad, "token": row["token"]}]})
    assert r.status_code == 422


# ---- who is left out, and what is not ticked ------------------------------------------------


def test_who_is_left_out_is_named_with_the_reason(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    never = athlete(admin_client, "Новачок", three["home"])
    r = admin_client.post(f"{API}/{three['mb']}/freezes", json={"start_date": d(-1)})
    assert r.status_code == 201, r.text
    gone = db.get(Athlete, three["c"])
    assert gone is not None
    gone.status = "left"
    db.commit()
    people = [three["a"], three["b"], three["c"], never, "0" * 26]
    seen = _preview(admin_client, athlete_ids=people)
    assert [x["athlete_id"] for x in seen["rows"]] == [three["a"]]
    assert _reasons(seen) == {three["b"]: "open_freeze", three["c"]: "left", never: "none"}
    assert seen["unavailable"] == 1


def test_what_needs_a_look_is_not_ticked(admin_client: TestClient, three: dict[str, str]) -> None:
    home, plan = three["home"], three["plan"]
    away = athlete(admin_client, "Перерва", home)
    old = _m(admin_client, away, plan, start_date=d(-200), end_date=d(-170))
    valid = athlete(admin_client, "Чинний", home)
    now = _m(admin_client, valid, plan, start_date=d(-1), end_date=d(25))
    rows = {
        r["membership_id"]: r
        for r in _preview(admin_client, membership_ids=[old["id"], now["id"]])["rows"]
    }
    assert rows[old["id"]]["notes"] == ["membership.renewals.note.break"]
    assert rows[old["id"]]["start_date"] == TODAY.isoformat()
    assert rows[now["id"]]["notes"] == ["membership.renewals.note.still_valid"]
    assert not any(r["proposed"] for r in rows.values())

    # Days that another membership has: named, and made only when it is chosen.
    clash = {"membership_id": three["ma"], "start_date": d(1)}
    [row] = _preview(admin_client, membership_ids=[three["ma"]], changes=[clash])["rows"]
    assert row["overlaps"] == [three["ma"]] and not row["proposed"]
    r = admin_client.post(URL, json={"rows": [{**clash, "token": row["token"]}]})
    assert r.status_code == 200, r.text


def test_the_discount_is_counted_anew(admin_client: TestClient) -> None:
    plan = _plan(admin_client)
    first, second = (person(admin_client, n, None, MOTHER) for n in ("Перша", "Друга"))
    ids = [
        _m(admin_client, who, plan, start_date=d(-26), end_date=d(3))["id"]
        for who in (first, second)
    ]
    rule = rule_(admin_client)
    seen = _preview(admin_client, membership_ids=ids)
    single = admin_client.get(
        f"{API}/discounts/offer",
        params={"athlete_id": first, "plan_id": plan, "start_date": d(4)},
    ).json()
    for row in seen["rows"]:
        assert (row["base_price"], row["price"]) == ("1200.00", single["price"])
        assert row["discount_name"] == rule["name"]
    rows = _chosen(seen)
    assert admin_client.delete(f"{API}/discounts/rules/{rule['id']}").status_code == 204
    assert admin_client.post(URL, json={"rows": rows}).status_code == 409
    assert admin_client.post(
        URL, json={"rows": _chosen(_preview(admin_client, membership_ids=ids))}
    ).is_success


# ---- the page ------------------------------------------------------------------------------


def test_the_page_from_the_list_to_the_result(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    listed = admin_client.get("/membership?tab=expiring").text
    assert "Продовжити всіх (3)" in _text(listed) and f"{PAGE}?tab=expiring" in listed
    assert "data-renew-all" not in admin_client.get("/membership?tab=active").text
    sent = _form(admin_client.get(f"{PAGE}?tab=expiring").text)
    assert len(sent["keep"]) == 3
    sent["keep"] = [k for k in sent["keep"] if not k.startswith(three["mc"])]
    r = admin_client.post(PAGE, data=sent)
    text = _text(r.text)
    assert r.status_code == 200 and "Створено абонементів: 2" in text
    assert "Не позначено" in text and "Гамма" in text and "2 400 ₴" in text

    before = _count(db)
    twice = admin_client.post(PAGE, data=sent)
    assert twice.status_code == 409 and "data-renewals-stale" in twice.text
    assert _count(db) == before


def test_the_whole_list_is_what_its_filters_show(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    """The search and the filters of the list go along: nobody hidden by them is renewed."""
    for query, people in ((f"ends.min={d(4)}", 0), ("q=Бета", 1), (f"ends.max={d(3)}", 3)):
        page = admin_client.get(f"/membership?tab=expiring&{query}").text
        link = re.search(r'href="([^"]+)" data-renew-all', page)
        assert (link is not None) == bool(people), query
        if link is None:
            assert not _form(admin_client.get(f"{PAGE}?tab=expiring&{query}").text)["ids"]
            continue
        # The button comes with the results, which the filters replace on their own.
        assert page.index('id="results"') < link.start()
        assert f"Продовжити всіх ({people})" in _text(page)
        sent = _form(admin_client.get(unescape(link.group(1))).text)
        assert len(sent["ids"].split()) == len(sent["keep"]) == people, query
    sent = _form(admin_client.get(f"{PAGE}?tab=expiring&q=Бета").text)
    assert sent["ids"] == three["mb"]
    again = _form(admin_client.post(f"{PAGE}/preview", data=sent).text)
    assert again["back"] == sent["back"]
    done = admin_client.post(PAGE, data=sent).text
    assert "Створено абонементів: 1" in _text(done)
    back = re.search(r'href="(/membership\?tab=expiring[^"]*q=[^"]+)"', done)
    assert back and "Бета" not in _text(admin_client.get(unescape(back.group(1))).text).split(
        "Знайдено"
    )[-1].replace("«Бета»", "")


def test_a_row_is_opened_and_changed_on_the_page(
    admin_client: TestClient, three: dict[str, str]
) -> None:
    other = _plan(admin_client, "Квартальний", "3000", duration_months=3)
    mid = three["ma"]
    sent = _form(admin_client.get(f"{PAGE}?tab=expiring").text)
    opened = admin_client.post(f"{PAGE}/preview", data={**sent, "edit": mid})
    assert opened.status_code == 200
    sent = _form(opened.text)
    assert sent[f"plan_id:{mid}"] == three["plan"] and sent[f"base_price:{mid}"] == "1200.00"
    # Another plan: the end and the price nobody typed follow it.
    row = admin_client.post(f"{PAGE}/row", data={**sent, "row": mid, f"plan_id:{mid}": other})
    assert row.status_code == 200 and "<html" not in row.text
    assert "3 000 ₴" in _text(row.text) and 'value="3000.00"' in row.text
    # A price that was typed stays.
    sent = _form(
        admin_client.post(f"{PAGE}/preview", data={**sent, f"base_price:{mid}": "900"}).text
    )
    sent = _form(
        admin_client.post(f"{PAGE}/preview", data={**sent, f"start_date:{mid}": d(6)}).text
    )
    assert sent[f"base_price:{mid}"] == "900.00"
    assert sent[f"end_date:{mid}"] == period_end(TODAY + timedelta(days=6), 1).isoformat()
    # An error keeps the page and everybody else.
    r = admin_client.post(PAGE, data={**sent, f"base_price:{mid}": "abc"})
    assert r.status_code == 422 and "data-renewals-error" in r.text
    assert admin_client.post(PAGE, data=sent).status_code == 200


def test_a_plan_that_is_switched_off(admin_client: TestClient, three: dict[str, str]) -> None:
    new = _plan(admin_client, "Новий", "1300")
    off = {"name": "Місячний", "price": "1200", "duration_months": 1, "is_active": False}
    assert admin_client.patch(f"{API}/plans/{three['plan']}", json=off).status_code == 200
    html = admin_client.get(f"{PAGE}?tab=expiring").text
    sent = _form(html)
    assert sent["keep"] == [] and "data-renewals-instead" in html
    assert admin_client.post(PAGE, data=sent).status_code == 422  # nobody is ticked
    sent = _form(
        admin_client.post(f"{PAGE}/preview", data={**sent, f"instead:{three['plan']}": new}).text
    )
    assert len(sent["keep"]) == 3
    assert "3 900 ₴" in _text(admin_client.post(PAGE, data=sent).text)


def test_from_the_chosen_athletes(admin_client: TestClient, three: dict[str, str]) -> None:
    never = athlete(admin_client, "Новачок", three["home"])
    token = page_csrf(admin_client, "/athletes")
    r = admin_client.post(f"{PAGE}/selected", data={"csrf_token": token}, follow_redirects=False)
    assert r.headers["location"].startswith("/athletes")
    r = admin_client.post(
        "/athletes/csv/select", data={"csrf_token": token, "on": "1", "a": [three["a"], never]}
    )
    assert r.status_code == 200, r.text
    assert f'action="{PAGE}/selected"' in admin_client.get("/athletes").text
    r = admin_client.post(f"{PAGE}/selected", data={"csrf_token": token})
    assert r.status_code == 200 and "Абонемента ще не було" in _text(r.text)
    done = admin_client.post(PAGE, data=_form(r.text))
    assert "Створено абонементів: 1" in _text(done.text) and "Новачок" in done.text


# ---- rights --------------------------------------------------------------------------------


def test_a_coach_who_proposes_sends_one_request(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    three: dict[str, str],
    db: Session,
) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    for key in ("a", "b"):
        r = admin_client.patch(f"/api/v1/athletes/{three[key]}", json={"member_club": mine})
        assert r.status_code == 200, r.text
    set_level(admin_client, seed, "membership", "propose")
    before = _count(db)
    seen = _preview(coach_client, tab="expiring")
    assert seen["needs_approval"]
    assert {r["athlete_id"] for r in seen["rows"]} == {three["a"], three["b"]}
    # Somebody of another club, asked for by the id: only a number.
    foreign = _preview(coach_client, membership_ids=[three["mc"]])
    assert (foreign["rows"], foreign["skipped"], foreign["unavailable"]) == ([], [], 1)

    r = coach_client.post(PAGE, data=_form(coach_client.get(f"{PAGE}?tab=expiring").text))
    assert r.status_code == 200 and "Надіслано на схвалення абонементів: 2" in _text(r.text)
    assert _count(db) == before
    [cr] = db.scalars(select(ChangeRequest)).all()
    # Not twice: both wait for a decision now.
    assert set(_reasons(_preview(coach_client, tab="expiring")).values()) == {"waiting"}

    # One of the two is renewed by the administrator before the request is looked at.
    single = _preview(admin_client, membership_ids=[three["ma"]])
    assert _reasons(single) == {three["a"]: "waiting"}
    _m(admin_client, three["a"], three["plan"], start_date=d(4))
    page = _text(admin_client.get(f"/changes/{cr.id}").text)
    assert "Альфа" in page and "Бета" in page and "Уже є новіший абонемент" in page
    token = page_csrf(admin_client, f"/changes/{cr.id}")
    # Somebody of the request gets nothing: said and confirmed first.
    r = admin_client.post(f"/changes/{cr.id}/approve", data={"csrf_token": token})
    assert r.status_code == 409 and "буде пропущено 1 з 2" in _text(r.text)
    confirm = re.search(r'name="confirm" value="([^"]+)"', r.text)
    assert confirm
    data = {"csrf_token": token, "confirm": confirm.group(1)}
    r = admin_client.post(f"/changes/{cr.id}/approve", data=data)
    assert r.status_code == 200, r.text
    # The decided request still says who was left out.
    assert "Уже є новіший абонемент" in _text(admin_client.get(f"/changes/{cr.id}").text)
    assert _count(db) == before + 2  # the one by hand and the one approved
    db.expire_all()
    assert db.get(ChangeRequest, cr.id).status == "approved"  # type: ignore[union-attr]


def test_who_may_not_issue_may_not_renew(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, three: dict[str, str]
) -> None:
    set_level(admin_client, seed, "membership", "read")
    assert coach_client.get(f"{PAGE}?tab=expiring").status_code == 403
    assert coach_client.post(f"{URL}/preview", json={"tab": "expiring"}).status_code == 403
    body = {"rows": [{"membership_id": three["ma"], "token": "x"}]}
    assert coach_client.post(URL, json=body).status_code == 403


def test_a_debt_is_for_those_who_read_payments(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, three: dict[str, str]
) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    admin_client.patch(f"/api/v1/athletes/{three['a']}", json={"member_club": mine})
    set_level(admin_client, seed, "membership", "write")
    set_level(admin_client, seed, "membership.payment", "none")
    [row] = _preview(coach_client, tab="expiring")["rows"]
    assert row["debt"] == {}
    assert "data-renewal-debt" not in coach_client.get(f"{PAGE}?tab=expiring").text


# ---- a whole club ---------------------------------------------------------------------------


def test_two_hundred_people(admin_client: TestClient, seed: Seed, db: Session) -> None:
    plan = _plan(admin_client)
    rule_(admin_client)
    ctx = ClubContext(seed.club.id, Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN))
    for i in range(200):
        a = Athlete(
            club_id=ctx.club_id,
            last_name=f"Тестовий{i:03d}",
            first_name="Учень",
            birth_date=date(2012, 1, 1),
        )
        db.add(a)
        db.flush()
        db.add(
            Membership(
                club_id=ctx.club_id,
                athlete_id=a.id,
                plan_id=plan,
                start_date=TODAY - timedelta(days=26),
                end_date=TODAY + timedelta(days=3),
                price=1200,
                base_price=1200,
                currency="UAH",
            )
        )
    db.commit()
    started = time.perf_counter()
    html = admin_client.get(f"{PAGE}?tab=expiring").text
    shown = time.perf_counter() - started
    sent = _form(html)
    assert len(sent["keep"]) == 200 and len(html) < 1_000_000
    started = time.perf_counter()
    r = admin_client.post(PAGE, data=sent)
    saved = time.perf_counter() - started
    print(f"200 people: shown in {shown:.1f} s, made in {saved:.1f} s, {len(html)} bytes")
    assert r.status_code == 200 and "Створено абонементів: 200" in _text(r.text)
    assert shown < 10 and saved < 15


def test_two_single_forms_at_once_ask_the_second_one(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    before = _count(db)
    body = {"athlete_id": three["a"], "plan_id": three["plan"], "start_date": d(4)}
    gate, answers = threading.Barrier(3), []

    def press() -> None:
        gate.wait()
        answers.append(admin_client.post(API, json=body).status_code)

    threads = [threading.Thread(target=press) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(answers) == [201, 409, 409]
    assert _count(db) == before + 1


def test_an_old_request_does_not_issue_what_was_not_seen(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    three: dict[str, str],
    db: Session,
) -> None:
    """The plan was moved to another currency, or switched off, or the term is over."""
    mine = club(admin_client, "Мій", [seed.coach.id])
    for key in ("a", "b", "c"):
        admin_client.patch(f"/api/v1/athletes/{three[key]}", json={"member_club": mine})
    set_level(admin_client, seed, "membership", "propose")
    other = _plan(admin_client, "Інший", "500")
    plans = {"ma": three["plan"], "mb": other, "mc": three["plan"]}
    changes = [{"membership_id": three[k], "plan_id": p} for k, p in plans.items()]
    changes[2] |= {"start_date": d(-60), "end_date": d(-31)}
    body = {"membership_ids": [three[k] for k in plans], "changes": changes}
    seen = _preview(coach_client, **body)
    tokens = {r["membership_id"]: r["token"] for r in seen["rows"]}
    rows = [{**c, "token": tokens[c["membership_id"]]} for c in changes]
    r = coach_client.post(URL, json={"rows": rows})
    assert r.status_code == 202, r.text
    assert admin_client.delete(f"{API}/plans/{other}").status_code == 204
    euro = {"name": "Місячний", "price": "30", "duration_months": 1, "currency": "EUR"}
    assert admin_client.patch(f"{API}/plans/{three['plan']}", json=euro).status_code == 200
    before = _count(db)
    page = _text(admin_client.get(f"/changes/{r.json()['change_id']}").text)
    for text in ("Змінилася валюта тарифу", "Тариф вимкнено або видалено", "1 200 ₴"):
        assert text in page
    url = f"/api/v1/changes/{r.json()['change_id']}/approve"
    assert admin_client.post(url, json={"note": ""}).status_code == 409
    assert admin_client.post(url, json={"note": "", "confirm": True}).status_code == 422
    assert _count(db) == before


def test_a_term_that_is_over_is_not_issued_from_a_request(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, three: dict[str, str]
) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    admin_client.patch(f"/api/v1/athletes/{three['a']}", json={"member_club": mine})
    set_level(admin_client, seed, "membership", "propose")
    change = {"membership_id": three["ma"], "start_date": d(-60), "end_date": d(-31)}
    [row] = _preview(coach_client, membership_ids=[three["ma"]], changes=[change])["rows"]
    r = coach_client.post(URL, json={"rows": [{**change, "token": row["token"]}]})
    assert r.status_code == 202, r.text
    page = _text(admin_client.get(f"/changes/{r.json()['change_id']}").text)
    assert "Запропонований термін уже минув" in page


def test_a_late_start_is_not_ticked(admin_client: TestClient, three: dict[str, str]) -> None:
    late = athlete(admin_client, "Пізній", three["home"])
    old = _m(admin_client, late, three["plan"], start_date=d(-50), end_date=d(-20))
    [row] = _preview(admin_client, membership_ids=[old["id"]])["rows"]
    assert row["start_date"] == d(-19) and not row["proposed"]
    assert row["notes"] == ["membership.renewals.note.late"]


def test_an_opened_row_follows_the_plan_for_everybody(
    admin_client: TestClient, three: dict[str, str]
) -> None:
    new = _plan(admin_client, "Новий", "1300")
    off = {"name": "Місячний", "price": "1200", "duration_months": 1, "is_active": False}
    assert admin_client.patch(f"{API}/plans/{three['plan']}", json=off).status_code == 200
    sent = _form(admin_client.get(f"{PAGE}?tab=expiring").text)
    sent = _form(admin_client.post(f"{PAGE}/preview", data={**sent, "edit": three["ma"]}).text)
    assert sent[f"plan_id:{three['ma']}"] == ""
    sent[f"instead:{three['plan']}"] = new
    sent = _form(admin_client.post(f"{PAGE}/preview", data=sent).text)
    assert sent[f"plan_id:{three['ma']}"] == new and len(sent["keep"]) == 3
    # Unticked on purpose: another count of the page does not tick it again.
    sent["keep"] = sent["keep"][1:]
    assert len(_form(admin_client.post(f"{PAGE}/preview", data=sent).text)["keep"]) == 2


def test_a_free_plan_has_a_sum_too(admin_client: TestClient, three: dict[str, str]) -> None:
    free = _plan(admin_client, "Безкоштовний", "0")
    who = athlete(admin_client, "Дарунок", three["home"])
    _m(admin_client, who, free, start_date=d(-26), end_date=d(3))
    sent = _form(admin_client.get(f"{PAGE}?tab=expiring&plan={free}").text)
    assert "На суму 0 ₴." in _text(admin_client.post(PAGE, data=sent).text)


def test_what_a_person_typed_stays(admin_client: TestClient, three: dict[str, str]) -> None:
    """A later change of the start or of the plan leaves the typed end and price alone."""
    other = _plan(admin_client, "Інший", "3000")
    mid = three["ma"]
    sent = _form(admin_client.get(f"{PAGE}?tab=expiring").text)
    sent = _form(admin_client.post(f"{PAGE}/preview", data={**sent, "edit": mid}).text)
    sent |= {f"end_date:{mid}": d(50), f"base_price:{mid}": "800"}
    sent = _form(admin_client.post(f"{PAGE}/preview", data=sent).text)
    sent |= {f"start_date:{mid}": d(6), f"plan_id:{mid}": other}
    sent = _form(admin_client.post(f"{PAGE}/preview", data=sent).text)
    assert sent[f"end_date:{mid}"] == d(50) and sent[f"base_price:{mid}"] == "800.00"
    # Emptied, they are the program's again.
    sent |= {f"end_date:{mid}": "", f"base_price:{mid}": ""}
    sent = _form(admin_client.post(f"{PAGE}/preview", data=sent).text)
    assert sent[f"end_date:{mid}"] != d(50) and sent[f"base_price:{mid}"] == "3000.00"


def test_a_price_typed_just_before_the_button_is_shown_first(
    admin_client: TestClient, three: dict[str, str], db: Session
) -> None:
    mid = three["ma"]
    sent = _form(admin_client.get(f"{PAGE}?tab=expiring").text)
    sent = _form(admin_client.post(f"{PAGE}/preview", data={**sent, "edit": mid}).text)
    before = _count(db)
    r = admin_client.post(PAGE, data={**sent, f"base_price:{mid}": "555"})
    assert r.status_code == 409 and 'data-renewals-stale="counted"' in r.text
    assert "Поки ви переглядали" not in r.text and _count(db) == before
    sent = _form(r.text)
    assert admin_client.post(PAGE, data=sent).status_code == 200
    again = admin_client.post(PAGE, data=sent)  # the page of the result was reloaded
    assert again.status_code == 409 and 'data-renewals-stale="already"' in again.text


def test_odd_addresses(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, three: dict[str, str]
) -> None:
    ids = " ".join(f"x{i}" for i in range(501))
    token = page_csrf(admin_client, PAGE)
    r = admin_client.post(PAGE, data={"csrf_token": token, "ids": ids, "keep": "x1:y"})
    assert r.status_code == 400
    # A hidden list is not replaced by another one.
    mine = club(admin_client, "Мій", [seed.coach.id])
    admin_client.patch(f"/api/v1/athletes/{three['a']}", json={"member_club": mine})
    set_level(admin_client, seed, "membership", "write")
    ui_set(admin_client, "ui:membership.tab.expiring", False)
    r = coach_client.get(f"{PAGE}?tab=expiring", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/membership"
    assert coach_client.post(f"{URL}/preview", json={"tab": "expiring"}).status_code == 422
    r = admin_client.get(f"{PAGE}?tab=debtors", follow_redirects=False)
    assert r.status_code == 303


def test_withdrawn_and_approved_at_once(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    three: dict[str, str],
    db: Session,
) -> None:
    """One of the two counts, and what the request says is what was done."""
    mine = club(admin_client, "Мій", [seed.coach.id])
    admin_client.patch(f"/api/v1/athletes/{three['a']}", json={"member_club": mine})
    set_level(admin_client, seed, "membership", "propose")
    [row] = _preview(coach_client, membership_ids=[three["ma"]])["rows"]
    body = {"rows": [{"membership_id": three["ma"], "token": row["token"]}]}
    change = coach_client.post(URL, json=body).json()["change_id"]
    before = _count(db)
    url = f"/api/v1/changes/{change}"
    both = [
        lambda: admin_client.post(f"{url}/approve", json={"note": ""}),
        lambda: coach_client.post(f"{url}/withdraw"),
    ]
    with ThreadPoolExecutor(2) as pool:
        codes = [f.result().status_code for f in [pool.submit(x) for x in both]]
    assert codes.count(200) == 1, codes
    status = admin_client.get(url).json()["status"]
    assert _count(db) - before == (1 if status == "approved" else 0)
    assert (codes[0] == 200) == (status == "approved")
