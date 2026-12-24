"""Who a function is for (``ModuleSpec.audiences``) matches what it registers, every
function describes itself, and the needs between functions (``requires``) are checked at
start-up (settings specification 4.2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import DEFAULT_MODULES
from app.core.i18n import load_catalog
from app.core.modules.registry import ModuleRegistry, ModuleSpec, check_requires
from app.modules.athletes.extensions import PORTAL_CARD, PROFILE_SECTION
from app.modules.attendance.extensions import ABSENCE_NOTICE

ROOT = Path(__file__).resolve().parents[2]
LOCALE_DIRS = [p.parent for p in (ROOT / "app").glob("*/*/locale/uk.json")]


@pytest.fixture(scope="module")
def specs() -> list[ModuleSpec]:
    reg = ModuleRegistry()
    reg.load(DEFAULT_MODULES)
    return reg.all()


def _for_athletes(spec: ModuleSpec) -> bool:
    return bool(
        spec.athlete_paths
        or any("athlete" in n.roles for n in spec.nav)
        or spec.extensions.get(PORTAL_CARD)
    )


def _for_coaches(spec: ModuleSpec) -> bool:
    return (
        any(not r.admin_only for r in spec.resources)
        or any(not n.admin_only and (not n.roles or "coach" in n.roles) for n in spec.nav)
        # No right and no section of its own: what a coach reads is on the marking sheet.
        or bool(spec.extensions.get(ABSENCE_NOTICE))
        # Or on the athlete's card, by the right to the athletes (family).
        or bool(spec.extensions.get(PROFILE_SECTION))
    )


def test_audiences_match_the_registrations(specs: list[ModuleSpec]) -> None:
    wrong = []
    for spec in specs:
        assert set(spec.audiences) <= {"coach", "athlete"}, spec.name
        if "athlete" in spec.audiences and not _for_athletes(spec):
            wrong.append(f"{spec.name}: athlete")
        if "coach" in spec.audiences and not _for_coaches(spec):
            wrong.append(f"{spec.name}: coach")
    assert wrong == []


def test_every_function_describes_itself(specs: list[ModuleSpec]) -> None:
    catalog = load_catalog("uk", LOCALE_DIRS)
    assert [s.about_key for s in specs if s.about_key not in catalog] == []


def test_the_installed_needs_are_known_and_have_no_cycle(specs: list[ModuleSpec]) -> None:
    names = {s.name for s in specs}
    assert all(set(s.requires) <= names for s in specs)
    by_name = {s.name: s for s in specs}
    assert by_name["teams"].requires == ("competitions",)
    assert by_name["athletes"].toggleable is False


def _spec(name: str, *requires: str) -> ModuleSpec:
    return ModuleSpec(name=name, label_key=f"module.{name}", package_dir=ROOT, requires=requires)


def test_a_cycle_of_needs_stops_the_start() -> None:
    modules = {
        n: s for n, s in (("a", _spec("a", "b")), ("b", _spec("b", "c")), ("c", _spec("c", "a")))
    }
    with pytest.raises(RuntimeError, match="cycle"):
        check_requires(modules)
    # Acyclic needs, and a need that is not installed, start.
    check_requires({"a": _spec("a", "b"), "b": _spec("b", "x"), "c": _spec("c", "a", "b")})
