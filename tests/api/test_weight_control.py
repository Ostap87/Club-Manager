"""Weight control before a tournament: limits, states, the card, the widget, access."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from app.core.numbers import fmt_number
from app.modules.competitions.weight import Limit, evaluate, fmt_kg, parse_limit, table_limit
from tests.api.conftest_b import athlete, club, set_level
from tests.conftest import Seed, club_day

TODAY = club_day()
SOON = (TODAY + timedelta(days=12)).isoformat()
D = Decimal


def _tournament(client: TestClient, starts_on: str = SOON, name: str = "Kyiv Open") -> str:
    r = client.post("/api/v1/tournaments", json={"name": name, "starts_on": starts_on})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _enter(client: TestClient, athlete_id: str, tournament: str, weight_class: str = "") -> str:
    body = {"tournament_id": tournament, "weight_class": weight_class}
    r = client.post(f"/api/v1/athletes/{athlete_id}/registrations", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _weigh(client: TestClient, athlete_id: str, kg: str, on: date = TODAY) -> None:
    body = {"weight_kg": kg, "measured_on": on.isoformat()}
    r = client.post(f"/api/v1/athletes/{athlete_id}/weights", json=body)
    assert r.status_code == 201, r.text


def _control(client: TestClient, tournament: str) -> list[dict[str, Any]]:
    r = client.get(f"/api/v1/tournaments/{tournament}/weight-control")
    assert r.status_code == 200, r.text
    return list(r.json())


# ---- limits ---------------------------------------------------------------------------


def test_parse_limit() -> None:
    upper = {
        "-77": "77",
        "до 77 кг": "77",
        "77": "77",
        "77kg": "77",
        "−76,5 кг": "76.5",
        " -100.5 ": "100.5",
        "-76 (gi)": "76",
        "66-": "66",
        "не більше 66": "66",
        "Under 70 kg": "70",
        "76,000": "76",
    }
    for text, kg in upper.items():
        assert parse_limit(text) == Limit(None, D(kg)), text
    lower = ("+94", "94+", "94 кг+", "94kg +", "понад 94 кг", "Over 94", ">94", "≥ 94")
    for text in (*lower, "від 94", "94 і більше", "94 and above", "+94 (no-gi)"):
        assert parse_limit(text) == Limit(D("94"), None), text
    for text in ("70-77", "70 – 77 кг", "від 70 до 77 кг"):
        assert parse_limit(text) == Limit(D("70"), D("77")), text
    assert parse_limit("70,1–77") == Limit(D("70.1"), D("77"))
    assert parse_limit("Абсолютна") == Limit(None, None)
    # Words, ages, pounds, several numbers, impossible weights: unknown, never a guess.
    unknown = ("", None, "Light", "U18 -66", "U18-66", "77-70", "5", "-500", "1000")
    for text in (*unknown, "155 lbs", "U18", "M35", "Masters 36+", "середня 77", "76 або 82"):
        assert parse_limit(text) is None, text


def test_evaluate_and_format() -> None:
    limit = Limit(None, D("77"))
    assert evaluate("-77", limit, D("78.5")) == ("over", D("1.5"))
    assert evaluate("-77", limit, D("82")) == ("far", D("5"))  # more than 5% of 82 kg
    assert evaluate("-77", limit, D("77")) == ("ok", D("0"))
    assert evaluate("-77", limit, D("75.2")) == ("ok", D("-1.8"))
    assert evaluate("+94", Limit(D("94"), None), D("94")) == ("under", D("0"))
    assert evaluate("+94", Limit(D("94"), None), D("101")) == ("ok", None)
    assert evaluate("-77", limit, None) == ("no_weight", None)
    assert evaluate("Light", None, D("70")) == ("no_limit", None)
    assert evaluate(" ", None, D("70")) == ("no_class", None)
    assert [fmt_kg(D(x)) for x in ("77.0", "76.5", "-1.8", "0")] == ["77", "76,5", "1,8", "0"]
    shown = [fmt_number(x, signed=True) for x in (D("3.5"), -0.04, "88.15", None, "n/a")]
    assert shown == ["+3,5", "0", "+88,2", "", "n/a"]
    assert fmt_number(D("1536.0")) == "1536" and fmt_number(D("2.345"), 2) == "2,35"


def _category(name: str, max_kg: str, **over: Any) -> SimpleNamespace:
    base = {"discipline_id": None, "sex": None, "age_group": None, "min_kg": None}
    return SimpleNamespace(name=name, max_kg=D(max_kg), **{**base, **over})


def test_table_limit_takes_the_closest_category() -> None:
    reg = SimpleNamespace(weight_class=" light ", discipline_id="gi", age_category="Adult")
    man = SimpleNamespace(sex="male")
    table = [
        _category("Light", "76", discipline_id="gi", sex="male", min_kg=D("70")),
        _category("Light", "64", discipline_id="gi", sex="female"),  # another sex
        _category("Light", "73.5", discipline_id="nogi", sex="male"),  # another discipline
        _category("Light", "79"),  # fits, but says less
        _category("Feather", "70", discipline_id="gi", sex="male"),
    ]
    assert table_limit(table, reg, man) == Limit(D("70"), D("76"))  # type: ignore[arg-type]
    # Two equally good categories with different limits: no answer.
    twins = [
        _category("Light", "76", age_group="Adult"),
        _category("Light", "69", age_group="adult"),
    ]
    assert table_limit(twins, reg, man) is None  # type: ignore[arg-type]
    assert (
        table_limit(
            table, SimpleNamespace(weight_class="Heavy", discipline_id=None, age_category=None), man
        )
        is None
    )  # type: ignore[arg-type]


# ---- card, API, weigh-in ---------------------------------------------------------------


def _team(admin: TestClient, coaches: list[str] | None = None) -> dict[str, str]:
    """Seven entries, one per state, in one tournament 12 days from now."""
    home = club(admin, "Південь", coaches)
    t = _tournament(admin)
    plan = {
        "far": ("-76", "82"),
        "over": ("-76", "78"),
        "no_weight": ("-76", ""),
        "no_limit": ("Light", "74"),
        "no_class": ("", "74"),
        "under": ("+94", "90"),
        "ok": ("-76", "75"),
    }
    out = {"t": t, "club": home}
    for state, (weight_class, kg) in plan.items():
        out[state] = athlete(admin, state.title(), home)
        _enter(admin, out[state], t, weight_class)
        if kg:
            _weigh(admin, out[state], kg)
    return out


def test_states_in_the_api_card_and_profile(admin_client: TestClient) -> None:
    w = _team(admin_client)
    rows = _control(admin_client, w["t"])
    # The most urgent first.
    assert [r["state"] for r in rows] == [
        "far", "over", "no_weight", "no_limit", "no_class", "under", "ok"
    ]  # fmt: skip
    assert [r["athlete_id"] for r in rows] == [
        w[s] for s in ("far", "over", "no_weight", "no_limit", "no_class", "under", "ok")
    ]
    by = {r["state"]: r for r in rows}
    assert D(by["over"]["diff_kg"]) == 2 and D(by["over"]["limit_max_kg"]) == 76
    assert D(by["far"]["diff_kg"]) == 6 and D(by["ok"]["diff_kg"]) == -1
    assert D(by["under"]["limit_min_kg"]) == 94 and by["under"]["limit_max_kg"] is None
    assert by["no_weight"]["weight_kg"] is None and by["no_limit"]["limit_max_kg"] is None
    assert all(r["days_left"] == 12 and not r["stale"] for r in rows)
    assert by["ok"]["measured_on"] == TODAY.isoformat()

    page = admin_client.get(f"/tournaments/{w['t']}").text
    assert "data-weight-control" in page and page.count("data-weight-state=") == 7
    assert page.index('data-weight-state="far"') < page.index('data-weight-state="ok"')
    assert "Понад межу: 2" in page and "Зважити: 1" in page and "+6 кг" in page
    # The difference sits on its own line under the state, so the cell may wrap.
    diffs = re.findall(r'<span class="([^"]*)" data-weight-diff>', page)
    assert diffs and all("block" in c.split() and "whitespace-nowrap" not in c for c in diffs)
    assert f'action="/tournaments/{w["t"]}/weigh"' in page
    # On the athlete's own page: a badge next to the entry, only when above the limit.
    assert "data-overweight" in admin_client.get(f"/athletes/{w['over']}").text
    assert "data-overweight" not in admin_client.get(f"/athletes/{w['ok']}").text

    # A category of the club's table gives the limit of a class written in words.
    r = admin_client.post(
        "/admin/weight-categories",
        data={"name": "Light", "min_kg": "70", "max_kg": "73.5", "sex": "", "sort_order": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    light = next(r for r in _control(admin_client, w["t"]) if r["athlete_id"] == w["no_limit"])
    assert (light["state"], D(light["diff_kg"]), D(light["limit_min_kg"])) == ("over", D("0.5"), 70)
    # The names of the table are offered when an athlete is entered.
    athlete(admin_client, "Новий", w["club"])
    page = admin_client.get(f"/tournaments/{w['t']}").text
    assert 'list="weight-classes"' in page and '<option value="Light">' in page


def test_old_weighing_withdrawn_entry_and_started_tournament(admin_client: TestClient) -> None:
    home = club(admin_client, "Південь")
    t = _tournament(admin_client)
    old, gone = athlete(admin_client, "Давній", home), athlete(admin_client, "Знятий", home)
    _enter(admin_client, old, t, "-76")
    _weigh(admin_client, old, "75", TODAY - timedelta(days=15))
    reg = _enter(admin_client, gone, t, "-76")
    r = admin_client.patch(
        f"/api/v1/athletes/{gone}/registrations/{reg}",
        json={"tournament_id": t, "status": "withdrawn"},
    )
    assert r.status_code == 200, r.text
    rows = _control(admin_client, t)
    assert [(r["athlete_id"], r["state"], r["stale"]) for r in rows] == [(old, "ok", True)]
    page = admin_client.get(f"/tournaments/{t}").text
    assert "Зважити: 1" in page
    # The old date says so in words, not only in amber.
    stale = re.search(r"<span [^>]*data-weight-stale[^>]*>([^<]*)</span>", page)
    assert stale is not None and stale.group(1) == "давно"
    # A fresh weigh-in is not stale; the limit holds on the day of the tournament too.
    _weigh(admin_client, old, "75.5")
    assert _control(admin_client, t)[0]["stale"] is False
    assert "data-weight-stale" not in admin_client.get(f"/tournaments/{t}").text
    today = _tournament(admin_client, TODAY.isoformat(), "Today Cup")
    _enter(admin_client, old, today, "-76")
    assert "data-weight-control" in admin_client.get(f"/tournaments/{today}").text
    assert _control(admin_client, today)[0]["days_left"] == 0
    # Two entries of one athlete are one person to weigh; a started tournament has no card.
    twice = athlete(admin_client, "Двічі", home)
    _enter(admin_client, twice, t, "-70")
    gi = next(d["id"] for d in admin_client.get("/api/v1/disciplines").json())
    body = {"tournament_id": t, "weight_class": "-76", "discipline_id": gi}
    r = admin_client.post(f"/api/v1/athletes/{twice}/registrations", json=body)
    assert r.status_code == 201, r.text
    page = admin_client.get(f"/tournaments/{t}").text
    assert page.count('data-weight-state="no_weight"') == 2 and "Зважити: 1" in page
    assert "Потрібне зважування: 1" in admin_client.get("/").text
    r = admin_client.patch(
        f"/api/v1/tournaments/{today}",
        json={
            "name": "Today Cup",
            "starts_on": (TODAY - timedelta(days=1)).isoformat(),
            "ends_on": (TODAY + timedelta(days=1)).isoformat(),
        },
    )
    assert r.status_code == 200, r.text
    assert "data-weight-control" not in admin_client.get(f"/tournaments/{today}").text


def test_weigh_from_the_card(admin_client: TestClient) -> None:
    w = _team(admin_client)
    url = f"/tournaments/{w['t']}/weigh"
    r = admin_client.post(
        url, data={"athlete_id": w["over"], "weight_kg": "75,4"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == f"/tournaments/{w['t']}#weight"
    row = next(r for r in _control(admin_client, w["t"]) if r["athlete_id"] == w["over"])
    assert (row["state"], D(row["weight_kg"]), row["measured_on"]) == (
        "ok", D("75.4"), TODAY.isoformat()
    )  # fmt: skip
    # Nonsense is refused and changes nothing.
    r = admin_client.post(
        url, data={"athlete_id": w["over"], "weight_kg": "abc"}, follow_redirects=False
    )
    assert r.status_code == 303
    assert len(admin_client.get(f"/api/v1/athletes/{w['over']}/weights").json()) == 2
    # Only athletes entered in this tournament.
    stranger = athlete(admin_client, "Сторонній", w["club"])
    r = admin_client.post(
        url, data={"athlete_id": stranger, "weight_kg": "70"}, follow_redirects=False
    )
    assert r.status_code == 404
    assert admin_client.get(f"/api/v1/athletes/{stranger}/weights").json() == []


def test_coach_access_and_scope(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    w = _team(admin_client, [seed.coach.id])
    other = athlete(admin_client, "Чужий", club(admin_client, "Північ"))
    _enter(admin_client, other, w["t"], "-76")
    _weigh(admin_client, other, "90")
    for resource in ("tournament", "athlete.results", "athlete.core"):
        assert set_level(admin_client, seed, resource, "read") == 204
    page_url, api_url = f"/tournaments/{w['t']}", f"/api/v1/tournaments/{w['t']}/weight-control"
    weigh = {"athlete_id": w["over"], "weight_kg": "76"}

    # Weights hidden from the coach: no card, no API, no weigh-in, no badge, no widget.
    assert "data-weight-control" not in coach_client.get(page_url).text
    assert coach_client.get(api_url).status_code == 403
    assert coach_client.post(page_url + "/weigh", data=weigh).status_code == 403
    assert "data-overweight" not in coach_client.get(f"/athletes/{w['over']}").text
    assert "data-weight-widget" not in coach_client.get("/?home=1").text

    # Read: the card without the weigh-in column, only the coach's own athletes.
    assert set_level(admin_client, seed, "athlete.weight", "read") == 204
    page = coach_client.get(page_url).text
    assert "data-weight-control" in page and 'name="weight_kg"' not in page
    assert other not in {r["athlete_id"] for r in _control(coach_client, w["t"])}
    assert len(_control(admin_client, w["t"])) == 8
    assert coach_client.post(page_url + "/weigh", data=weigh).status_code == 403
    assert "data-weight-widget" in coach_client.get("/?home=1").text
    stranger = {"athlete_id": other, "weight_kg": "76"}

    # Propose: the weigh-in waits for the administrator.
    assert set_level(admin_client, seed, "athlete.weight", "propose") == 204
    assert 'name="weight_kg"' in coach_client.get(page_url).text
    r = coach_client.post(page_url + "/weigh", data=weigh, follow_redirects=False)
    assert r.status_code == 303
    assert len(admin_client.get(f"/api/v1/athletes/{w['over']}/weights").json()) == 1
    waiting = [
        c
        for c in admin_client.get("/api/v1/changes", params={"status": "pending"}).json()
        if c["entity_type"] == "athlete_weight"
    ]
    assert [(c["entity_id"], c["payload"]["weight_kg"]) for c in waiting] == [(w["over"], "76.0")]
    r = admin_client.post(f"/api/v1/changes/{waiting[0]['id']}/reject", json={"note": ""})
    assert r.status_code == 200, r.text

    # Write: saved at once; an athlete of another member club stays out of reach.
    assert set_level(admin_client, seed, "athlete.weight", "write") == 204
    r = coach_client.post(page_url + "/weigh", data=weigh, follow_redirects=False)
    assert r.status_code == 303
    assert len(admin_client.get(f"/api/v1/athletes/{w['over']}/weights").json()) == 2
    assert coach_client.post(page_url + "/weigh", data=stranger).status_code == 404
    assert len(admin_client.get(f"/api/v1/athletes/{other}/weights").json()) == 1

    # Without access to tournaments the widget stays, but does not link to their pages.
    assert set_level(admin_client, seed, "tournament", "none") == 204
    home = coach_client.get("/?home=1").text
    assert "data-weight-widget" in home and f"/tournaments/{w['t']}" not in home


def test_dashboard_widget(admin_client: TestClient) -> None:
    assert "data-weight-widget" not in admin_client.get("/").text  # nothing to do
    w = _team(admin_client)
    far_away = _tournament(admin_client, (TODAY + timedelta(days=45)).isoformat(), "Later")
    late = athlete(admin_client, "Пізній", w["club"])
    _enter(admin_client, late, far_away, "-60")
    _weigh(admin_client, late, "70")
    page = admin_client.get("/").text
    assert "data-weight-widget" in page
    start = page.index('aria-labelledby="w-weight_control"')
    home = page[start : page.index("</section>", start)]  # the widget, not the facts above
    assert home.count(f'href="/tournaments/{w["t"]}#weight"') == 3  # two above + "weigh"
    assert "+6 кг" in home and "+2 кг" in home and "Потрібне зважування: 1" in home
    assert f"/tournaments/{far_away}#weight" not in home  # beyond the 30 days
    # The badge on the profile goes away with the tournament.
    assert "data-overweight" in admin_client.get(f"/athletes/{late}").text
    later = admin_client.delete(f"/api/v1/tournaments/{far_away}")
    assert later.status_code == 204
    assert "data-overweight" not in admin_client.get(f"/athletes/{late}").text
    # Everybody in their class and weighed: the widget leaves the dashboard.
    for state, kg in (("far", "76"), ("over", "76"), ("no_weight", "70")):
        _weigh(admin_client, w[state], kg)
    assert "data-weight-widget" not in admin_client.get("/").text
