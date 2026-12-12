"""Domain events of the teams module (ids only, no personal data)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class TeamCreated(DomainEvent):
    team_id: str


@dataclass(frozen=True, kw_only=True)
class TeamUpdated(DomainEvent):
    team_id: str


@dataclass(frozen=True, kw_only=True)
class TeamMemberAdded(DomainEvent):
    team_id: str
    member_id: str
    athlete_id: str
