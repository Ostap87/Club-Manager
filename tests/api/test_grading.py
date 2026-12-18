"""Grading readiness: next step, thresholds, the list, access."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.regalia.grading import Requirement, Rules, months_between, next_step
from app.modules.sport.models import Rank
from tests.api.conftest_b import athlete, club, disable_module, nav_hrefs, set_level
from tests.api.test_attendance import _session
from tests.api.test_regalia import _discipline, _rank
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day

TODAY = club_day()


def _ago(days: int) -> date:
    return TODAY - timedelta(days=days)


def _award(client: TestClient, athlete_id: str, rank: str, stripes: int, on: date) -> None:
    body = {"rank_id": rank, "stripes": stripes, "awarded_on": on.isoformat()}
    r = client.post(f"/api/v1/athletes/{athlete_id}/ranks", json=body)
    assert r.status_code == 201, r.text


def _rules(client: TestClient, expect: int = 200, **body: Any) -> dict[str, Any]:
    r = client.put("/api/v1/grading/rules", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _list(client: TestClient, **params: str) -> list[dict[str, Any]]:
    r = client.get("/api/v1/grading", params=params)
    assert r.status_code == 200, r.text
    return list(r.json())


# ---- the next step ----------------------------------------------------------------------


def _belt(name: str, order: int, max_stripes: int = 4) -> Any:
    return SimpleNamespace(id=name, name=name, sort_order=order, max_stripes=max_stripes)


def _current(rank: Any, stripes: int, belt_days: int, last_days: int) -> Any:
    award = SimpleNamespace(awarded_on=_ago(last_days))
    return SimpleNamespace(rank=rank, stripes=stripes, since=_ago(belt_days), award=award)


def test_months_between() -> None:
    assert months_between(date(2026, 1, 31), date(2026, 2, 28)) == 0
    assert months_between(date(2026, 1, 31), date(2026, 3, 31)) == 2
    assert months_between(date(2025, 12, 14), date(2026, 12, 14)) == 12
    assert months_between(date(2026, 5, 1), date(2026, 4, 1)) == 0


def test_next_step() -> None:
    white, blue, black = _belt("white", 10), _belt("blue", 20), _belt("black", 50, 0)
    ladder = [white, blue, black]
    rules = Rules(Requirement(4, 30), Requirement(12, 100), {"blue": Requirement(24, 0)}, {})

    # A stripe is counted from the last promotion.
    s = next_step(_current(white, 1, 200, 130), ladder, rules, TODAY, {"stripe": 31, "belt": 60})
    assert s is not None and (s.kind, s.rank.name, s.stripes, s.state) == (
        "stripe",
        "white",
        2,
        "ready",
    )
    assert (s.since, s.trainings, s.need) == (_ago(130), 31, Requirement(4, 30))
    s = next_step(_current(white, 1, 200, 130), ladder, rules, TODAY, {"stripe": 25, "belt": 60})
    assert s is not None and s.state == "soon" and s.trainings_share == 83
    s = next_step(_current(white, 1, 200, 20), ladder, rules, TODAY, {"stripe": 31, "belt": 60})
    assert s is not None and s.state == "early" and s.months == 0

    # The belt wins as soon as its own requirements are met, stripes or not.
    s = next_step(_current(white, 1, 400, 130), ladder, rules, TODAY, {"stripe": 31, "belt": 100})
    assert s is not None and (s.kind, s.rank.name, s.stripes, s.state) == (
        "belt",
        "blue",
        0,
        "ready",
    )
    assert s.since == _ago(400)
    # All stripes received: the belt is the only step, ready or not.
    s = next_step(_current(white, 4, 200, 10), ladder, rules, TODAY, {"stripe": 0, "belt": 50})
    assert s is not None and (s.kind, s.state, s.need) == ("belt", "early", Requirement(12, 100))
    # A belt's own rule; zero trainings: not required.
    s = next_step(_current(blue, 4, 800, 10), ladder, rules, TODAY, {"stripe": 0, "belt": 0})
    assert s is not None and (s.need, s.state, s.trainings_share) == (
        Requirement(24, 0),
        "ready",
        100,
    )
    # Nobody counts trainings: the time decides.
    s = next_step(_current(white, 0, 130, 130), ladder, rules, TODAY, None)
    assert s is not None and (s.trainings, s.state) == (None, "ready")
    # Only trainings are required and nobody counts them: not known to be ready.
    by_count = Rules(Requirement(0, 30), Requirement(0, 100), {}, {})
    s = next_step(_current(white, 0, 130, 130), ladder, by_count, TODAY, None)
    assert s is not None and (s.state, s.progress) == ("early", 0.0)
    # The highest belt is not followed, with degrees left or not.
    assert next_step(_current(black, 0, 900, 900), ladder, rules, TODAY, None) is None
    degrees = _belt("black", 50, 6)
    top = [white, blue, degrees]
    assert next_step(_current(degrees, 1, 900, 200), top, rules, TODAY, {"stripe": 99}) is None


# ---- the list ---------------------------------------------------------------------------


def _world(admin: TestClient, coaches: list[str] | None = None) -> dict[str, str]:
    """Rules: stripe 1 month + 2 trainings, belt 12 months + 5 trainings."""
    home = club(admin, "Південь", coaches)
    white, blue = _rank(admin, "bjj", "white"), _rank(admin, "bjj", "blue")
    bjj = _discipline(admin, "bjj_gi")
    w = {
        "club": home,
        "white": white,
        "blue": blue,
        "ready": athlete(admin, "Готовий", home),
        "soon": athlete(admin, "Майже", home),
        "early": athlete(admin, "Новий", home),
        "belt": athlete(admin, "Синій", home),
        "no_belt": athlete(admin, "Безпоясний", home, [bjj]),
        "other": athlete(admin, "Боксер", home, [_discipline(admin, "mma")]),
        "black": athlete(admin, "Чорний", home),
    }
    _award(admin, w["black"], _rank(admin, "bjj", "black"), 1, _ago(900))
    _award(admin, w["ready"], white, 0, _ago(40))
    _award(admin, w["soon"], white, 0, _ago(25))
    _award(admin, w["early"], white, 2, _ago(3))  # on the day of a training
    _award(admin, w["belt"], blue, 0, _ago(400))
    _rules(admin, stripe_months=1, stripe_trainings=2, belt_months=12, belt_trainings=5)
    everyone = {w[k]: "present" for k in ("ready", "soon", "early", "belt")}
    for days in (3, 2):
        _session(admin, home, everyone, day=_ago(days))
    for days in (7, 6, 5):
        _session(admin, home, {w["belt"]: "present", w["ready"]: "absent"}, day=_ago(days))
    return w


def test_list_api_page_and_profile(admin_client: TestClient) -> None:
    w = _world(admin_client)
    rows = _list(admin_client)
    by = {r["athlete_id"]: r for r in rows}
    assert set(by) == {w["ready"], w["soon"], w["early"], w["belt"]}
    # Ready first (by name within the same progress), then "soon", then "early".
    assert [r["athlete_id"] for r in rows] == [w["ready"], w["belt"], w["soon"], w["early"]]
    assert [r["state"] for r in rows] == ["ready", "ready", "soon", "early"]
    ready = by[w["ready"]]
    assert (ready["next_kind"], ready["next_stripes"], ready["next_rank_id"]) == (
        "stripe",
        1,
        w["white"],
    )
    assert (ready["months"], ready["months_needed"]) == (1, 1)
    assert (ready["trainings"], ready["trainings_needed"]) == (2, 2)  # "absent" does not count
    belt = by[w["belt"]]
    assert (belt["next_kind"], belt["next_stripes"], belt["months_needed"]) == ("belt", 0, 12)
    assert (belt["months"], belt["trainings"], belt["trainings_needed"]) == (13, 5, 5)
    assert belt["next_rank"] != belt["rank"] and belt["counted_from"] == _ago(400).isoformat()
    assert by[w["early"]]["next_stripes"] == 3 and by[w["early"]]["months"] == 0
    # The training on the day of the promotion came before it: only the later one counts.
    assert by[w["early"]]["trainings"] == 1
    assert [r["athlete_id"] for r in _list(admin_client, show="soon")] == [w["soon"]]
    other = club(admin_client, "Північ")
    assert _list(admin_client, club=other) == [] and len(_list(admin_client, club=w["club"])) == 4

    page = admin_client.get("/grading")
    assert page.status_code == 200
    html = page.text
    assert html.count("data-grading-state=") == 2 and 'data-grading-state="soon"' not in html
    assert "Готовий" in html and "Синій" in html and "Майже" not in html
    assert "data-grading-no-belt" in html and "Безпоясний" in html and "Боксер" not in html
    html = admin_client.get("/grading", params={"show": "all"}).text
    assert html.count("data-grading-state=") == 4 and 'action="/grading/rules"' in html
    assert "/grading" in nav_hrefs(admin_client)
    # The profile names the next step too.
    assert 'data-next-step="ready"' in admin_client.get(f"/athletes/{w['ready']}").text
    assert 'data-next-step="early"' in admin_client.get(f"/athletes/{w['early']}").text
    assert "data-next-step" not in admin_client.get(f"/athletes/{w['no_belt']}").text
    assert "data-next-step" not in admin_client.get(f"/athletes/{w['black']}").text


def test_rules(admin_client: TestClient, db: Session) -> None:
    w = _world(admin_client)
    rules = admin_client.get("/api/v1/grading/rules").json()
    assert (rules["stripe_months"], rules["stripe_trainings"]) == (1, 2)
    assert (rules["belt_months"], rules["belt_trainings"]) == (12, 5)
    assert all(not b["own"] and (b["months"], b["trainings"]) == (12, 5) for b in rules["belts"])
    assert {"bjj", "bjj_kids"} <= {b["scale"] for b in rules["belts"]}

    # A blue belt of its own: two years. The athlete is no longer due for the belt, so
    # the next step is a stripe again.
    common = {"stripe_months": 1, "stripe_trainings": 2, "belt_months": 12, "belt_trainings": 5}
    rules = _rules(admin_client, **common, belts=[{"rank_id": w["blue"], "months": 24}])
    blue = next(b for b in rules["belts"] if b["rank_id"] == w["blue"])
    assert (blue["own"], blue["months"], blue["trainings"]) == (True, 24, 5)
    row = next(r for r in _list(admin_client) if r["athlete_id"] == w["belt"])
    assert (row["next_kind"], row["next_stripes"], row["state"]) == ("stripe", 1, "ready")
    # The belt is switched off in the reference data: its rule goes with it, and a save
    # clears what was stored.
    blue_rank = db.get(Rank, w["blue"])
    assert blue_rank is not None
    blue_rank.is_active = False
    db.commit()
    rules = admin_client.get("/api/v1/grading/rules").json()
    assert w["blue"] not in {b["rank_id"] for b in rules["belts"]}
    _rules(admin_client, **common)
    blue_rank.is_active = True
    db.commit()
    blue = next(
        b
        for b in admin_client.get("/api/v1/grading/rules").json()["belts"]
        if b["rank_id"] == w["blue"]
    )
    assert (blue["own"], blue["months"]) == (False, 12)
    _rules(admin_client, **common, belts=[{"rank_id": w["blue"], "months": 24}])
    # Left out of the next save: the common rule applies again.
    rules = _rules(admin_client, **common)
    assert not any(b["own"] for b in rules["belts"])
    row = next(r for r in _list(admin_client) if r["athlete_id"] == w["belt"])
    assert row["next_kind"] == "belt"
    # Nothing sent at all: the built-in defaults.
    rules = _rules(admin_client)
    assert (rules["stripe_months"], rules["stripe_trainings"]) == (4, 30)
    assert (rules["belt_months"], rules["belt_trainings"]) == (12, 100)
    assert [r["state"] for r in _list(admin_client)] == ["early"] * 4

    _rules(admin_client, 422, stripe_months=-1)
    _rules(admin_client, 422, belt_trainings=5001)
    _rules(admin_client, 422, belts=[{"rank_id": "nope", "months": 3}])
    sport = _rank(admin_client, "sport", "kms")  # not a belt
    _rules(admin_client, 422, belts=[{"rank_id": sport, "months": 3}])

    # The form on the page.
    form = {
        "stripe_months": "2",
        "stripe_trainings": "0",
        "belt_months": "18",
        "belt_trainings": "",
    }
    form[f"months_{w['white']}"] = "9"
    r = admin_client.post("/grading/rules", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    rules = admin_client.get("/api/v1/grading/rules").json()
    assert (rules["stripe_months"], rules["stripe_trainings"]) == (2, 0)
    assert (rules["belt_months"], rules["belt_trainings"]) == (18, 100)
    white = next(b for b in rules["belts"] if b["rank_id"] == w["white"])
    assert (white["own"], white["months"], white["trainings"]) == (True, 9, 100)
    html = admin_client.get("/grading", params={"show": "all"}).text
    assert f'name="months_{w["white"]}"' in html and 'value="9"' in html
    r = admin_client.post("/grading/rules", data={**form, "stripe_months": "abc"})
    assert r.status_code == 422 and 'value="abc"' in r.text
    assert admin_client.get("/api/v1/grading/rules").json()["stripe_months"] == 2


def test_coach_access_scope_and_trainings(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    w = _world(admin_client, [seed.coach.id])
    far = athlete(admin_client, "Чужий", club(admin_client, "Північ"))
    _award(admin_client, far, w["white"], 0, _ago(40))
    idle = athlete(admin_client, "Прогульник", w["club"])  # long enough, no trainings
    _award(admin_client, idle, w["white"], 0, _ago(40))
    assert set_level(admin_client, seed, "athlete.core", "read") == 204

    # No access to regalia: no page, no API, no menu entry.
    assert coach_client.get("/grading").status_code == 403
    assert coach_client.get("/api/v1/grading").status_code == 403
    assert coach_client.get("/api/v1/grading/rules").status_code == 403
    assert "/grading" not in nav_hrefs(coach_client)

    # Read: own member clubs only, no thresholds form; attendance is hidden from this
    # coach, so trainings are not counted and the time alone decides.
    assert set_level(admin_client, seed, "athlete.regalia", "read") == 204
    rows = _list(coach_client)
    assert far not in {r["athlete_id"] for r in rows} and len(rows) == 5
    assert len(_list(admin_client)) == 6
    assert all(r["trainings"] is None for r in rows)
    # Time alone decides for this coach; the administrator also sees the missed trainings.
    assert {r["athlete_id"]: r["state"] for r in rows}[idle] == "ready"
    assert {r["athlete_id"]: r["state"] for r in _list(admin_client)}[idle] == "early"
    html = coach_client.get("/grading", params={"show": "all"}).text
    assert "/grading" in nav_hrefs(coach_client) and 'action="/grading/rules"' not in html
    assert "Чужий" not in html and "data-grading-rules" in html
    assert coach_client.post("/grading/rules", data={"stripe_months": "9"}).status_code == 403
    assert coach_client.put("/api/v1/grading/rules", json={}).status_code == 403
    assert admin_client.get("/api/v1/grading/rules").json()["stripe_months"] == 1

    # With attendance: the counts are back.
    assert set_level(admin_client, seed, "attendance", "read") == 204
    by = {r["athlete_id"]: r for r in _list(coach_client)}
    assert by[w["ready"]]["trainings"] == 2 and by[w["belt"]]["trainings"] == 5
    assert (by[idle]["trainings"], by[idle]["state"]) == (0, "early")
    # Attendance hidden from the coach in Settings -> Interface: not counted again.
    ui_set(admin_client, "nav:/attendance", False, seed.coach.id)
    assert all(r["trainings"] is None for r in _list(coach_client))
    ui_set(admin_client, "nav:/attendance", None, seed.coach.id)

    # Propose is not enough for the thresholds; write is.
    assert set_level(admin_client, seed, "athlete.regalia", "propose") == 204
    assert coach_client.put("/api/v1/grading/rules", json={}).status_code == 403
    assert set_level(admin_client, seed, "athlete.regalia", "write") == 204
    assert 'action="/grading/rules"' in coach_client.get("/grading").text
    r = coach_client.put("/api/v1/grading/rules", json={"stripe_months": 3})
    assert r.status_code == 200 and r.json()["stripe_months"] == 3

    # The list hidden from the coach: its page and API go, belts on the profile stay.
    ui_set(admin_client, "nav:/grading", False, seed.coach.id)
    assert coach_client.get("/grading").status_code == 404
    assert coach_client.get("/api/v1/grading").status_code == 404
    assert "/grading" not in nav_hrefs(coach_client)
    assert coach_client.get(f"/api/v1/athletes/{w['ready']}/ranks").status_code == 200
    profile = coach_client.get(f"/athletes/{w['ready']}").text
    assert 'id="regalia"' in profile and "data-next-step" not in profile
    ui_set(admin_client, "nav:/grading", None, seed.coach.id)
    assert "data-next-step" in coach_client.get(f"/athletes/{w['ready']}").text

    # Attendance switched off for everybody: the list still works, by time.
    disable_module(admin_client, "attendance")
    rows = _list(admin_client)
    assert len(rows) == 6 and all(r["trainings"] is None for r in rows)
    assert "Тренування не рахуються" in admin_client.get("/grading").text
    # Nobody ready: the page opens on the whole list instead of an empty "ready" tab.
    _rules(admin_client, stripe_months=200, belt_months=200)
    html = admin_client.get("/grading").text
    assert html.count("data-grading-state=") == 6 and 'data-grading-state="ready"' not in html
    assert "data-grading-state=" not in admin_client.get("/grading", params={"show": "ready"}).text


def test_page_marks_met_thresholds_and_empty_actions(admin_client: TestClient) -> None:
    html = admin_client.get("/grading").text
    assert "Ще немає активних спортсменів." in html  # nobody at all: add athletes first
    assert 'href="/athletes/new" data-empty-actions' in html
    w = _world(admin_client)
    html = admin_client.get("/grading").text
    # A met threshold is said in words and a check, not only by the green bar (A18).
    assert "data-met" in html and "виконано" in html
    # On a phone one line under the name stands for the hidden columns.
    assert "data-grading-phone>Біл" in html and "1/1 міс. · 2/2 трен." in html
    html = admin_client.get("/grading", params={"club": club(admin_client, "Північ")}).text
    assert 'href="/grading?show=all" data-empty-actions' in html and "Скинути фільтри" in html
    _rules(admin_client)  # the built-in defaults: nobody is ready
    html = admin_client.get("/grading", params={"show": "ready", "club": w["club"]}).text
    assert f'href="/grading?show=all&amp;club={w["club"]}" data-empty-actions' in html
    assert "Показати всіх (4)" in html
    r = admin_client.post("/grading/rules", data={"stripe_months": "abc"})
    assert r.status_code == 422 and 'id="g-error"' in r.text
    # The field itself says what is wrong, and points to it.
    assert 'aria-invalid="true" aria-describedby="g-stripe_months-error g-error"' in r.text
    assert r.text.count("data-field-error") == 1
