from __future__ import annotations

import pytest

from app.core.models import Role
from app.core.rbac.permissions import Action, Decision, Level, decide, parse_permission

ALL_ACTIONS = list(Action)


@pytest.mark.parametrize("action", ALL_ACTIONS)
def test_admin_is_always_allowed(action: Action) -> None:
    assert decide(Role.ADMIN, Level.NONE, action) == Decision.ALLOW


@pytest.mark.parametrize(
    ("level", "read", "write"),
    [
        (Level.NONE, Decision.DENY, Decision.DENY),
        (Level.READ, Decision.ALLOW, Decision.DENY),
        (Level.PROPOSE, Decision.ALLOW, Decision.PROPOSE),
        (Level.WRITE, Decision.ALLOW, Decision.ALLOW),
    ],
)
def test_coach_levels(level: Level, read: Decision, write: Decision) -> None:
    assert decide(Role.COACH, level, Action.READ) == read
    assert decide(Role.COACH, level, Action.CREATE) == write
    assert decide(Role.COACH, level, Action.UPDATE) == write


@pytest.mark.parametrize(
    "action", [Action.DELETE, Action.RESTORE, Action.PURGE, Action.EXPORT, Action.APPROVE]
)
def test_coach_can_never_delete_or_administer(action: Action) -> None:
    assert decide(Role.COACH, Level.WRITE, action) == Decision.DENY


def test_admin_only_resource_denied_for_coach_even_with_write() -> None:
    assert decide(Role.COACH, Level.WRITE, Action.READ, admin_only=True) == Decision.DENY


@pytest.mark.parametrize("role", [Role.ATHLETE, None])
def test_athlete_and_anonymous_are_denied_by_matrix(role: Role | None) -> None:
    assert decide(role, Level.WRITE, Action.READ) == Decision.DENY


def test_parse_permission() -> None:
    assert parse_permission("athlete.core.update") == ("athlete.core", Action.UPDATE)
    with pytest.raises(ValueError):
        parse_permission("athlete")
    with pytest.raises(ValueError):
        parse_permission("athlete.fly")
