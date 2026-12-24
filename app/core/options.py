"""Club options: settings an administrator changes for the whole club.

An option is declared in code as a ``ClubOption``: core lists its own in
``CORE_OPTIONS``, a module contributes through the ``club.option`` extension point
(``extensions={CLUB_OPTION_EXTENSION_POINT: [...]}``). The value a club chose is one row
of ``club_option``; no row means the declared default. Values are settings, never
secrets: they are written to the audit log and, when invalid, to the server log. Reading
goes through
``ClubOptions(session, club_id).get(key)`` (``option(key)`` in templates) and costs no
query on most requests: the values of a club are kept in the process for
``CACHE_SECONDS``.

Options of a module that is switched off for the club are neither listed nor settable;
what was stored stays and counts again when the module is back.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, SessionTransaction

from app.core import timezones
from app.core.context import Actor
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import ClubOptionValue
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.admin_rights import HEAD_ONLY_MESSAGE
from app.core.rbac.service import PermissionDenied

log = logging.getLogger(__name__)

CLUB_OPTION_EXTENSION_POINT = "club.option"
CORE = "core"  # the first part of the key of a core option

GENERAL_GROUP = "admin.options.group.general"
ERROR_REQUIRED = "validation.required"
ERROR_INVALID = "validation.invalid_choice"
ERROR_CHOICE = "admin.options.error.choice"
ERROR_INT = "admin.options.error.int"
ERROR_TEXT = "admin.options.error.text"

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
_INT_RE = re.compile(r"^[+-]?\d{1,18}$")
_TRUE = frozenset({"true", "1", "on", "yes"})
_FALSE = frozenset({"false", "0", "off", "no", ""})  # "": an unticked box sends nothing

OptionValue = bool | int | str


class OptionKind(StrEnum):
    BOOL = "bool"
    INT = "int"
    CHOICE = "choice"
    TEXT = "text"


class OptionInvalid(ValidationFailed):
    """A value the option refuses. ``key`` is the i18n key of the reason (also in
    ``errors["value"]``), ``params`` what its text needs (``min``, ``max``)."""

    def __init__(self, key: str, **params: Any) -> None:
        super().__init__({"value": key})
        self.key = key
        self.params = params


class UnknownOption(KeyError):
    """No option is declared with this key, or (when it is being changed) its module is
    switched off for the club."""


@dataclass(frozen=True)
class OptionChoice:
    value: str
    # None: the value itself is shown (the name of a time zone).
    label_key: str | None = None
    # A heading for the choices that carry it and stand next to each other in the list.
    group_key: str | None = None


@dataclass(frozen=True)
class ClubOption:
    """One setting of a club.

    ``key`` starts with ``core.`` or with the name of the module that declares it
    (``membership.freeze``). ``hint_key`` is one sentence under the label: what the
    option does and whom it affects. ``default`` and ``choices`` may be functions
    without arguments, for what is known only when the application runs. ``group`` is the
    label key of the heading the option stands under on the page.

    A club that did not choose follows the default. With a fixed default, choosing the
    default's own value is the same as not choosing (no row is kept). With a computed
    default (the installation's time zone) the two differ: the default may change
    later, so an explicit choice of today's default is kept and pins the value.
    """

    key: str
    kind: OptionKind
    default: OptionValue | Callable[[], OptionValue]
    label_key: str
    hint_key: str
    group: str = GENERAL_GROUP
    order: int = 100
    # ``choice``: what can be chosen.
    choices: Sequence[OptionChoice] | Callable[[], Sequence[OptionChoice]] = ()
    # ``int``: the smallest and the largest value, both required.
    min: int | None = None
    max: int | None = None
    # ``text``: the longest value, in characters.
    max_length: int = 200
    # Whom the option touches: the keys of ``settings_nav.AUDIENCES`` ("self" excepted);
    # required, ``declared()`` refuses an option without it.
    affects: tuple[str, ...] = ()
    # ``choice``: the long list behind "Other..." (all the time zones), shown on demand.
    more_choices: Callable[[], Sequence[OptionChoice]] | None = None
    # The super-administrator's alone: nobody else is offered it, reads or changes it.
    head_only: bool = False
    # A rule about the club's other options: ``check(session, club_id, value)`` raises
    # ``OptionInvalid``. Asked for a new value and for the default a reset returns to.
    check: Callable[[Session, str, OptionValue], None] | None = None
    # What the present value is about to do, in words, under the control (empty: nothing).
    note: Callable[[Session, str, Translator], str] | None = None

    def __post_init__(self) -> None:
        if len(self.key) > 64 or not _KEY_RE.match(self.key):
            raise ValueError(f"Invalid club option key {self.key!r}")
        if self.kind is OptionKind.CHOICE and not callable(self.choices) and not self.choices:
            raise ValueError(f"Club option {self.key}: a choice needs choices")
        if self.kind is OptionKind.INT and (
            self.min is None or self.max is None or self.min > self.max
        ):
            raise ValueError(f"Club option {self.key}: a number needs min <= max")
        if self.kind is OptionKind.TEXT and self.max_length < 1:
            raise ValueError(f"Club option {self.key}: max_length must be positive")

    def default_value(self) -> OptionValue:
        return self.default() if callable(self.default) else self.default

    @property
    def computed_default(self) -> bool:
        """The default is found when asked and may change while the application lives."""
        return callable(self.default)

    def choice_list(self) -> Sequence[OptionChoice]:
        return self.choices() if callable(self.choices) else self.choices

    def more_choice_list(self) -> Sequence[OptionChoice]:
        return self.more_choices() if self.more_choices is not None else ()

    def accepts(self, value: object) -> bool:
        """Is this a value of the option, exactly as it is stored?"""
        if self.kind is OptionKind.BOOL:
            return isinstance(value, bool)
        if self.kind is OptionKind.INT:
            assert self.min is not None and self.max is not None
            return (
                isinstance(value, int)
                and not isinstance(value, bool)
                and self.min <= value <= self.max
            )
        if self.kind is OptionKind.CHOICE:
            return isinstance(value, str) and any(
                c.value == value for c in (*self.choice_list(), *self.more_choice_list())
            )
        return isinstance(value, str) and len(value) <= self.max_length

    def clean(self, raw: object) -> OptionValue:
        """The typed value out of what a form or the API sent; ``OptionInvalid``
        otherwise. No value at all (``None``) is refused for every kind: a form sends
        an empty string for an unticked box or an empty field."""
        if raw is None:
            raise OptionInvalid(ERROR_REQUIRED)
        if self.kind is OptionKind.BOOL:
            return _clean_bool(raw)
        if self.kind is OptionKind.INT:
            assert self.min is not None and self.max is not None
            number = _as_int(raw)
            if number is None or not self.min <= number <= self.max:
                raise OptionInvalid(ERROR_INT, min=self.min, max=self.max)
            return number
        if self.kind is OptionKind.CHOICE:
            chosen = raw.strip() if isinstance(raw, str) else None
            if chosen is None or not self.accepts(chosen):
                raise OptionInvalid(ERROR_CHOICE)
            return chosen
        if not isinstance(raw, str):
            raise OptionInvalid(ERROR_INVALID)
        text = raw.strip()
        if len(text) > self.max_length:
            raise OptionInvalid(ERROR_TEXT, max=self.max_length)
        return text


def _clean_bool(raw: object) -> bool:
    """A JSON boolean, or what a form sends: "true" / "on" for a ticked box, nothing for
    an empty one."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
    raise OptionInvalid(ERROR_INVALID)


def _as_int(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and _INT_RE.match(raw.strip()):
        return int(raw.strip())
    return None


# ---- the options of core ------------------------------------------------------------------

TIMEZONE = "core.timezone"
# The last choice of the short list of zones: opens the part of the world and the city.
OTHER_CHOICE = "__other__"


@lru_cache(maxsize=8)
def _zone_choices(names: tuple[str, ...]) -> tuple[OptionChoice, ...]:
    return tuple(OptionChoice(name) for name in names)


def timezone_choices() -> Sequence[OptionChoice]:
    """The short list: the installation's zone and the nearby ones."""
    return _zone_choices(timezones.ordered_zone_names()[0])


def timezone_more_choices() -> Sequence[OptionChoice]:
    """All the other zones, behind "Other..."."""
    return _zone_choices(timezones.ordered_zone_names()[1])


UI_STYLE = "core.ui_style"
APPEARANCE_GROUP = "admin.options.group.appearance"


def ui_style_choices() -> Sequence[OptionChoice]:
    """The interface styles that can be chosen now (``app.core.styles``)."""
    from app.core import styles  # styles reads the club options: imported when asked

    return styles.choices()


# Retention of the deleted records: on by default, 90 days (the owner's decision).
TRASH_PURGE = "core.trash_purge"
TRASH_DAYS = "core.trash_days"
TRASH_GROUP = "trash.option.group"
TRASH_DAYS_DEFAULT = 90
TRASH_DAYS_MIN = 30
TRASH_DAYS_MAX = 365

# Retention of the change log (``app.core.audit.retention``): ordinary and important entries.
AUDIT_DAYS = "core.audit_days"
AUDIT_IMPORTANT_DAYS = "core.audit_important_days"
AUDIT_GROUP = "audit.retention.group"
AUDIT_DAYS_MIN = 90
AUDIT_DAYS_MAX = 730
AUDIT_IMPORTANT_MIN = 365
AUDIT_IMPORTANT_MAX = 1825


def _audit_check_days(session: Session, club_id: str, value: OptionValue) -> None:
    from app.core.audit import retention  # it reads the options: imported when asked

    retention.check_days(session, club_id, value)


def _audit_check_important(session: Session, club_id: str, value: OptionValue) -> None:
    from app.core.audit import retention

    retention.check_important_days(session, club_id, value)


def _audit_note(session: Session, club_id: str, t: Translator) -> str:
    from app.core.audit import retention

    return retention.pending_text(session, club_id, t, important=False)


def _audit_note_important(session: Session, club_id: str, t: Translator) -> str:
    from app.core.audit import retention

    return retention.pending_text(session, club_id, t, important=True)


# Two-step sign-in obligatory for the staff too (``app.core.auth.second_step``).
STAFF_SECOND_STEP = "core.staff_second_step"

CORE_OPTIONS: list[ClubOption] = [
    ClubOption(
        key=TIMEZONE,
        kind=OptionKind.CHOICE,
        default=timezones.installation_zone_name,
        label_key="admin.options.core.timezone.label",
        hint_key="admin.options.core.timezone.hint",
        affects=("all",),
        choices=timezone_choices,
        more_choices=timezone_more_choices,
        order=10,
    ),
    ClubOption(
        key=UI_STYLE,
        kind=OptionKind.CHOICE,
        default="classic",
        label_key="style.label",
        hint_key="style.club_hint",
        affects=("all",),
        group=APPEARANCE_GROUP,
        choices=ui_style_choices,
        order=5,
    ),
    # Deleted records ("Видалені", ``app.core.trash``): removed for good after N days.
    ClubOption(
        key=TRASH_PURGE,
        kind=OptionKind.BOOL,
        default=True,
        label_key="trash.option.purge.label",
        hint_key="trash.option.purge.hint",
        affects=("admins",),
        group=TRASH_GROUP,
        order=90,
    ),
    ClubOption(
        key=TRASH_DAYS,
        kind=OptionKind.INT,
        default=TRASH_DAYS_DEFAULT,
        label_key="trash.option.days.label",
        hint_key="trash.option.days.hint",
        affects=("admins",),
        group=TRASH_GROUP,
        order=91,
        min=TRASH_DAYS_MIN,
        max=TRASH_DAYS_MAX,
    ),
    # The change log ("Журнал змін"): the super-administrator's, as the log itself.
    ClubOption(
        key=AUDIT_DAYS,
        kind=OptionKind.INT,
        default=AUDIT_DAYS_MIN,
        label_key="audit.retention.days.label",
        hint_key="audit.retention.days.hint",
        affects=("admins",),
        group=AUDIT_GROUP,
        order=92,
        min=AUDIT_DAYS_MIN,
        max=AUDIT_DAYS_MAX,
        head_only=True,
        check=_audit_check_days,
        note=_audit_note,
    ),
    ClubOption(
        key=AUDIT_IMPORTANT_DAYS,
        kind=OptionKind.INT,
        default=AUDIT_IMPORTANT_MIN,
        label_key="audit.retention.important.label",
        hint_key="audit.retention.important.hint",
        affects=("admins",),
        group=AUDIT_GROUP,
        order=93,
        min=AUDIT_IMPORTANT_MIN,
        max=AUDIT_IMPORTANT_MAX,
        head_only=True,
        check=_audit_check_important,
        note=_audit_note_important,
    ),
    ClubOption(
        key=STAFF_SECOND_STEP,
        kind=OptionKind.BOOL,
        default=False,
        label_key="auth.option.staff_second_step.label",
        hint_key="auth.option.staff_second_step.hint",
        affects=("coaches",),
        group="auth.option.group",
        order=80,
    ),
]


# ---- what is declared ---------------------------------------------------------------------


@dataclass(frozen=True)
class Declared:
    option: ClubOption
    module: str | None  # None: an option of core


def declared() -> dict[str, Declared]:
    """Every option of core and of the installed modules, by key. A duplicate key, a key
    outside its owner's namespace or a contribution of another type is a programming
    error: the application factory calls this (``create_app``), so such an
    application does not start."""
    out: dict[str, Declared] = {}
    from app.core.settings_nav import valid_affects

    contributed = registry.extensions(CLUB_OPTION_EXTENSION_POINT)
    for module, option in [*((None, o) for o in CORE_OPTIONS), *contributed]:
        owner = module or CORE
        if not isinstance(option, ClubOption):
            raise TypeError(f"{owner}: {CLUB_OPTION_EXTENSION_POINT} items must be ClubOption")
        if not option.key.startswith(f"{owner}."):
            raise RuntimeError(f"Club option {option.key} must start with '{owner}.'")
        if not option.affects:
            raise RuntimeError(f"Club option {option.key}: affects is required")
        if not valid_affects(option.affects) or "self" in option.affects:
            raise RuntimeError(f"Club option {option.key}: audiences {option.affects} not allowed")
        if option.key in out:
            raise RuntimeError(f"Duplicate club option {option.key}")
        out[option.key] = Declared(option, module)
    return out


def find(key: str) -> Declared:
    found = declared().get(key)
    if found is None:
        raise UnknownOption(key)
    return found


# ---- the cache ----------------------------------------------------------------------------

# How long the values of a club are kept in the process. A change made in this process
# drops them when it is committed; one made by another process (a second worker, the
# command line) is seen after this many seconds at the latest.
CACHE_SECONDS = 30.0
# The session changed options of these clubs and has not ended its transaction: until
# then it reads them from the database (its own, uncommitted values), never from the
# cache. When the transaction ends the cache forgets the clubs and the mark is cleared.
_CHANGED = "scm.club_options.changed"

_monotonic = time.monotonic  # tests replace it to let the cache expire


@dataclass
class _Entry:
    loaded: float
    stored: dict[str, Any]  # what the table has, by key
    values: dict[str, OptionValue] = field(default_factory=dict)  # checked, by key


_lock = threading.Lock()
_cache: dict[str, _Entry] = {}
_generation = 0
_warned: set[tuple[str, str, str]] = set()


def reset_cache(club_id: str | None = None) -> None:
    """Forget what is cached: of one club, or everything (tests; ``create_app`` for a
    new application)."""
    global _generation
    with _lock:
        _generation += 1
        if club_id is None:
            _cache.clear()
            _warned.clear()
        else:
            _cache.pop(club_id, None)


def _read(session: Session, club_id: str) -> dict[str, Any]:
    # Without autoflush: reading an option must not flush what the caller is still
    # building. ``ClubOptions`` flushes its own changes itself.
    with session.no_autoflush:
        rows = session.execute(
            select(ClubOptionValue.key, ClubOptionValue.value).where(
                ClubOptionValue.club_id == club_id
            )
        ).all()
    return {key: value for key, value in rows}


def _entry(session: Session, club_id: str) -> _Entry:
    if club_id in session.info.get(_CHANGED, ()):
        return _Entry(0.0, _read(session, club_id))
    now = _monotonic()
    entry = _cache.get(club_id)
    if entry is not None and now - entry.loaded < CACHE_SECONDS:
        return entry
    generation = _generation
    entry = _Entry(now, _read(session, club_id))
    with _lock:
        # Dropped while it was being read: somebody changed an option, do not keep it.
        if generation == _generation:
            _cache[club_id] = entry
    return entry


def _value(club_id: str, entry: _Entry, key: str) -> OptionValue:
    if key not in entry.values:
        entry.values[key] = _checked(club_id, find(key).option, entry.stored)
    return entry.values[key]


def _checked(club_id: str, option: ClubOption, stored: dict[str, Any]) -> OptionValue:
    """The stored value when it is one the option accepts, else the default: a row
    edited by hand, or a choice that is gone, must not break the pages."""
    if option.key not in stored:
        return option.default_value()
    value = stored[option.key]
    if option.accepts(value):
        return value  # type: ignore[no-any-return]
    seen = (club_id, option.key, repr(value))
    if seen not in _warned:
        _warned.add(seen)
        log.warning(
            "Club %s: the stored value %r of the option %s is not valid, the default is used",
            club_id,
            value,
            option.key,
        )
    return option.default_value()


def cached_value(club_id: str, key: str) -> OptionValue | None:
    """The option's value when the club's values are in the cache and fresh, else None.
    For a caller that has no database session (``app.core.clock.zone_of``)."""
    entry = _cache.get(club_id)
    if entry is None or _monotonic() - entry.loaded >= CACHE_SECONDS:
        return None
    return _value(club_id, entry, key)


def _transaction_ended(session: Session, transaction: SessionTransaction) -> None:
    """The transaction in which a session changed options is over. Committed: what other
    sessions read and cached while the change waited is the old value, so the clubs are
    read again. Rolled back: nothing changed. Either way the session, which may live
    long (a job, the command line), goes back to the cache. Savepoints do not count."""
    if transaction.parent is None and not transaction.nested:
        for club_id in session.info.pop(_CHANGED, ()):
            reset_cache(club_id)


event.listen(Session, "after_transaction_end", _transaction_ended)


# ---- the service --------------------------------------------------------------------------


@dataclass(frozen=True)
class OptionState:
    """An option with the club's value, for the settings page and the API."""

    option: ClubOption
    module: str | None
    value: OptionValue
    default: OptionValue
    choices: Sequence[OptionChoice]
    # False: the club did not choose, the default applies.
    chosen: bool


class ClubOptions:
    """The options of one club. Reading is open to any code of the club; changing is
    for the club's administrators and does not commit (the caller does)."""

    def __init__(self, session: Session, club_id: str) -> None:
        self.session = session
        self.club_id = club_id

    def get(self, key: str) -> Any:
        """The club's value, or the declared default. ``KeyError`` (``UnknownOption``)
        for a key nobody declared: that is a mistake in the code, not in the data."""
        return _value(self.club_id, _entry(self.session, self.club_id), key)

    def states(self, actor: Actor | None = None) -> list[OptionState]:
        """The options the club can set (core's, and those of the modules that are on
        for the club), in the order of the page. An option of the super-administrator
        alone is there only when ``actor`` is one."""
        access = ModuleAccess(self.session, self.club_id)
        entry = _entry(self.session, self.club_id)
        out = []
        for found in declared().values():
            if not _offered(found, access):
                continue
            option = found.option
            if option.head_only and not (actor is not None and actor.is_superadmin):
                continue
            out.append(
                OptionState(
                    option=option,
                    module=found.module,
                    value=_value(self.club_id, entry, option.key),
                    default=option.default_value(),
                    choices=option.choice_list() if option.kind is OptionKind.CHOICE else (),
                    chosen=option.key in entry.stored,
                )
            )
        return sorted(out, key=lambda s: (s.option.order, s.option.key))

    def state(self, key: str, actor: Actor | None = None) -> OptionState:
        """One option; ``PermissionDenied`` for one that is not ``actor``'s to see."""
        self._require_head(self._settable(key), actor)
        return next(s for s in self.states(actor) if s.option.key == key)

    def set(self, key: str, raw: object, actor: Actor) -> OptionValue:
        """Check ``raw`` (a form value or a JSON value) and store it. A value equal to a
        fixed default removes the row; one equal to a computed default is kept (it pins
        the value, see ``ClubOption``). ``PermissionDenied`` unless ``actor`` is an
        administrator of this club, ``UnknownOption`` for a key that is not declared or
        whose module is off for the club, ``OptionInvalid`` for a bad value."""
        self._require_admin(actor)
        option = self._settable(key)
        self._require_head(option, actor)
        value = option.clean(raw)
        if option.check is not None:
            option.check(self.session, self.club_id, value)
        pins = option.computed_default or not _same(value, option.default_value())
        self._store(option, value if pins else None)
        return value

    def reset(self, key: str, actor: Actor) -> None:
        """Back to the default: the club's row is removed."""
        self._require_admin(actor)
        option = self._settable(key)
        self._require_head(option, actor)
        if option.check is not None:
            option.check(self.session, self.club_id, option.default_value())
        self._store(option, None)

    def _require_admin(self, actor: Actor) -> None:
        if not actor.is_admin or actor.club_id != self.club_id:
            raise PermissionDenied("club.options")

    @staticmethod
    def _require_head(option: ClubOption, actor: Actor | None) -> None:
        if option.head_only and not (actor is not None and actor.is_superadmin):
            raise PermissionDenied("club.options", HEAD_ONLY_MESSAGE)

    def _settable(self, key: str) -> ClubOption:
        found = find(key)
        if not _offered(found, ModuleAccess(self.session, self.club_id)):
            raise UnknownOption(key)
        return found.option

    def _row(self, key: str) -> ClubOptionValue | None:
        return self.session.scalar(
            select(ClubOptionValue).where(
                ClubOptionValue.club_id == self.club_id, ClubOptionValue.key == key
            )
        )

    def _store(self, option: ClubOption, value: OptionValue | None) -> None:
        """Through the ORM, row by row, so the audit log records the value before and
        after. ``None``: no row, the default applies."""
        row = self._row(option.key)
        if value is None:
            if row is None:
                return
        elif row is not None and _same(row.value, value):
            return
        # Until the transaction ends the session reads the club's values from the
        # database; then the cache forgets the club (``_transaction_ended``).
        self.session.info.setdefault(_CHANGED, set()).add(self.club_id)
        if value is None:
            self.session.delete(row)
        elif row is None:
            self._insert(option.key, value)
        else:
            row.value = value
        self.session.flush()
        reset_cache(self.club_id)

    def _insert(self, key: str, value: OptionValue) -> None:
        """The club's first value of the option. Two requests may come here at the same
        moment, both having found no row: the unique index refuses the insert of the
        second, which then changes the row the first one made."""
        try:
            with savepoint(self.session):
                self.session.add(ClubOptionValue(club_id=self.club_id, key=key, value=value))
                self.session.flush()
        except IntegrityError:
            row = self._row(key)
            if row is None:  # not that race: let the error be seen
                raise
            if not _same(row.value, value):
                row.value = value


def _offered(found: Declared, access: ModuleAccess) -> bool:
    """Core's options always; a module's while the module is on for the club."""
    return found.module is None or access.is_enabled(found.module)


def _same(a: object, b: object) -> bool:
    """Equal and of one type: ``True`` is not the number 1."""
    return type(a) is type(b) and a == b
