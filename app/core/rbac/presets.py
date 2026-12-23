"""Ready-made sets of coach permissions for the permission matrix.

A preset is a default level plus exceptions per resource key. Keys of modules that are
not installed are simply never asked for, and a resource this table does not know (a new
module) gets the preset's default, so core needs no knowledge of the modules beyond
these names. Levels are clamped to what the resource supports (see :func:`level_for`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.rbac.permissions import Level, Resource

N, R, P, W = Level.NONE, Level.READ, Level.PROPOSE, Level.WRITE

# Never granted by a preset, whatever its default: personal or installation-wide things
# the administrator should switch on deliberately for one person.
_DELIBERATE: dict[str, Level] = {
    "athlete.identity": N,
    "membership.payment": N,
    "membership.details": N,  # where the parents send the money: given by name (1.4.0)
    "equipment.issue": N,  # who has the club's things, the deposits and the notes
    "mail": N,
    "cloud": N,
    "exchange": N,
    "athlete.share": N,
    # Appointing one's own helpers (owner's decision Q2-6): the coach role gets it below.
    "staff.appoint": N,
    "expense": N,  # the club's money: administrators only until granted (1.3.0, C2)
}


@dataclass(frozen=True)
class Preset:
    key: str
    default: Level
    levels: dict[str, Level] = field(default_factory=dict)

    @property
    def label_key(self) -> str:
        return f"admin.presets.{self.key}"

    @property
    def hint_key(self) -> str:
        return f"admin.presets.{self.key}.hint"


PRESETS: tuple[Preset, ...] = (
    Preset("none", N),
    Preset("viewer", R, dict(_DELIBERATE)),
    Preset(
        "assistant",
        N,
        {
            "attendance": W,
            # Without the groups there is no schedule, and «Сьогодні» stays empty.
            "training.group": R,
            "attendance.scan": W,
            "athlete.core": R,
            "athlete.contacts": R,
            "athlete.restriction": R,
            "athlete.weight": W,
            "athlete.regalia": R,
            "athlete.results": R,
            "tournament": R,
            "team": R,
            "coach": R,
        },
    ),
    # The person at the reception: scans the visitors and sees which trainings are on. No
    # contacts, health, money or notes: a scan itself says who came and to what.
    Preset("reception", N, {"attendance.scan": W, "training.group": R}),
    Preset(
        "coach",
        R,
        {
            **_DELIBERATE,
            "attendance": W,
            "attendance.scan": W,
            "athlete.core": P,
            "athlete.weight": W,
            "athlete.notes": W,
            "athlete.restriction": W,
            "athlete.regalia": P,
            "athlete.results": W,
            "team": W,
            "helper": W,
            "staff.appoint": W,
        },
    ),
    Preset("head", W, {"cloud": R, "exchange": R, "expense": N, "membership.details": N}),
)

_BY_KEY = {p.key: p for p in PRESETS}


def get(key: str) -> Preset | None:
    return _BY_KEY.get(key)


def level_for(preset: Preset, resource: Resource) -> Level:
    """The preset's level for a resource, lowered to what the resource supports."""
    return resource.clamp(preset.levels.get(resource.key, preset.default))
