"""Domain events of the family module (ids only)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class FamilyInvited(DomainEvent):
    """A cabinet made a code for somebody of the family."""

    invite_id: str
    athlete_id: str


@dataclass(frozen=True, kw_only=True)
class FamilyAsked(DomainEvent):
    """Both sides agreed: the relation waits for the staff. ``athlete_id``: whose cabinet
    gave the last word."""

    relation_id: str
    athlete_id: str


@dataclass(frozen=True, kw_only=True)
class FamilyDecided(DomainEvent):
    """The staff confirmed or declined a relation, or a confirmed one has ended
    (``status``: what the relation became)."""

    relation_id: str
    status: str
