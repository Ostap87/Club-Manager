"""Athlete profile section "Тренери"."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.models import Athlete
from app.modules.profiles.service import CoachService


def athlete_coaches(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    return {"cards": CoachService(session, ctx).for_athlete(athlete, date.today())}
