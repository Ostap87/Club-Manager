"""Head lines of the federations, level and achievements profile blocks."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace as NS

from app.core.i18n import Translator, load_catalog
from app.modules.regalia.summary import achievements_summary, level_summary
from app.modules.sport.summary import federations_summary

MODULES = Path(__file__).resolve().parents[2] / "app" / "modules"
T = Translator("uk", load_catalog("uk", [MODULES / m / "locale" for m in ("sport", "regalia")]))


def _m(short: str, season: int) -> NS:
    return NS(season=season, federation=NS(short_name=short))


def test_federations_summary() -> None:
    assert federations_summary({"memberships": []}, T).text == T.gettext("sport.empty")

    rows = [(_m("IBJJF", 2026), "paid"), (_m("AJP", 2026), "paid"), (_m("UWW", 2025), "unpaid")]
    s = federations_summary({"memberships": rows, "season": 2026}, T)
    assert s.text == "IBJJF, AJP · внески сплачено"
    assert not s.attention

    rows.append((_m("UFBJJ", 2026), "unpaid"))
    s = federations_summary({"memberships": rows, "season": 2026}, T)
    assert s.text == f"IBJJF, AJP, UFBJJ · {T.ngettext('sport.summary.unpaid', 1)}"
    assert s.attention

    # No membership for the current season: the latest one stands in.
    s = federations_summary({"memberships": rows, "season": 2030}, T)
    assert s.text.startswith("IBJJF, AJP, UFBJJ")

    many = [(_m(x, 2026), "paid") for x in ("A", "B", "C", "D", "E")]
    s = federations_summary({"memberships": many, "season": 2026}, T)
    assert s.text.startswith("A, B, C " + T.gettext("common.more_n", n=2))


def test_level_summary() -> None:
    assert level_summary({"current": []}, T).text == T.gettext("regalia.empty")
    belt = NS(rank=NS(name="Синій"), is_belt=True, stripes=2)
    rank = NS(rank=NS(name="КМС"), is_belt=False, stripes=0)
    s = level_summary({"current": [belt, rank]}, T)
    assert s.text == f"Синій, {T.ngettext('regalia.stripes_n', 2)} · КМС"


def test_achievements_summary() -> None:
    assert achievements_summary({"titles": []}, T).text == T.gettext("regalia.titles_empty")
    at = datetime(2026, 1, 1)
    titles = [
        NS(name="Old", awarded_on=date(2024, 5, 1), created_at=at),
        NS(name="New", awarded_on=date(2025, 5, 1), created_at=at),
        NS(name="Undated", awarded_on=None, created_at=at),
    ]
    s = achievements_summary({"titles": titles}, T)
    assert s.text == (
        f"{T.ngettext('regalia.summary.achievements', 3)} · "
        f"{T.gettext('regalia.summary.last', name='New')}"
    )


def test_the_parts_of_a_head_line_are_joined_by_a_middle_dot() -> None:
    """A lost character once left " ? " between the parts of these two lines."""
    from app.modules.competitions.models import RegistrationStatus
    from app.modules.competitions.summary import registrations_summary
    from app.modules.membership.profile_summary import summary

    t = Translator(
        "uk", load_catalog("uk", [MODULES / m / "locale" for m in ("membership", "competitions")])
    )
    ctx = {
        "m": NS(plan=NS(name="8 тренувань"), start_date=date(2026, 3, 1)),
        "fz": NS(end=date(2026, 3, 31)),
        "usage": NS(counted=True, left=3, total=8),
        "status": "active",
        "badge": {"active": "badge-success"},
    }
    text = summary(ctx, t).text
    assert " · " in text and "?" not in text
    reg = NS(
        status=RegistrationStatus.REGISTERED.value,
        tournament=NS(deleted_at=None, name="Кубок", starts_on=date(2026, 4, 1)),
    )
    text = registrations_summary({"registrations": [reg]}, t).text
    assert " · " in text and "?" not in text
