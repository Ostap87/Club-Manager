"""Monthly payments summary: totals, breakdowns, debtors, CSV, permissions and scope."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.modules.membership import domain
from app.modules.membership.summary import month_key, parse_month
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_membership import _membership, _plan
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day

TODAY = club_day()
THIS = TODAY.replace(day=1)
PREV = domain.add_months(THIS, -1)


def _pay(
    client: TestClient, membership_id: str, amount: str, on: date, method: str = "cash"
) -> None:
    body = {"amount": amount, "paid_on": on.isoformat(), "method": method}
    r = client.post(f"/api/v1/membership/{membership_id}/payments", json=body)
    assert r.status_code == 201, r.text


def _summary(client: TestClient, month: str = "") -> dict:
    r = client.get("/api/v1/membership/summary", params={"month": month} if month else None)
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_parse_month() -> None:
    assert parse_month("2026-03", TODAY) == date(2026, 3, 1)
    for bad in ("", "2026", "2026-13", "2026-0", "abc-de", "1800-01", "9999-01", "99999999999-01"):
        assert parse_month(bad, TODAY) == THIS, bad
    assert month_key(date(2026, 3, 1)) == "2026-03"


def _world(admin: TestClient) -> dict[str, str]:
    north = club(admin, "Північ")
    south = club(admin, "Південь")
    a1 = athlete(admin, "Перший", north)
    a2 = athlete(admin, "Другий", south)
    a3 = athlete(admin, "Третій", north)
    month = _plan(admin, "Місячний", "1200")
    kids = _plan(admin, "Дитячий", "800")
    start = THIS.isoformat()
    m1 = _membership(admin, a1, month, start_date=start)
    m2 = _membership(admin, a2, kids, start_date=start)
    m3 = _membership(admin, a3, month, start_date=start)
    _pay(admin, m1["id"], "1200", THIS, "card")
    _pay(admin, m2["id"], "300", THIS)
    _pay(admin, m2["id"], "200", THIS, "card")
    # Last month: only one payment, for an older membership of the first athlete.
    old = _membership(admin, a1, month, start_date=PREV.isoformat())
    _pay(admin, old["id"], "1000", PREV)
    return {
        "north": north,
        "south": south,
        "a1": a1,
        "a2": a2,
        "a3": a3,
        "m2": m2["id"],
        "m3": m3["id"],
        "old": old["id"],
    }


def test_totals_breakdowns_and_debtors(admin_client: TestClient) -> None:
    w = _world(admin_client)
    s = _summary(admin_client)
    assert s["month"] == month_key(THIS)
    assert Decimal(s["received"]) == Decimal("1700") and Decimal(s["previous"]) == Decimal("1000")
    assert s["payments"] == 3 and s["payers"] == 2
    assert {k: Decimal(v) for k, v in s["by_method"].items()} == {
        "card": Decimal("1400"),
        "cash": Decimal("300"),
    }
    assert [(p["label"], Decimal(p["amount"])) for p in s["by_club"]] == [
        ("Північ", Decimal("1200")),
        ("Південь", Decimal("500")),
    ]
    assert [(p["label"], Decimal(p["amount"])) for p in s["by_plan"]] == [
        ("Місячний", Decimal("1200")),
        ("Дитячий", Decimal("500")),
    ]
    # Who has not paid: the largest debt first. The first athlete paid the current
    # membership in full and still owes 200 for the one before it.
    assert [(d["athlete_id"], Decimal(d["debt"])) for d in s["debtors"]] == [
        (w["a3"], Decimal("1200")),
        (w["a2"], Decimal("300")),
        (w["a1"], Decimal("200")),
    ]
    assert [len(d["memberships"]) for d in s["debtors"]] == [1, 1, 1]
    assert s["debtors"][2]["memberships"][0]["membership_id"] == w["old"]
    assert Decimal(s["debt"]) == Decimal("1700")
    # The month before, and a month without payments.
    prev = _summary(admin_client, month_key(PREV))
    assert Decimal(prev["received"]) == Decimal("1000") and prev["payments"] == 1
    empty = _summary(admin_client, month_key(domain.add_months(THIS, -5)))
    assert Decimal(empty["received"]) == 0 and empty["by_club"] == []
    assert Decimal(empty["debt"]) == Decimal("1700")  # debt is always "as of today"


def test_page_and_csv(admin_client: TestClient, db: Session) -> None:
    _world(admin_client)
    assert "data-summary-link" in admin_client.get("/membership").text
    page = admin_client.get("/membership/summary")
    assert page.status_code == 200
    html = page.text
    assert "data-summary-debtors" in html and "data-summary-payments" in html
    assert html.count("<tr>") >= 2 + 3 + 2  # debtors + payments + the two header rows
    assert f'value="{month_key(THIS)}"' in html and "data-summary-csv" in html
    # No "next month" arrow on the current month; there is one on the previous month.
    assert f"month={month_key(domain.add_months(THIS, 1))}" not in html
    assert (
        f"month={month_key(THIS)}"
        in admin_client.get("/membership/summary", params={"month": month_key(PREV)}).text
    )
    r = admin_client.get("/membership/summary.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert f"payments-{month_key(THIS)}.csv" in r.headers["content-disposition"]
    text = r.content.decode("utf-8-sig")
    lines = text.strip().split("\r\n")
    assert len(lines) == 4 and lines[0].startswith("Дата оплати;Спортсмен;Клуб;Тариф;Спосіб;Сума")
    assert any("Перший" in line and "1200,00" in line and "Картка" in line for line in lines)
    exported = db.scalars(
        select(AuditLog.summary).where(
            AuditLog.action == "export", AuditLog.entity_type == "membership_payment"
        )
    ).all()
    assert exported == [f"payments.csv month={month_key(THIS)} rows=3"]


def test_a_deleted_payment_does_not_count_and_a_paid_membership_stays(
    admin_client: TestClient,
) -> None:
    w = _world(admin_client)
    payments = admin_client.get(f"/api/v1/membership/{w['m2']}/payments").json()
    assert (
        admin_client.delete(f"/api/v1/membership/payments/{payments[0]['id']}").status_code == 204
    )
    s = _summary(admin_client)
    assert s["payments"] == 2
    # Money was received for it: the membership goes only after its payments.
    r = admin_client.delete(f"/api/v1/membership/{w['m2']}")
    assert r.status_code == 422 and r.json()["errors"] == {"_": "membership.error.has_payments"}
    assert _summary(admin_client)["payments"] == 2
    assert (
        admin_client.delete(f"/api/v1/membership/payments/{payments[1]['id']}").status_code == 204
    )
    assert admin_client.delete(f"/api/v1/membership/{w['m2']}").status_code == 204
    s = _summary(admin_client)
    assert s["payments"] == 1 and Decimal(s["received"]) == Decimal("1200")
    assert [d["athlete_id"] for d in s["debtors"]] == [w["a3"], w["a1"]]


def test_permissions_and_coach_scope(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    w = _world(admin_client)
    # No access to payments: no link, no page, no API.
    assert set_level(admin_client, seed, "membership", "read") == 204
    assert "data-summary-link" not in coach_client.get("/membership").text
    assert coach_client.get("/membership/summary").status_code == 403
    assert coach_client.get("/api/v1/membership/summary").status_code == 403
    # With access: only athletes of the coach's member clubs are counted.
    assert set_level(admin_client, seed, "membership.payment", "read") == 204
    r = admin_client.post(
        f"/admin/member-clubs/{w['south']}",
        data={"name": "Південь", "color": "blue", "sort_order": "1", "coaches": [seed.coach.id]},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    s = _summary(coach_client)
    assert Decimal(s["received"]) == Decimal("500") and s["payers"] == 1
    assert [d["athlete_id"] for d in s["debtors"]] == [w["a2"]]
    assert "data-summary-csv" not in coach_client.get("/membership/summary").text
    assert coach_client.get("/membership/summary.csv").status_code == 403
    # The coach's page shows their own numbers too, and nobody else's names.
    html = coach_client.get("/membership/summary").text
    assert "Другий" in html and "Перший" not in html and "Третій" not in html
    assert [p["label"] for p in s["by_club"]] == ["Південь"] and Decimal(s["previous"]) == 0
    # Payments without memberships: plans, periods and prices would leak through the summary.
    assert set_level(admin_client, seed, "membership", "none") == 204
    assert coach_client.get("/membership/summary").status_code == 403
    assert coach_client.get("/api/v1/membership/summary").status_code == 403


def test_hidden_debtors_tab_hides_the_names(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    w = _world(admin_client)
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "read")
    r = admin_client.post(
        f"/admin/member-clubs/{w['south']}",
        data={"name": "Південь", "color": "blue", "sort_order": "1", "coaches": [seed.coach.id]},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert "data-summary-debtors" in coach_client.get("/membership/summary").text
    ui_set(admin_client, "ui:membership.tab.debtors", False)
    s = _summary(coach_client)
    assert s["debtors"] == [] and Decimal(s["debt"]) == Decimal("300")  # the total stays
    html = coach_client.get("/membership/summary").text
    assert "data-summary-debtors" not in html and "tab=debtors" not in html
    assert len(_summary(admin_client)["debtors"]) == 3  # the administrator is not affected


def test_month_edges(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Крайній", club(admin_client, "Північ"))
    plan = _plan(admin_client, "Місячний", "5000")
    m = _membership(admin_client, a, plan, start_date=PREV.isoformat())
    _pay(admin_client, m["id"], "100", THIS - timedelta(days=1))  # last day of the month before
    _pay(admin_client, m["id"], "20", THIS)
    _pay(admin_client, m["id"], "3", PREV)
    s = _summary(admin_client)
    assert Decimal(s["received"]) == Decimal("20") and Decimal(s["previous"]) == Decimal("103")
    prev = _summary(admin_client, month_key(PREV))
    assert Decimal(prev["received"]) == Decimal("103") and prev["payments"] == 2


def test_csv_cells_cannot_be_formulas(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Формула", club(admin_client, "Північ"))
    m = _membership(admin_client, a, _plan(admin_client, "Місячний", "500"), start_date=str(THIS))
    body = {"amount": "500", "paid_on": THIS.isoformat(), "method": "cash", "note": "=1+1"}
    assert admin_client.post(f"/api/v1/membership/{m['id']}/payments", json=body).status_code == 201
    text = admin_client.get("/membership/summary.csv").content.decode("utf-8-sig")
    assert ";=1+1" not in text and "=1+1" in text
