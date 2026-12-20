"""«Функції програми» and «Що бачать тренери» (settings specification 4.2, 4.3): switches
by audience, base functions, needs between functions, refusals, confirmations, the
switch markup, the job guards and the interface page of a function that is off."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, ModuleSetting
from app.core.ui import element_module
from tests.api.conftest_b import disable_module
from tests.conftest import Seed, club_day

URL = "/api/v1/admin/modules"


def _put(client: TestClient, module: str, role: str, enabled: bool) -> Any:
    return client.put(URL, json={"module": module, "role": role, "enabled": enabled})


def _state(client: TestClient) -> dict[str, dict[str, Any]]:
    return {f["name"]: f for f in client.get(URL).json()}


def _row(html: str, module: str) -> str:
    return html.split(f'id="fn-{module}"', 1)[1].split("</tr>", 1)[0]


def _rows(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(ModuleSetting)) or 0


def test_only_admins_reach_the_page(coach_client: TestClient) -> None:
    assert coach_client.get("/admin/modules").status_code == 403
    assert coach_client.get(URL).status_code == 403
    assert _put(coach_client, "medical", "*", False).status_code == 403


def test_base_functions_have_no_switch(admin_client: TestClient, db: Session) -> None:
    before = _rows(db)
    for name in ("athletes", "dashboard"):
        r = _put(admin_client, name, "*", False)
        assert r.status_code == 422 and r.json()["detail"]["errors"]["module"]
    assert _rows(db) == before
    state = _state(admin_client)
    assert state["athletes"]["base"] and set(state["athletes"]["roles"].values()) == {None}
    row = _row(admin_client.get("/admin/modules").text, "athletes")
    assert "data-function-switch" not in row and row.count("data-function-always") == 2


def test_a_stored_off_row_of_a_base_function_is_ignored(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    db.add(ModuleSetting(club_id=seed.club.id, module="athletes", role="*", enabled=False))
    db.commit()
    assert admin_client.get("/athletes").status_code == 200
    assert _state(admin_client)["athletes"]["works"]


def test_a_switch_for_an_audience_the_function_has_not_is_refused(
    admin_client: TestClient, db: Session
) -> None:
    before = _rows(db)
    r = _put(admin_client, "telegram_hub", "athlete", False)
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"module": "admin.modules.error.na"}
    assert _rows(db) == before
    assert _state(admin_client)["telegram_hub"]["roles"]["athlete"] is None
    row = _row(admin_client.get("/admin/modules").text, "telegram_hub")
    assert 'data-function-switch="telegram_hub:athlete"' not in row
    assert "data-function-na" in row


def test_an_audience_switch_of_a_function_off_for_the_club_is_refused(
    admin_client: TestClient,
) -> None:
    disable_module(admin_client, "medical")
    r = _put(admin_client, "medical", "coach", False)
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"module": "admin.modules.error.club_off"}
    row = _row(admin_client.get("/admin/modules").text, "medical")
    switch = row.split('data-function-switch="medical:coach"', 1)[1].split(">", 1)[0]
    assert " disabled" in switch and 'data-function-state="club_off"' in row


def test_a_function_whose_need_is_off_stops_and_comes_back(
    admin_client: TestClient, db: Session
) -> None:
    assert admin_client.get("/teams").status_code == 200
    page = admin_client.get("/admin/modules").text
    confirm = _row(page, "competitions").split('data-function-switch="competitions:*"')[0]
    assert "Команди на змагання" in confirm.rsplit("<form", 1)[1]

    disable_module(admin_client, "competitions")
    teams = _state(admin_client)["teams"]
    assert teams["missing"] == ["competitions"] and not teams["works"]
    assert admin_client.get("/teams").status_code == 404
    row = _row(admin_client.get("/admin/modules").text, "teams")
    assert 'data-function-note="needs"' in row and "Змагання та результати" in row
    switches = re.findall(r'data-function-switch="teams:[^"]+"[^>]*>', row)
    # A switch that is on can still be turned off; one that is off cannot be turned on.
    assert switches and all(" disabled" not in s for s in switches)
    assert _put(admin_client, "teams", "coach", False).status_code == 204
    row = _row(admin_client.get("/admin/modules").text, "teams")
    coach = row.split('data-function-switch="teams:coach"', 1)[1].split(">", 1)[0]
    assert " disabled" in coach
    before = db.scalars(select(ModuleSetting).where(ModuleSetting.module == "teams")).all()
    before_rows = [(s.role, s.enabled) for s in before]

    r = _put(admin_client, "teams", "coach", True)
    assert r.status_code == 422
    assert r.json()["detail"] == {
        "errors": {"module": "admin.modules.error.needs"},
        "message": "Спершу ввімкніть розділ «Змагання та результати».",
        "params": {"name": "Змагання та результати"},
    }
    db.expire_all()
    after = db.scalars(select(ModuleSetting).where(ModuleSetting.module == "teams")).all()
    assert [(s.role, s.enabled) for s in after] == before_rows

    assert _put(admin_client, "competitions", "*", True).status_code == 204
    assert _put(admin_client, "teams", "coach", True).status_code == 204
    assert _state(admin_client)["teams"]["works"]
    assert admin_client.get("/teams").status_code == 200


def test_the_other_needs_are_enforced(admin_client: TestClient) -> None:
    for need, function in (("sport", "regalia"), ("notifications", "telegram_hub")):
        assert function in _state(admin_client)[need]["dependents"]
        disable_module(admin_client, need)
        state = _state(admin_client)[function]
        assert state["missing"] == [need] and not state["works"]
        assert _put(admin_client, function, "*", True).status_code == 422
        assert _put(admin_client, need, "*", True).status_code == 204
        assert _state(admin_client)[function]["works"]


def test_cabinet_off_blocks_the_athlete_switches(admin_client: TestClient) -> None:
    disable_module(admin_client, "portal", "athlete")
    assert _state(admin_client)["regalia"]["cabinet_off"]
    r = _put(admin_client, "regalia", "athlete", False)
    assert r.json()["detail"]["errors"] == {"module": "admin.modules.error.cabinet_off"}
    row = _row(admin_client.get("/admin/modules").text, "regalia")
    assert 'data-function-state="cabinet_off"' in row


def test_the_switches_are_buttons_and_only_switching_off_asks(admin_client: TestClient) -> None:
    disable_module(admin_client, "medical", "coach")
    html = admin_client.get("/admin/modules").text
    assert 'href="/account/settings" class="text-accent-700' in html and "data-confirm" in html
    row = _row(html, "medical")
    forms = re.findall(r"<form[^>]*>.*?</form>", row, re.S)
    by_role = {re.search(r'name="role" value="([^"]+)"', f).group(1): f for f in forms}  # type: ignore[union-attr]
    assert 'role="switch"' in by_role["*"] and 'aria-checked="true"' in by_role["*"]
    assert "data-confirm=" in by_role["*"] and "data-confirm-title=" in by_role["*"]
    assert 'aria-checked="false"' in by_role["coach"] and "data-confirm" not in by_role["coach"]


def test_a_switch_is_audited_and_returns_to_its_row(admin_client: TestClient, db: Session) -> None:
    before = db.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.entity_type == "module_setting")
    )
    token = admin_client.headers["X-CSRF-Token"]
    r = admin_client.post(
        "/admin/modules",
        data={"module": "medical", "role": "coach", "enabled": "false", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/admin/modules?focus=medical%3Acoach"
    page = admin_client.get(r.headers["location"]).text
    switch = page.split('data-function-switch="medical:coach"', 1)[1].split(">", 1)[0]
    assert "autofocus" in switch
    assert "Розділ «Медичні довідки» вимкнено для тренерів." in page
    after = db.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.entity_type == "module_setting")
    )
    assert after == (before or 0) + 1


def test_a_refused_web_switch_comes_back_with_the_reason(
    admin_client: TestClient, db: Session
) -> None:
    disable_module(admin_client, "competitions")
    before = _rows(db)
    token = admin_client.headers["X-CSRF-Token"]
    r = admin_client.post(
        "/admin/modules",
        data={"module": "teams", "role": "*", "enabled": "true", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/admin/modules?focus=teams%3A%2A&refused=competitions"
    assert _rows(db) == before
    page = admin_client.get(r.headers["location"]).text
    assert "Спершу ввімкніть розділ «Змагання та результати»." in page
    assert "Сталася помилка." not in page


def test_the_daily_jobs_skip_a_club_with_the_function_off(
    admin_client: TestClient, db: Session
) -> None:
    from app.modules.medical.jobs import daily_check as medical_check
    from app.modules.membership.jobs import daily_check as membership_check
    from tests.api.conftest_b import athlete, club
    from tests.api.test_medical import _cert
    from tests.api.test_membership import _membership, _plan

    today = club_day()
    home = club(admin_client, "Дім")
    _cert(admin_client, athlete(admin_client, "Довідка", home), today + timedelta(days=30))
    soon = today + timedelta(days=7)
    _membership(
        admin_client,
        athlete(admin_client, "Абонемент", home),
        _plan(admin_client),
        start_date=(soon - timedelta(days=29)).isoformat(),
        end_date=soon.isoformat(),
    )
    disable_module(admin_client, "medical")
    disable_module(admin_client, "membership")
    assert medical_check(db, today) == 0 and membership_check(db, today) == 0
    assert _put(admin_client, "medical", "*", True).status_code == 204
    assert _put(admin_client, "membership", "*", True).status_code == 204
    db.expire_all()
    assert medical_check(db, today) == 1 and membership_check(db, today) == 1


def test_the_medical_check_still_runs_for_the_other_clubs(
    admin_client: TestClient, seed: Seed, db: Session, monkeypatch: Any
) -> None:
    from datetime import date

    from app.core.models import Club
    from app.modules.athletes.models import Athlete
    from app.modules.medical import jobs
    from app.modules.medical.domain import EXPIRING_DAYS
    from app.modules.medical.models import MedicalCertificate
    from tests.api.conftest_b import athlete, club
    from tests.api.test_medical import _cert

    today = club_day()
    due = today + timedelta(days=EXPIRING_DAYS)
    _cert(admin_client, athlete(admin_client, "Мій", club(admin_client, "Дім")), due)
    other = Club(name="Інший клуб", slug="other")
    db.add(other)
    db.flush()
    theirs = Athlete(
        club_id=other.id, first_name="Їхній", last_name="Спортсмен", birth_date=date(2010, 1, 1)
    )
    db.add(theirs)
    db.flush()
    db.add(
        MedicalCertificate(club_id=other.id, athlete_id=theirs.id, issued_on=today, valid_until=due)
    )
    db.commit()
    published: list[Any] = []
    monkeypatch.setattr(jobs.bus, "publish", lambda _s, e: published.append(e))

    disable_module(admin_client, "medical")
    db.expire_all()
    assert jobs.daily_check(db, today) == 1
    assert [e.club_id for e in published] == [other.id]


def test_notifications_dispatch_skips_only_the_club_with_it_off(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    from datetime import date

    from app.core.models import Club
    from app.modules.notifications import delivery
    from app.modules.notifications.models import Delivery
    from app.modules.notifications.settings import NotifySettings

    other = Club(name="Інший клуб", slug="other")
    db.add(other)
    db.commit()

    def queue(club_id: str) -> str:
        d = delivery.queue(
            db,
            club_id=club_id,
            kind="custom",
            recipient=delivery.Recipient("telegram", "-100777", broadcast=True),
            rendered=delivery.render("custom", text="x", on=date(2027, 1, 1), days=0),
            key=f"k-{club_id}",
        )
        db.commit()
        assert d is not None
        return d.id

    mine, theirs = queue(seed.club.id), queue(other.id)
    disable_module(admin_client, "notifications")
    assert delivery.dispatch(db, NotifySettings(_env_file=None), "dev")["sent"] == 1
    db.expire_all()
    assert db.get(Delivery, mine).status == "queued"  # type: ignore[union-attr]
    assert db.get(Delivery, theirs).status == "sent"  # type: ignore[union-attr]


def test_switching_off_and_on_keeps_the_data(admin_client: TestClient, db: Session) -> None:
    from app.modules.medical.models import MedicalCertificate
    from tests.api.conftest_b import athlete, club
    from tests.api.test_medical import _cert

    home = club(admin_client, "Дім")
    for last in ("Перший", "Другий"):
        _cert(admin_client, athlete(admin_client, last, home), club_day() + timedelta(days=90))

    def count() -> int:
        db.expire_all()
        return db.scalar(select(func.count()).select_from(MedicalCertificate)) or 0

    assert count() == 2
    disable_module(admin_client, "medical")
    assert admin_client.get("/medical").status_code == 404
    assert count() == 2
    assert _put(admin_client, "medical", "*", True).status_code == 204
    assert count() == 2
    assert admin_client.get("/medical").status_code == 200


def test_every_menu_entry_hidden_warns_on_both_pages(admin_client: TestClient) -> None:
    from app.core.modules.registry import registry

    spec = registry.get("medical")
    assert spec is not None and spec.section_keys()
    assert not _state(admin_client)["medical"]["all_hidden"]
    for key in spec.section_keys():
        r = admin_client.put("/api/v1/admin/interface", json={"element": key, "visible": False})
        assert r.status_code == 204
    assert _state(admin_client)["medical"]["all_hidden"]
    assert not _state(admin_client)["membership"]["all_hidden"]
    assert "data-function-all-hidden" in _row(admin_client.get("/admin/modules").text, "medical")
    assert "data-function-all-hidden" not in _row(
        admin_client.get("/admin/modules").text, "membership"
    )
    html = admin_client.get("/admin/interface").text
    card = html.split('id="ui-medical"', 1)[1].split("</section>", 1)[0]
    assert "data-ui-all-hidden" in card
    other = html.split('id="ui-membership"', 1)[1].split("</section>", 1)[0]
    assert "data-ui-all-hidden" not in other


# ---- «Що бачать тренери» -----------------------------------------------------------------


def _element(client: TestClient, module: str) -> str:
    sections = client.get("/api/v1/admin/interface").json()["sections"]
    section = next(s for s in sections if s["module"] == module)
    return str(section["elements"][0]["key"])


def test_the_interface_of_a_function_off_for_coaches(admin_client: TestClient) -> None:
    key = _element(admin_client, "medical")
    assert element_module(key) == "medical"
    disable_module(admin_client, "medical", "coach")
    section = next(
        s
        for s in admin_client.get("/api/v1/admin/interface").json()["sections"]
        if s["module"] == "medical"
    )
    assert section["off"]
    html = admin_client.get("/admin/interface").text
    card = html.split('id="ui-medical"', 1)[1].split("</section>", 1)[0]
    assert "data-ui-off-note" in card and "<form" not in card
    assert 'href="/admin/modules#fn-medical"' in card
    r = admin_client.put("/api/v1/admin/interface", json={"element": key, "visible": False})
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"element": "admin.interface.error.off"}


def test_the_reset_asks_first(admin_client: TestClient, seed: Seed) -> None:
    html = admin_client.get("/admin/interface", params={"user": seed.coach.id}).text
    reset = html.split('action="/admin/interface/reset"', 1)[1].split(">", 1)[0]
    assert "data-confirm=" in reset and "data-confirm-label=" in reset
