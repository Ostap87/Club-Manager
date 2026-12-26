"""Membership module: plans, memberships, payments/debt, status boundaries, coach scope,
propose/approve, report columns and filters, the daily expiry check, module toggle."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.events.bus import bus
from app.core.models import AuditLog
from app.modules.membership.domain import Status, period_end, status_of
from app.modules.membership.events import MembershipExpiring, PaymentRecorded
from app.modules.membership.jobs import daily_check
from tests.api.conftest_b import athlete, club, disable_module, nav_hrefs, set_level
from tests.conftest import Seed, club_day

TODAY = club_day()


def _plan(client: TestClient, name: str = "Місячний", price: str = "1200", months: int = 1) -> str:
    r = client.post(
        "/api/v1/membership/plans",
        json={"name": name, "price": price, "duration_months": months},
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _membership(client: TestClient, athlete_id: str, plan: str, **extra: Any) -> dict[str, Any]:
    r = client.post("/api/v1/membership", json={"athlete_id": athlete_id, "plan_id": plan, **extra})
    assert r.status_code == 201, r.text
    return dict(r.json())


@pytest.mark.parametrize(
    ("end", "frozen", "expected"),
    [
        (TODAY - timedelta(days=1), False, Status.EXPIRED),
        (TODAY, False, Status.EXPIRING),
        (TODAY + timedelta(days=7), False, Status.EXPIRING),
        (TODAY + timedelta(days=8), False, Status.ACTIVE),
        (TODAY + timedelta(days=30), True, Status.FROZEN),
        (TODAY - timedelta(days=30), True, Status.EXPIRED),  # a freeze does not hide the end
    ],
)
def test_status_boundaries(end: date, frozen: bool, expected: Status) -> None:
    assert status_of(end, frozen, TODAY) == expected


def test_period_end_handles_month_lengths() -> None:
    assert period_end(date(2026, 1, 31), 1) == date(2026, 2, 27)
    assert period_end(date(2026, 1, 1), 1) == date(2026, 1, 31)
    assert period_end(date(2026, 1, 15), 3) == date(2026, 4, 14)


def test_plans_admin_only(admin_client: TestClient, coach_client: TestClient, seed: Seed) -> None:
    plan = _plan(admin_client)
    set_level(admin_client, seed, "membership", "write")
    assert [p["id"] for p in coach_client.get("/api/v1/membership/plans").json()] == [plan]
    r = coach_client.post(
        "/api/v1/membership/plans", json={"name": "X", "price": "1", "duration_months": 1}
    )
    assert r.status_code == 403
    assert coach_client.get("/admin/membership-plans").status_code == 403
    assert admin_client.get("/admin/membership-plans").status_code == 200
    r = admin_client.post("/api/v1/membership/plans", json={"name": "Без строку", "price": "5"})
    assert r.status_code == 422


def test_membership_payments_and_debt(admin_client: TestClient, db: Session) -> None:
    paid_events: list[PaymentRecorded] = []
    bus.subscribe(PaymentRecorded, paid_events.append)
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Платник", home)
    plan = _plan(admin_client, price="1200")
    m = _membership(admin_client, a1, plan, start_date=TODAY.isoformat())
    assert m["end_date"] == period_end(TODAY, 1).isoformat()
    assert m["price"] == "1200.00"
    assert m["debt"] == "1200.00"

    r = admin_client.post(
        f"/api/v1/membership/{m['id']}/payments", json={"amount": "500", "method": "card"}
    )
    assert r.status_code == 201, r.text
    got = admin_client.get(f"/api/v1/membership/{m['id']}").json()
    assert (got["paid"], got["debt"]) == ("500.00", "700.00")
    debtors = admin_client.get("/api/v1/membership", params={"tab": "debtors"}).json()
    assert [x["id"] for x in debtors] == [m["id"]]

    admin_client.post(f"/api/v1/membership/{m['id']}/payments", json={"amount": "700"})
    assert admin_client.get(f"/api/v1/membership/{m['id']}").json()["debt"] == "0.00"
    assert admin_client.get("/api/v1/membership", params={"tab": "debtors"}).json() == []
    assert paid_events and paid_events[-1].amount == "700.00"

    r = admin_client.post(f"/api/v1/membership/{m['id']}/payments", json={"amount": "0"})
    assert r.status_code == 422
    future = (TODAY + timedelta(days=1)).isoformat()
    r = admin_client.post(
        f"/api/v1/membership/{m['id']}/payments", json={"amount": "1", "paid_on": future}
    )
    assert r.status_code == 422

    audited = db.scalars(select(AuditLog.entity_type).where(AuditLog.action == "create")).all()
    assert {"membership", "membership_payment", "membership_plan"} <= set(audited)


def test_tabs_by_status(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    cases = {
        "Активний": TODAY + timedelta(days=20),
        "Закінчується": TODAY + timedelta(days=3),
        "Прострочений": TODAY - timedelta(days=1),
    }
    for last, end in cases.items():
        a = athlete(admin_client, last, home)
        _membership(
            admin_client,
            a,
            plan,
            start_date=(end - timedelta(days=29)).isoformat(),
            end_date=end.isoformat(),
        )

    def names(tab: str) -> set[str]:
        rows = admin_client.get("/api/v1/membership", params={"tab": tab}).json()
        return {r["athlete_name"].split()[0] for r in rows}

    assert names("expired") == {"Прострочений"}
    assert names("expiring") == {"Закінчується"}
    assert names("active") == {"Активний", "Закінчується"}
    assert admin_client.get("/membership", params={"tab": "expired"}).status_code == 200


def test_coach_scope_and_rights(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    plan = _plan(admin_client)
    mine = _membership(admin_client, athlete(admin_client, "Свій", north), plan)
    other = _membership(admin_client, athlete(admin_client, "Чужий", south), plan)

    assert coach_client.get("/api/v1/membership").status_code == 403
    set_level(admin_client, seed, "membership", "read")
    assert [x["id"] for x in coach_client.get("/api/v1/membership").json()] == [mine["id"]]
    assert coach_client.get(f"/api/v1/membership/{other['id']}").status_code == 404
    # Money is hidden without the payment permission.
    assert coach_client.get(f"/api/v1/membership/{mine['id']}").json()["debt"] is None
    r = coach_client.post(f"/api/v1/membership/{mine['id']}/payments", json={"amount": "100"})
    assert r.status_code == 403
    set_level(admin_client, seed, "membership.payment", "write")
    r = coach_client.post(f"/api/v1/membership/{mine['id']}/payments", json={"amount": "100"})
    assert r.status_code == 201, r.text
    paid = r.json()["id"]

    set_level(admin_client, seed, "membership", "write")
    assert coach_client.delete(f"/api/v1/membership/{mine['id']}").status_code == 403
    assert coach_client.delete(f"/api/v1/membership/payments/{paid}").status_code == 403
    r = coach_client.post(
        "/api/v1/membership",
        json={"athlete_id": athlete(admin_client, "Ще чужий", south), "plan_id": plan},
    )
    assert r.status_code == 422
    assert r.json()["errors"]["athlete_id"] == "membership.error.athlete"

    # A membership somebody paid for stays until the payment is deleted on purpose.
    refused = admin_client.delete(f"/api/v1/membership/{mine['id']}")
    assert refused.status_code == 422
    assert refused.json()["errors"] == {"_": "membership.error.has_payments"}
    assert admin_client.delete(f"/api/v1/membership/payments/{paid}").status_code == 204
    assert admin_client.delete(f"/api/v1/membership/{mine['id']}").status_code == 204
    assert admin_client.post(f"/api/v1/membership/{mine['id']}/restore").json()["deleted"] is False


def test_coach_without_club_sees_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    _membership(admin_client, athlete(admin_client, "Пн", home), _plan(admin_client))
    set_level(admin_client, seed, "membership", "write")
    assert coach_client.get("/api/v1/membership").json() == []


def test_propose_then_approve(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a1 = athlete(admin_client, "Пн", home)
    plan = _plan(admin_client)
    set_level(admin_client, seed, "membership", "propose")
    r = coach_client.post("/api/v1/membership", json={"athlete_id": a1, "plan_id": plan})
    assert r.status_code == 202, r.text
    assert admin_client.get(f"/api/v1/membership/athletes/{a1}").json() == []
    r = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    created = admin_client.get(f"/api/v1/membership/athletes/{a1}").json()
    assert len(created) == 1

    r = coach_client.patch(f"/api/v1/membership/{created[0]['id']}", json={"note": "Через касу"})
    assert r.status_code == 202
    change = admin_client.get(f"/api/v1/changes/{r.json()['change_id']}").json()
    assert change["entity_type"] == "membership"
    admin_client.post(f"/api/v1/changes/{change['id']}/approve", json={"note": ""})
    assert admin_client.get(f"/api/v1/membership/{created[0]['id']}").json()["note"] == "Через касу"
    # There is no "frozen" flag to set any more: a freeze is a period with dates
    # (tests/api/test_membership_freeze.py).
    r = coach_client.patch(f"/api/v1/membership/{created[0]['id']}", json={"frozen": True})
    assert r.status_code == 422


def test_renew_prefills_next_period(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, months=3, price="3300")
    m = _membership(admin_client, athlete(admin_client, "Пн", home), plan, start_date="2026-01-01")
    page = admin_client.get("/membership/new", params={"renew": m["id"]})
    assert page.status_code == 200
    assert 'value="2026-04-01"' in page.text  # start = previous end + 1 day
    assert 'value="2026-06-30"' in page.text  # end = start + 3 months - 1 day
    assert admin_client.get(f"/membership/{m['id']}").status_code == 200


def test_report_columns_filters_and_csv(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, price="1000")
    debtor = athlete(admin_client, "Боржник", home)
    athlete(admin_client, "Безабонементний", home)
    late = athlete(admin_client, "Простроч", home)
    _membership(admin_client, debtor, plan, start_date=TODAY.isoformat())
    m = _membership(admin_client, late, plan, start_date=(TODAY - timedelta(days=40)).isoformat())
    admin_client.post(f"/api/v1/membership/{m['id']}/payments", json={"amount": "1000"})

    body: dict[str, Any] = {
        "dataset": "athletes",
        "filters": {},
        "columns": ["last_name", "membership_status", "membership_until", "membership_debt"],
    }
    rows = {
        r["cells"][0]: r["cells"][1:]
        for r in admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    }
    assert rows["Боржник"][0] == "Активний"
    assert rows["Боржник"][2] == "1000"
    assert rows["Простроч"][0] == "Прострочений"
    assert rows["Безабонементний"] == ["", "", ""]

    for state, expected in (
        ("debtors", ["Боржник"]),
        ("expired", ["Простроч"]),
        ("none", ["Безабонементний"]),
    ):
        body["filters"] = {"membership_state": state}
        got = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
        assert [r["cells"][0] for r in got] == expected, state

    r = admin_client.get(
        "/reports/export.csv",
        params=[("ds", "athletes"), ("c", "last_name"), ("c", "membership_debt")],
    )
    assert "Борг за абонемент" in r.content.decode("utf-8-sig")


def test_daily_check_publishes_expiring(admin_client: TestClient, db: Session) -> None:
    events: list[MembershipExpiring] = []
    bus.subscribe(MembershipExpiring, events.append)
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    soon = TODAY + timedelta(days=7)
    target = athlete(admin_client, "Сім днів", home)
    _membership(
        admin_client,
        target,
        plan,
        start_date=(soon - timedelta(days=29)).isoformat(),
        end_date=soon.isoformat(),
    )
    _membership(
        admin_client,
        athlete(admin_client, "Пізніше", home),
        plan,
        start_date=TODAY.isoformat(),
        end_date=(soon + timedelta(days=1)).isoformat(),
    )
    assert daily_check(db, TODAY) == 1
    assert [e.athlete_id for e in events] == [target]


def test_profile_widget_and_module_toggle(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Пн", home)
    _membership(admin_client, a1, _plan(admin_client), start_date=TODAY.isoformat())
    assert "sec-membership" in admin_client.get(f"/athletes/{a1}").text
    html = nav_hrefs(admin_client)
    assert 'href="/membership"' in html
    assert "w-membership_overview" in html
    assert admin_client.get("/membership").status_code == 200

    disable_module(admin_client, "membership")
    assert admin_client.get("/api/v1/membership").status_code == 404
    assert admin_client.get("/admin/membership-plans").status_code == 404
    html = nav_hrefs(admin_client)
    assert 'href="/membership"' not in html
    assert "w-membership_overview" not in html
    assert "sec-membership" not in admin_client.get(f"/athletes/{a1}").text
    cols = {
        c["key"]
        for ds in admin_client.get("/api/v1/reports/datasets").json()
        for c in ds["columns"]
    }
    assert "membership_debt" not in cols


@pytest.mark.parametrize("bad", ["//evil.example", "/\\evil.example", "https://evil.example", ""])
def test_payment_form_next_stays_on_site(admin_client: TestClient, bad: str) -> None:
    a = athlete(admin_client, "??????????", club(admin_client, "???"))
    m = _membership(admin_client, a, _plan(admin_client))
    r = admin_client.post(
        f"/membership/{m['id']}/payments",
        data={"amount": "100", "next": bad},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == f"/membership/{m['id']}"


def test_payment_form_next_keeps_local_path(admin_client: TestClient) -> None:
    a = athlete(admin_client, "??????????", club(admin_client, "???"))
    m = _membership(admin_client, a, _plan(admin_client))
    r = admin_client.post(
        f"/membership/{m['id']}/payments",
        data={"amount": "100", "next": f"/athletes/{a}"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == f"/athletes/{a}"


@pytest.mark.parametrize("back", ["detail", "list"])
def test_a_refused_payment_opens_the_dialog_again_with_the_values(
    admin_client: TestClient, back: str
) -> None:
    a = athlete(admin_client, "Payer", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    other = _membership(
        admin_client,
        athlete(admin_client, "Other", club(admin_client, "C2")),
        _plan(admin_client, "P2"),
    )
    nxt = f"/membership/{m['id']}" if back == "detail" else "/membership?tab=debtors"
    r = admin_client.post(
        f"/membership/{m['id']}/payments",
        data={"amount": "12abc", "method": "card", "note": "<b>cash</b> note", "next": nxt},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == nxt
    assert "scm_flash=" not in r.headers["set-cookie"]
    html = admin_client.get(nxt).text
    assert 'data-level="error"' not in html  # the dialog says it: no second message
    dialog = html.split(f'aria-labelledby="pay-h-{m["id"]}"', 1)[1].split("</dialog>", 1)[0]
    assert "data-pay-refused" in dialog and " open " in dialog
    assert "data-error-summary" in dialog and f'href="#pay-amount-{m["id"]}"' in dialog
    assert 'value="12abc"' in dialog and 'aria-invalid="true"' in dialog
    assert f'id="pay-{m["id"]}-amount-error"' in dialog
    assert 'value="&lt;b&gt;cash&lt;/b&gt; note"' in dialog
    assert '<option value="card" selected>' in dialog
    # Only that membership's dialog; and the state is used once.
    if other["id"] in html:
        rest = html.split(f'aria-labelledby="pay-h-{other["id"]}"', 1)[1].split("</dialog>", 1)[0]
        assert "data-pay-refused" not in rest
    assert "data-pay-refused" not in admin_client.get(nxt).text


def _refuse(client: TestClient, m: dict[str, Any], nxt: str, note: str = "") -> Any:
    return client.post(
        f"/membership/{m['id']}/payments",
        data={"amount": "abc", "note": note, "next": nxt},
        follow_redirects=False,
    )


def test_a_refused_payment_the_page_cannot_show_comes_as_the_flash(
    admin_client: TestClient,
) -> None:
    a = athlete(admin_client, "Payer", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    # The row is not on that tab of the list.
    _refuse(admin_client, m, "/membership?tab=expired")
    html = admin_client.get("/membership?tab=expired").text
    assert 'data-level="error"' in html and "data-pay-refused" not in html
    # The membership was deleted before the page came back.
    _refuse(admin_client, m, f"/membership/{m['id']}")
    assert admin_client.delete(f"/api/v1/membership/{m['id']}").status_code == 204
    html = admin_client.get(f"/membership/{m['id']}").text
    assert 'data-level="error"' in html and "data-pay-refused" not in html


@pytest.mark.parametrize("where", ["athlete", "plans", "summary", "other"])
def test_a_refused_payment_outside_the_membership_pages_keeps_the_flash(
    admin_client: TestClient, where: str
) -> None:
    a = athlete(admin_client, "Payer", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    nxt = {
        "athlete": f"/athletes/{a}",
        "plans": "/membership/plans",
        "summary": "/membership/summary?x=1",
        "other": "/membership/someone-else",
    }[where]
    r = _refuse(admin_client, m, nxt)
    assert r.headers["location"] == nxt
    cookies = r.headers["set-cookie"]
    assert "scm_pay=" not in cookies and "scm_flash=" in cookies
    assert "scm_pay=" not in cookies and "scm_flash=" in cookies


def test_a_long_note_in_emoji_goes_along(
    admin_client: TestClient, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = athlete(admin_client, "Payer", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    note = "\U0001f4b8" * 300
    monkeypatch.setattr(settings, "cookie_secure", True)
    r = _refuse(admin_client, m, f"/membership/{m['id']}", note)
    cookie = r.headers["set-cookie"]
    assert "scm_pay=" in cookie and "secure" in cookie.lower() and "scm_flash=" not in cookie
    # The test client is plain http and keeps no Secure cookie: hand it over.
    raw = cookie.split("scm_pay=", 1)[1].split(";", 1)[0].strip('"')
    admin_client.cookies.set("scm_pay", raw, path="/membership")
    html = admin_client.get(f"/membership/{m['id']}").text
    assert f'value="{note}"' in html


def test_a_state_too_big_for_a_cookie_falls_back_to_the_flash(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.membership import router

    monkeypatch.setattr(router, "PAY_COOKIE_MAX", 100)
    a = athlete(admin_client, "Payer", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    r = _refuse(admin_client, m, f"/membership/{m['id']}", "x" * 300)
    cookies = r.headers["set-cookie"]
    assert "scm_pay=" not in cookies and "scm_flash=" in cookies


def test_a_forged_payment_state_is_read_as_data(admin_client: TestClient) -> None:
    import base64
    import json

    a = athlete(admin_client, "Payer", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    state = {
        "id": m["id"],
        "v": {"amount": "<script>x</script>"},
        "e": {"amount": "auth.x", "evil": "membership.error.amount"},
    }
    raw = base64.urlsafe_b64encode(json.dumps(state).encode()).decode()
    admin_client.cookies.set("scm_pay", raw, path="/membership")
    html = admin_client.get(f"/membership/{m['id']}").text
    assert "<script>x</script>" not in html and "&lt;script&gt;x&lt;/script&gt;" in html
    assert 'role="alert"' not in html.split(f"pay-h-{m['id']}", 1)[1].split("</dialog>", 1)[0]
    admin_client.cookies.set("scm_pay", "not base64 !", path="/membership")
    assert admin_client.get(f"/membership/{m['id']}").status_code == 200


def test_the_edit_form_on_the_detail_page_has_an_error_summary(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Detail", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    r = admin_client.post(
        f"/membership/{m['id']}",
        data={"plan_id": m["plan_id"], "start_date": "", "price": "-5", "was": m["seen"]},
    )
    assert r.status_code == 422
    assert "data-error-summary" in r.text
    assert 'href="#ms-price"' in r.text and 'id="price-error"' in r.text


def test_a_refused_payment_without_the_payments_in_view_comes_as_the_flash(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.rbac.service import PermissionService
    from app.modules.membership.service import PAYMENT

    a = athlete(admin_client, "Payer", club(admin_client, "Club"))
    m = _membership(admin_client, a, _plan(admin_client))
    real = PermissionService.can_read
    # payment.create without payment.read: the page has no payment dialog to reopen.
    monkeypatch.setattr(
        PermissionService, "can_read", lambda self, res: res != PAYMENT and real(self, res)
    )
    _refuse(admin_client, m, f"/membership/{m['id']}")
    html = admin_client.get(f"/membership/{m['id']}").text
    assert 'data-level="error"' in html and "data-pay-refused" not in html


@pytest.mark.parametrize(("currency", "sign"), [("UAH", "₴"), ("EUR", "€")])
def test_the_sum_of_a_payment_names_its_currency(
    admin_client: TestClient, currency: str, sign: str
) -> None:
    body = {"name": "Тариф", "price": "50", "duration_months": 1, "currency": currency}
    plan = admin_client.post("/api/v1/membership/plans", json=body).json()["id"]
    m = _membership(admin_client, athlete(admin_client, "Валютний", None), plan)
    page = admin_client.get(f"/membership/{m['id']}").text
    assert f"Сума, {sign}" in page
    # The blocks of the page lead to the chapters about them.
    assert 'href="/help/membership-freeze"' in page
