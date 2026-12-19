"""Time zone names: the installation's own zone and the list a club chooses from.

``SCM_TIMEZONE`` is the zone of the installation: the schedule of the background jobs
runs in it, and it is the zone of a club that did not choose one (the club option
``core.timezone``, see ``app.core.options`` and ``app.core.clock``).
"""

from __future__ import annotations

import logging
from datetime import datetime
from functools import lru_cache
from importlib import resources
from zoneinfo import ZoneInfo, available_timezones

from app.core.config import get_settings
from app.core.db import utcnow

log = logging.getLogger(__name__)

UTC_NAME = "UTC"
# Offered first, right after the installation's zone: where the clubs mostly are.
NEARBY = (
    "Europe/Kyiv",
    "Europe/Warsaw",
    "Europe/Chisinau",
    "Europe/Bucharest",
    "Europe/Bratislava",
    "Europe/Budapest",
    "Europe/Prague",
    "Europe/Vilnius",
    "Europe/Riga",
    "Europe/Tallinn",
    "Europe/Berlin",
    "Europe/Vienna",
    "Europe/Rome",
    "Europe/Paris",
    "Europe/Madrid",
    "Europe/Lisbon",
    "Europe/London",
    "Europe/Istanbul",
    UTC_NAME,
)
# Without the list of the tz database: names of places only ("Europe/Kyiv"), not the
# old aliases ("Poland", "EET", "Etc/GMT+2").
_AREAS = frozenset(
    {
        "Africa",
        "America",
        "Antarctica",
        "Arctic",
        "Asia",
        "Atlantic",
        "Australia",
        "Europe",
        "Indian",
        "Pacific",
    }
)

_reported: set[str] = set()


def zone(name: str) -> ZoneInfo | None:
    """The zone with this name, or None when there is no such zone."""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):  # unknown key, a malformed one, a broken file
        return None


def installation_zone_name() -> str:
    """``SCM_TIMEZONE``; UTC when that is not the name of a zone (said once in the log)."""
    name = get_settings().timezone
    if zone(name) is None:
        if name not in _reported:
            _reported.add(name)
            log.error("SCM_TIMEZONE=%r is not a time zone; UTC is used instead", name)
        return UTC_NAME
    return name


def installation_zone() -> ZoneInfo:
    return ZoneInfo(installation_zone_name())


def _places() -> frozenset[str]:
    """Names the tz database itself lists as the zones of places (``zone.tab``)."""
    try:
        table = resources.files("tzdata").joinpath("zoneinfo", "zone.tab")
        lines = table.read_text(encoding="utf-8").splitlines()
    except (ModuleNotFoundError, OSError):
        return frozenset()
    columns = (line.split("\t") for line in lines if line and not line.startswith("#"))
    return frozenset(c[2] for c in columns if len(c) > 2)


@lru_cache(maxsize=1)
def zone_names() -> tuple[str, ...]:
    """Zones a club may choose, sorted: one name per place, and UTC."""
    known = available_timezones()
    places = _places() & known
    if not places:
        places = frozenset(n for n in known if n.partition("/")[0] in _AREAS)
    return tuple(sorted(places | {UTC_NAME}))


@lru_cache(maxsize=4)
def _ordered(first: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    names = zone_names()
    known = set(names)
    head = tuple(dict.fromkeys([first, *(n for n in NEARBY if n in known)]))
    return head, tuple(n for n in names if n not in head)


def ordered_zone_names() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(the installation's zone and the nearby ones, all the others). The installation's
    zone is always offered, also when it is an old alias the list leaves out."""
    return _ordered(installation_zone_name())


# ---- words for the interface ---------------------------------------------------------------

# The parts of the world of "Other...", in the order of the list; the label of each is
# ``timezone.area.<key>``.
AREA_KEYS = (
    "europe",
    "asia",
    "america",
    "africa",
    "australia",
    "pacific",
    "atlantic",
    "indian",
    "antarctica",
    "arctic",
)


def city_key(name: str) -> str:
    """The locale key of the city of a nearby zone: ``timezone.city.europe_kyiv``."""
    return "timezone.city." + name.lower().replace("/", "_")


def place(name: str) -> str:
    """The place of a zone as its name says it: "America/New_York" -> "New York"."""
    return name.rsplit("/", 1)[-1].replace("_", " ")


def area_of(name: str) -> str | None:
    """The key of the part of the world of a zone (``AREA_KEYS``), None for UTC."""
    head = name.partition("/")[0].lower()
    return head if head in AREA_KEYS and "/" in name else None


def area_zones(area: str) -> tuple[str, ...]:
    """The zones of a part of the world, in the order of ``zone_names``."""
    return tuple(n for n in zone_names() if area_of(n) == area)


def offset(name: str, at: datetime | None = None) -> str:
    """The zone's offset from UTC now (or at ``at``): "+2", "+5:30", "-3:30", "+0"."""
    found = zone(name)
    delta = (at or utcnow()).astimezone(found).utcoffset() if found else None
    minutes = int(delta.total_seconds() // 60) if delta is not None else 0
    sign = "-" if minutes < 0 else "+"
    hours, rest = divmod(abs(minutes), 60)
    return f"{sign}{hours}:{rest:02d}" if rest else f"{sign}{hours}"
