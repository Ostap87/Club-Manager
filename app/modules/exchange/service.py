"""Exchange packages between installations: export, upload, preview, commit.

Export: the user picks athletes they can see, fields from the sharing vocabulary that they
can read, and file categories they can read. Values go into the package twice: formatted
reference values for every selected column, and raw values from the module handlers
(``exchange.field_handler``) that can be imported.

Import: the uploaded package is validated (``package.read``) and parked server-side
under a token for preview. Commit applies the chosen rows through the module handlers,
so RBAC and the propose flow are exactly those of the regular forms. Each row is written
in a savepoint and committed on its own: a row that fails is counted and does not undo
or stop the others, and a long import lets the other writers in about once a second.
Inside the row each handler's writes are atomic: a handler that fails or answers "error"
gives up only its own section, and the other handlers' writes in the row are kept.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import logging
import secrets
import time
import traceback
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from itertools import groupby
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, select, update
from sqlalchemy.exc import (
    InterfaceError,
    OperationalError,
    PendingRollbackError,
    StatementError,
)
from sqlalchemy.orm import Session

from app.core.audit.service import actor_for, bind_actor, record
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import after_commit, after_rollback, savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import Club
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import resources
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import ReportColumn, RunContext, format_value
from app.core.storage import Storage
from app.core.storage.images import sniff
from app.core.tenancy import NotFound
from app.core.version import APP_VERSION
from app.core.watch import count_export
from app.modules.athletes.duplicates import Duplicates, MatchKeys, digest, norm
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.queries import has_disciplines, in_clubs, scoped, search
from app.modules.athletes.service import AthleteService, MemberClubService
from app.modules.athletes.sharing import ShareService
from app.modules.exchange import package as pkg
from app.modules.exchange.extensions import (
    EXTENSION_POINT,
    DiffRow,
    ExchangeContext,
    FieldHandler,
    FileCategory,
)
from app.modules.exchange.models import (
    ExchangeLink,
    ExportPreset,
    ImportRecord,
    Installation,
    PendingUpload,
)
from app.modules.exchange.settings import ExchangeSettings

log = logging.getLogger(__name__)

RESOURCE = "exchange"
PENDING_MINUTES = 60
ACTIONS = ("create", "update", "skip")
# The outcomes of a row that is stored. A parked package remembers such rows
# (``PendingUpload.done``), and a second attempt at the same package leaves them alone.
DONE = ("created", "updated", "proposed")
# A row that fails with one of these did not fail by its own data: the database is busy
# or gone, or the session can no longer be used. The rows after it would fail the same
# way (each after the full wait for the lock), so the import stops.
SESSION_ERRORS = (OperationalError, InterfaceError, PendingRollbackError)


class ImportStopped(Exception):
    """The import could not go on: the database or the session failed, not a row. What
    was imported before is committed and recorded; the uploaded package is kept, so the
    same import can be started again with the same token: the rows in ``done`` (id in
    the package -> outcome) are then left alone. ``counts`` describe the package so far,
    over all attempts, each row once."""

    def __init__(self, counts: dict[str, int], done: dict[str, str]) -> None:
        super().__init__(counts)
        self.counts = counts
        self.done = done

    @property
    def imported(self) -> int:
        return self.counts["created"] + self.counts["updated"] + self.counts["proposed"]


class _SessionUnusable(Exception):
    """From a row to the import: stop, the cause is not the row."""


class _Turns:
    """The turn of the other writers during a long import.

    Each row is a transaction of its own, but the next row takes the write lock again
    within a fraction of a millisecond of the commit, and somebody who waits for the
    lock looks again only every 100 ms at the longest (SQLite's busy handler): it would
    hardly ever find the lock free, and give up after its ``busy_timeout``. So about
    every ``every`` seconds the import waits ``pause`` seconds between two rows, with no
    transaction open: a little longer than those 100 ms, which is a turn for one who
    waits. Somebody else's write then waits about ``every`` seconds plus the row in
    hand, not the length of the import."""

    def __init__(self, every: float, pause: float) -> None:
        self.every, self.pause = every, pause
        self.last = time.monotonic()

    def give(self) -> None:
        """Between two rows: wait, when it is time again."""
        if self.pause > 0 and time.monotonic() - self.last >= self.every:
            time.sleep(self.pause)
            self.last = time.monotonic()


# The key of ``ValidationFailed.errors`` when a possible duplicate is not confirmed.
CONFIRM = "confirm_duplicates"


class _Gone(Exception):
    """From a row to the import: the parked package is not there any more. Another
    request finished the same import meanwhile (or the package's hour ran out)."""


@dataclass
class _Progress:
    """An import of a parked package on its way: the upload, and the rows of the package
    that are stored, by their id in the package, as the upload itself said when it was
    last asked. Other attempts are included: earlier ones, and one that runs at the
    same moment (a second click, the request sent again too early)."""

    upload_id: str
    done: dict[str, str]


def _without_values(e: Exception) -> tuple[type[BaseException], BaseException, Any]:
    """What to log of a row's failure. An error of a statement, as SQLAlchemy words it,
    quotes the statement with the values bound into it: the person's data. The error
    underneath (the driver's, as a rule) says what went wrong without them; the
    traceback is the same."""
    cause = e.orig if isinstance(e, StatementError) and e.orig is not None else e
    return type(cause), cause, e.__traceback__


def _row_id(entry: Mapping[str, Any]) -> str:
    """The row's id in the package, for the log. It is an id of the other installation
    (26 letters and digits); a package that puts something else there gets it cut and
    cleaned, so the log line stays one line and carries no text of the sender's."""
    raw = str(entry.get("source_id") or "")[:26]
    return "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "?" for c in raw)


class RowStorage(Storage):
    """The storage as a row of an import sees it: a file the row writes is removed again
    when the row is rolled back (its savepoint or its transaction), so a row that fails
    leaves no file without a record. Everything else goes straight through."""

    def __init__(self, inner: Storage, session: Session) -> None:
        self.inner = inner
        self.session = session

    def put(self, key: str, data: bytes) -> None:
        self.inner.put(key, data)
        after_rollback(self.session, partial(self.inner.delete, key))

    def get(self, key: str) -> bytes | None:
        return self.inner.get(key)

    def delete(self, key: str) -> None:
        self.inner.delete(key)

    def exists(self, key: str) -> bool:
        return self.inner.exists(key)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def installation(session: Session) -> Installation:
    """This installation's id, created once."""
    inst = session.scalar(select(Installation).order_by(Installation.created_at))
    if inst is None:
        inst = Installation()
        session.add(inst)
        session.flush()
    return inst


@dataclass
class ColumnGroup:
    label_key: str
    columns: list[ReportColumn]


@dataclass
class HandlerState:
    handler: FieldHandler
    status: str  # "ok" | "module_disabled" | "no_permission"
    diff: list[DiffRow] = field(default_factory=list)


@dataclass
class RowPreview:
    source_id: str
    name: str
    birth_date: str
    status: str  # "new" | "duplicate" | "error"
    match_id: str | None = None
    match_name: str | None = None
    matched_by: str | None = None  # "link" | "name"
    handlers: list[HandlerState] = field(default_factory=list)
    reference: list[tuple[str, str]] = field(default_factory=list)  # read-only columns
    error: str | None = None
    # Others the incoming data matches, athletes and earlier rows of the package (their
    # names): the row is skipped unless the person chooses an action, which says "it is
    # somebody else" and needs ``confirm_token`` ("": nothing to confirm).
    duplicates: Duplicates | None = None
    same_rows: list[str] = field(default_factory=list)
    confirm_token: str = ""
    # For a row that matches an athlete: whom else it looks like when a new athlete is
    # created from it all the same (an update leaves what they share as it was).
    create_duplicates: Duplicates | None = None
    create_same_rows: list[str] = field(default_factory=list)
    # The outcome, when an earlier attempt at this parked package stored the row: it is
    # not a choice any more, a second attempt leaves it alone.
    done: str | None = None

    @property
    def default_action(self) -> str:
        if self.done or self.duplicates is not None or self.same_rows:
            return "skip"
        return {"new": "create", "duplicate": "update"}.get(self.status, "skip")


@dataclass(frozen=True)
class _Visible:
    """The athletes the importing person sees, by id and by who they are."""

    by_id: dict[str, Athlete]
    by_name: dict[tuple[str, str, str], list[Athlete]]

    @classmethod
    def of(cls, athletes: Iterable[Athlete]) -> _Visible:
        by_id = {a.id: a for a in athletes}
        by_name: dict[tuple[str, str, str], list[Athlete]] = {}
        for a in by_id.values():
            key = _dup_key(a.last_name, a.first_name, a.birth_date.isoformat())
            by_name.setdefault(key, []).append(a)
        return cls(by_id, by_name)

    def named(self, entry: Mapping[str, Any], but: Container[str] = ()) -> Athlete | None:
        """The first athlete with the name and the birth date of a row."""
        core = (entry.get("data") or {}).get("athletes.core", {})
        key = _dup_key(core.get("last_name"), core.get("first_name"), core.get("birth_date"))
        if not key[0] or not key[2]:
            return None
        return next((a for a in self.by_name.get(key, ()) if a.id not in but), None)


@dataclass
class _Likeness:
    """Whom one row looks like (``_Resemblance.of``)."""

    found: Duplicates | None = None
    rows: list[str] = field(default_factory=list)  # names of earlier rows
    token: str = ""
    # The same for a row that matches an athlete, when it is created all the same: only
    # what the two above do not say.
    create_found: Duplicates | None = None
    create_rows: list[str] = field(default_factory=list)


class _Resemblance:
    """Whom the rows of a package look like, row by row in their order. The preview shows
    it and ``commit`` looks again before it writes: a token stands for what the person
    was shown, so nobody confirms an athlete added in the meantime unseen.

    A token does not depend on how far the import has come (``done``): the rows stored
    already count as earlier rows of the package, as before, and the athletes they
    created or updated are not news. So a stopped import goes on with the tokens it
    began with."""

    def __init__(
        self,
        svc: ExchangeService,
        xc: ExchangeContext,
        source: str,
        done: Mapping[str, str],
        visible: _Visible,
    ) -> None:
        self.athletes = AthleteService(xc.session, xc.ctx, xc.perms, xc.storage)
        self.xc = xc
        self.done = done
        self.visible = visible
        self.handlers = [h for h in svc.handlers() if h.module == "athletes"]
        links = svc.linked(source)
        self.created = {links[r] for r, how in done.items() if how == "created" and r in links}
        # key -> the earlier rows with it: (row, its name).
        self.seen: dict[tuple[str, Any], list[tuple[str, str]]] = {}
        # The athletes the earlier rows are about. A token leaves them out: storing those
        # rows may give them, or take from them, what they share with a later row.
        self.about: set[str] = set()

    def of(self, entry: Mapping[str, Any], match: Athlete | None) -> _Likeness:
        """Every row is given, in the order of the package; one that is stored or cannot
        be imported gets no answer."""
        src = _src(entry)
        data = entry.get("data") or {}
        if match is not None and match.id in self.created:
            # Created by an earlier row of this very package, or by this one: then the
            # athlete it matched before that.
            match = self.visible.named(entry, self.created)
        if src not in self.done and match is None and _nameless(entry):
            return _Likeness()
        whole: dict[str, Any] = {}
        for h in self.handlers:
            whole.update(data.get(h.key) or {})
        earlier = {k: list(self.seen.get(k, ())) for k in MatchKeys.of(whole).items()}
        name = f"{whole.get('last_name') or ''} {whole.get('first_name') or ''}".strip() or "—"
        for k in earlier:
            self.seen.setdefault(k, []).append((src, name))
        answer = _Likeness() if src in self.done else self._answer(src, data, match, earlier)
        if match is not None:
            self.about.add(match.id)
        return answer

    def _answer(
        self,
        src: str,
        data: Mapping[str, Any],
        match: Athlete | None,
        earlier: Mapping[tuple[str, Any], list[tuple[str, str]]],
    ) -> _Likeness:
        found, rows, ids = self._like(data, match, earlier)
        if match is None:
            token = digest([src, None, ids, list(rows)]) if found or rows else ""
            return _Likeness(found, list(rows.values()), token)
        created, create_rows, create_ids = self._like(data, None, earlier)
        shown = {match.id, *(h.athlete_id for h in found.hits)} if found else {match.id}
        others = [i for i in create_ids if i != match.id]
        return _Likeness(
            found,
            list(rows.values()),
            digest([src, match.id, ids, list(rows), others, list(create_rows)]),
            created.without(shown) if created else None,
            [n for r, n in create_rows.items() if r not in rows],
        )

    def _like(
        self,
        data: Mapping[str, Any],
        match: Athlete | None,
        earlier: Mapping[tuple[str, Any], list[tuple[str, str]]],
    ) -> tuple[Duplicates | None, dict[str, str], list[str]]:
        """``(athletes, {earlier row: its name}, ids for the token)`` of a row that
        updates ``match`` or creates an athlete (None)."""
        incoming: dict[str, Any] = {}
        for h in self.handlers:
            if h.key in data and h.writable(self.xc, match is None):
                incoming.update(data[h.key])
        keys = self.athletes.match_keys(match, incoming).items()
        same = sorted({r for k in keys for r in earlier.get(k, ())})
        found = self.athletes.possible_duplicates(match, incoming)
        apart = self.created | self.about
        ids = sorted({h.athlete_id for h in found.hits} - apart) if found else []
        return found, dict(same), ids


@dataclass
class Preview:
    token: str
    upload: PendingUpload
    manifest: dict[str, Any]
    rows: list[RowPreview]
    importable_columns: list[tuple[str, str]]  # (column key, label) that handlers can write
    skipped_handlers: list[tuple[str, str]]  # (label, reason) for the whole package

    @property
    def already_done(self) -> int:
        """How many rows an earlier attempt at this package stored."""
        return sum(1 for row in self.rows if row.done)


class ExchangeService:
    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        perms: PermissionService,
        storage: Storage,
        t: Translator,
        settings: Settings,
        today: date | None = None,
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.storage = storage
        self.t = t
        self.settings = settings
        self.xsettings = ExchangeSettings()
        self.today = today or ctx.today()
        self.share = ShareService(session, ctx, perms, t, self.today)
        self.access = ModuleAccess(session, ctx.club_id)

    # ---- permissions --------------------------------------------------------------------

    def can_export(self) -> bool:
        return self.perms.can(f"{RESOURCE}.export")

    def can_import(self) -> bool:
        return self.perms.can(f"{RESOURCE}.create")

    def xc(self, target_member_club_id: str | None = None) -> ExchangeContext:
        return ExchangeContext(
            self.session,
            self.ctx,
            self.perms,
            self.storage,
            self.t,
            self.settings.max_upload_mb,
            target_member_club_id,
        )

    # ---- vocabulary ---------------------------------------------------------------------

    def all_handlers(self) -> list[tuple[str, FieldHandler]]:
        found = [
            (module, h)
            for module, h in registry.extensions(EXTENSION_POINT)
            if isinstance(h, FieldHandler)
        ]
        return sorted(found, key=lambda mh: mh[1].order)

    def handlers(self) -> list[FieldHandler]:
        """Handlers of modules enabled for this club and role."""
        return [h for m, h in self.all_handlers() if self.access.is_enabled(m, self.ctx.actor.role)]

    def columns(self) -> list[ReportColumn]:
        """Columns this user may export (they can read them)."""
        return self.share.shareable_columns()

    def column_groups(self) -> list[ColumnGroup]:
        label = {r.key: r.label_key for r in resources.all()}
        cols = self.columns()
        first: dict[str, int] = {}
        for c in cols:
            first.setdefault(c.resource, c.order)
        cols.sort(key=lambda c: (first[c.resource], c.resource, c.order))
        return [
            ColumnGroup(label.get(res, res), list(items))
            for res, items in groupby(cols, key=lambda c: c.resource)
        ]

    def importable_keys(self) -> set[str]:
        return {c for h in self.handlers() for c in h.columns}

    def file_categories(self) -> list[FileCategory]:
        out: list[FileCategory] = []
        for h in self.handlers():
            for cat in h.file_categories:
                if self.perms.can_read(cat.resource) and cat not in out:
                    out.append(cat)
        return out

    def sensitive(self, columns: Iterable[str], categories: Iterable[str]) -> bool:
        """Encryption is mandatory for personal documents, medical / insurance data, scans."""
        cols = set(columns)
        if any(h.sensitive and h.columns & cols for h in self.handlers()):
            return True
        cats = {c.key: c for c in self.file_categories()}
        return any(cats[k].sensitive for k in categories if k in cats)

    # ---- athletes -----------------------------------------------------------------------

    def visible_query(self, *, q: str = "", club: str = "", discipline: str = "") -> Any:
        stmt = scoped(
            select(Athlete).where(
                Athlete.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None)
            ),
            self.ctx,
        )
        if q:
            stmt = stmt.where(search(q))
        if club:
            stmt = stmt.where(in_clubs([club]))
        if discipline:
            stmt = stmt.where(has_disciplines([discipline]))
        return stmt.order_by(Athlete.sort_name, Athlete.id)

    def visible_athletes(self, **filters: str) -> list[Athlete]:
        return list(self.session.scalars(self.visible_query(**filters)).unique())

    def member_clubs(self) -> Sequence[MemberClub]:
        return MemberClubService(self.session, self.ctx).visible()

    def target_clubs(self) -> list[MemberClub]:
        """Clubs new athletes may be filed under: all for admins, own for coaches."""
        svc = MemberClubService(self.session, self.ctx)
        clubs = list(svc.list(active_only=True))
        if self.ctx.actor.is_admin:
            return clubs
        mine = svc.coach_clubs(self.ctx.actor.user_id)
        return [c for c in clubs if c.id in mine]

    # ---- presets ------------------------------------------------------------------------

    def presets(self) -> list[ExportPreset]:
        return list(
            self.session.scalars(
                select(ExportPreset)
                .where(
                    ExportPreset.club_id == self.ctx.club_id,
                    ExportPreset.user_id == self.ctx.actor.user_id,
                    ExportPreset.deleted_at.is_(None),
                )
                .order_by(ExportPreset.name)
            )
        )

    def save_preset(
        self, name: str, columns: Iterable[str], categories: Iterable[str]
    ) -> ExportPreset:
        if not self.can_export():
            raise PermissionDenied(f"{RESOURCE}.export")
        name = " ".join(name.split())[:80]
        if not name:
            raise ValidationFailed({"preset_name": "exchange.error.preset_name"})
        allowed = {c.key for c in self.columns()}
        cats = {c.key for c in self.file_categories()}
        existing = next((p for p in self.presets() if p.name == name), None)
        preset = existing or ExportPreset(
            club_id=self.ctx.club_id, user_id=self.ctx.actor.user_id, name=name
        )
        preset.columns = [c for c in columns if c in allowed]
        preset.file_categories = [c for c in categories if c in cats]
        if existing is None:
            self.session.add(preset)
        self.session.commit()
        return preset

    def remove_preset(self, preset_id: str) -> None:
        """A personal setting of the user: they may remove their own presets (soft)."""
        preset = next((p for p in self.presets() if p.id == preset_id), None)
        if preset is None:
            raise NotFound(preset_id)
        preset.deleted_at = utcnow()
        self.session.commit()

    # ---- export -------------------------------------------------------------------------

    def export(
        self,
        athlete_ids: Iterable[str],
        columns: Iterable[str],
        categories: Iterable[str],
        passphrase: str | None,
    ) -> tuple[str, bytes, int]:
        """Build the package; returns (file name, bytes, athlete count)."""
        if not self.can_export():
            raise PermissionDenied(f"{RESOURCE}.export")
        allowed = {c.key: c for c in self.columns()}
        cats = {c.key: c for c in self.file_categories()}
        cols = [allowed[k] for k in dict.fromkeys(columns) if k in allowed]
        chosen_cats = {k for k in categories if k in cats}
        errors: dict[str, str] = {}
        wanted = set(athlete_ids)
        athletes = [a for a in self.visible_athletes() if a.id in wanted]
        if not athletes:
            errors["athletes"] = "exchange.error.no_athletes"
        if not cols and not chosen_cats:
            errors["columns"] = "exchange.error.no_fields"
        passphrase = passphrase or None
        if passphrase is not None and len(passphrase) < pkg.MIN_PASSPHRASE:
            errors["passphrase"] = "exchange.error.passphrase_short"  # noqa: S105 (i18n key)
        elif passphrase is None and self.sensitive([c.key for c in cols], chosen_cats):
            errors["passphrase"] = "exchange.error.passphrase_required"  # noqa: S105 (i18n key)
        if errors:
            raise ValidationFailed(errors)

        col_keys = {c.key for c in cols}
        rc = RunContext(self.session, self.ctx, self.t, self.today, perms=self.perms)
        for prep in self.share._prepares():
            rc.data.update(prep(self.session, self.ctx, athletes))
        xc = self.xc()
        handlers = [
            h
            for h in self.handlers()
            if self.perms.can_read(h.resource)
            and (
                h.creates_athlete
                or h.columns & col_keys
                or {c.key for c in h.file_categories} & chosen_cats
            )
        ]
        records: list[dict[str, Any]] = []
        files: dict[str, bytes] = {}
        for a in athletes:
            entry: dict[str, Any] = {
                "source_id": a.id,
                "values": {c.key: format_value(_plain(c.value(a, rc)), self.t) for c in cols},
                "data": {},
                "files": {},
            }
            for h in handlers:
                exported = h.export(xc, a, col_keys, chosen_cats)
                if exported is None:
                    continue
                if exported.data:
                    entry["data"][h.key] = exported.data
                for cat, blob in exported.files.items():
                    ext = "pdf" if sniff(blob) == "application/pdf" else "jpg"
                    name = f"files/{len(files) + 1:05d}.{ext}"
                    files[name] = blob
                    entry["files"].setdefault(h.key, {})[cat] = name
            records.append(entry)

        inst = installation(self.session)
        club = self.session.get(Club, self.ctx.club_id)
        now = utcnow()
        manifest = {
            "app_version": APP_VERSION,
            "created_at": now.isoformat(timespec="seconds"),
            "source_installation": {"id": inst.id, "name": club.name if club else ""},
            "exporter": self.ctx.actor.display_name,
            "columns": [{"key": c.key, "label": self.t.gettext(c.label_key)} for c in cols],
            "file_categories": sorted(chosen_cats),
            "counts": {"athletes": len(records), "files": len(files)},
        }
        data = pkg.build(manifest, records, files, passphrase)
        record(
            self.session,
            "export",
            "exchange",
            None,
            summary=(
                f"athletes={len(records)} files={len(files)} "
                f"encrypted={'yes' if passphrase else 'no'} "
                f"fields={','.join(sorted(col_keys))} files_of={','.join(sorted(chosen_cats))}"
            )[:300],
        )
        count_export(self.session, len(records))
        self.session.commit()
        slug = (club.slug if club else "club") or "club"
        return f"scm-exchange-{slug}-{now:%Y%m%d-%H%M}.gce", data, len(records)

    # ---- upload (parked package) --------------------------------------------------------

    def _pending_dir(self) -> Path:
        path = self.settings.data_dir / "exchange" / "pending"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _fernet(self, token: str) -> Fernet:
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"scm-exchange-upload:" + token.encode(),
        ).derive(self.settings.resolved_secret_key().encode())
        return Fernet(base64.urlsafe_b64encode(key))

    def cleanup(self) -> None:
        now = utcnow()
        for row in self.session.scalars(
            select(PendingUpload).where(PendingUpload.expires_at < now)
        ):
            with contextlib.suppress(OSError):
                (self._pending_dir() / row.id).unlink(missing_ok=True)
            self.session.delete(row)
        self.session.flush()

    def upload(
        self, data: bytes, file_name: str, passphrase: str | None
    ) -> tuple[str, pkg.Package]:
        if not self.can_import():
            raise PermissionDenied(f"{RESOURCE}.create")
        if len(data) > self.xsettings.max_package_mb * 1024 * 1024:
            raise pkg.PackageError("exchange.error.too_large")
        package = pkg.read(data, passphrase or None, max_total_bytes=self._max_unpacked())
        self.cleanup()
        token = secrets.token_urlsafe(32)
        row_id = hashlib.sha256(token.encode()).hexdigest()
        plain = pkg.build(
            {k: v for k, v in package.manifest.items() if k not in ("entries", "encrypted")},
            package.athletes,
            package.files,
            None,
        )
        (self._pending_dir() / row_id).write_bytes(self._fernet(token).encrypt(plain))
        self.session.add(
            PendingUpload(
                id=row_id,
                club_id=self.ctx.club_id,
                user_id=self.ctx.actor.user_id,
                file_name=Path(file_name or "package.gce").name[:200],
                size=len(data),
                encrypted=pkg.is_encrypted(data),
                expires_at=utcnow() + timedelta(minutes=PENDING_MINUTES),
            )
        )
        self.session.commit()
        return token, package

    def load(self, token: str) -> tuple[PendingUpload, pkg.Package]:
        row = self.session.get(PendingUpload, hashlib.sha256(token.encode()).hexdigest())
        if (
            row is None
            or row.club_id != self.ctx.club_id
            or row.user_id != self.ctx.actor.user_id
            or _aware(row.expires_at) < utcnow()
        ):
            raise pkg.PackageError("exchange.error.upload_expired")
        try:
            plain = self._fernet(token).decrypt((self._pending_dir() / row.id).read_bytes())
        except (OSError, InvalidToken) as e:
            raise pkg.PackageError("exchange.error.upload_expired") from e
        # The file is this installation's own copy of a package ``upload`` accepted (the
        # token authenticates it), so the same bound holds. A bound by the size of the
        # copy would refuse honest packages: the athletes' data is text and packs to a
        # tenth of its size and less.
        return row, pkg.read(plain, None, max_total_bytes=self._max_unpacked())

    def _max_unpacked(self) -> int:
        """How much a package may hold once unpacked: four times the largest upload."""
        return self.xsettings.max_package_mb * 1024 * 1024 * 4

    # ---- preview ------------------------------------------------------------------------

    def _match(
        self, source_install: str, entry: Mapping[str, Any], visible: _Visible
    ) -> tuple[Athlete | None, str | None]:
        link = self.session.scalar(
            select(ExchangeLink).where(
                ExchangeLink.club_id == self.ctx.club_id,
                ExchangeLink.source_installation_id == source_install,
                ExchangeLink.source_athlete_id == str(entry.get("source_id")),
                ExchangeLink.deleted_at.is_(None),
            )
        )
        if link is not None and link.athlete_id in visible.by_id:
            return visible.by_id[link.athlete_id], "link"
        same = visible.named(entry)
        return (same, "name") if same is not None else (None, None)

    def linked(self, source_install: str) -> dict[str, str]:
        """{id of an athlete at the source: id of the athlete imported from it here}."""
        stmt = select(ExchangeLink.source_athlete_id, ExchangeLink.athlete_id).where(
            ExchangeLink.club_id == self.ctx.club_id,
            ExchangeLink.source_installation_id == source_install,
            ExchangeLink.deleted_at.is_(None),
        )
        return {src: athlete for src, athlete in self.session.execute(stmt)}

    def _check_confirmed(
        self,
        source: str,
        entries: Iterable[Mapping[str, Any]],
        actions: Mapping[str, str],
        progress: _Progress,
        visible: _Visible,
        confirmed: Iterable[str] | bool,
    ) -> None:
        """Before anything is written: every chosen row that looks like somebody else has
        the token of the warning the person was shown (True: an API call confirms all).

        Another request may be importing the same package meanwhile: its athletes are no
        reason to refuse. So after a refusal the package is asked how far it is, and when
        that is news, the rows are looked at again (``_Gone``: that import is finished)."""
        if confirmed is True:
            return
        tokens = set() if confirmed is False else set(confirmed)
        while not self._all_confirmed(source, entries, actions, progress.done, visible, tokens):
            looked_at = dict(progress.done)
            if self._stored(progress) == looked_at:
                raise ValidationFailed({CONFIRM: "exchange.error.duplicates"})

    def _all_confirmed(
        self,
        source: str,
        entries: Iterable[Mapping[str, Any]],
        actions: Mapping[str, str],
        done: Mapping[str, str],
        visible: _Visible,
        tokens: set[str],
    ) -> bool:
        like = _Resemblance(self, self.xc(), source, done, visible)
        for entry in entries:
            match, _how = self._match(source, entry, visible)
            row = like.of(entry, match)
            action = actions.get(_src(entry), "skip")
            asks = bool(row.found or row.rows) or (match is not None and action == "create")
            if action in ("create", "update") and row.token and asks and row.token not in tokens:
                return False
        return True

    def preview(self, token: str) -> Preview:
        if not self.can_import():
            raise PermissionDenied(f"{RESOURCE}.create")
        upload, package = self.load(token)
        manifest = package.manifest
        source = str(manifest.get("source_installation", {}).get("id") or "")
        visible = _Visible.of(self.visible_athletes())
        enabled = {h.key: h for h in self.handlers()}
        all_handlers = {h.key: h for _, h in self.all_handlers()}
        xc = self.xc()
        before = _done(upload)
        like = _Resemblance(self, xc, source, before, visible)
        rows: list[RowPreview] = []
        present: set[str] = set()
        for entry in package.athletes:
            core = entry.get("data", {}).get("athletes.core", {})
            name = " ".join(
                str(core.get(k) or "") for k in ("last_name", "first_name", "patronymic")
            ).strip()
            birth = str(core.get("birth_date") or "")
            match, how = self._match(source, entry, visible)
            row = RowPreview(
                source_id=str(entry.get("source_id") or ""),
                name=name or "—",
                birth_date=_fmt_date(birth),
                status="duplicate" if match else "new",
                match_id=match.id if match else None,
                match_name=match.full_name if match else None,
                matched_by=how,
            )
            row.done = before.get(row.source_id)
            if not match and _nameless(entry):
                row.status, row.error = "error", "exchange.error.identity_missing"
            for key, data in (entry.get("data") or {}).items():
                present.add(key)
                h = enabled.get(key)
                if h is None:
                    reason = "module_disabled"
                    row.handlers.append(
                        HandlerState(all_handlers[key], reason)
                        if key in all_handlers
                        else HandlerState(_unknown(key), reason)
                    )
                    continue
                if not h.writable(xc, match is None):
                    row.handlers.append(HandlerState(h, "no_permission"))
                    continue
                row.handlers.append(HandlerState(h, "ok", h.preview(xc, match, data)))
            alike = like.of(entry, match)
            row.duplicates, row.same_rows = alike.found, alike.rows
            row.create_duplicates, row.create_same_rows = alike.create_found, alike.create_rows
            row.confirm_token = alike.token
            row.handlers.sort(key=lambda hs: hs.handler.order)
            importable = self.importable_keys()
            labels = {c["key"]: c.get("label") or c["key"] for c in manifest.get("columns", [])}
            row.reference = [
                (labels.get(k, k), v)
                for k, v in (entry.get("values") or {}).items()
                if k not in importable and v
            ]
            rows.append(row)
        labels = {c["key"]: c.get("label") or c["key"] for c in manifest.get("columns", [])}
        importable = self.importable_keys()
        importable_columns = [(k, lbl) for k, lbl in labels.items() if k in importable]
        if any(e.get("files") for e in package.athletes):
            importable_columns.append(("files", self.t.gettext("exchange.import.files_column")))
        skipped = [
            (
                self.t.gettext(all_handlers[k].label_key) if k in all_handlers else k,
                "exchange.import.module_disabled",
            )
            for k in sorted(present)
            if k not in enabled
        ]
        return Preview(token, upload, manifest, rows, importable_columns, skipped)

    # ---- commit -------------------------------------------------------------------------

    def commit(
        self,
        token: str,
        actions: Mapping[str, str],
        columns: Iterable[str],
        target_member_club_id: str | None,
        confirmed: Iterable[str] | bool = False,
    ) -> dict[str, int]:
        """Import the chosen rows of the parked package; returns the counts.

        ``confirmed``: the ``confirm_token`` of the rows whose warning about a possible
        duplicate the person was shown (True: of every row). A chosen row that looks like
        somebody else without it refuses the import before anything is written.

        The counts describe the package, not the request. An import that stopped half
        way (``ImportStopped``) leaves the package parked with a note of the rows it
        stored; a second attempt with the same token leaves those rows alone, whatever
        ``actions`` says about them, and counts each under the outcome it had. So every
        row is counted once, nothing is imported twice, and the import record, written
        (or completed) at the end, is the record of the whole import of the package.

        The same holds for two requests that import the same package at the same moment
        (a second click; the request sent again while the first still runs): each row's
        block holds the write lock and asks the package itself whether the row is
        stored, so each row is stored by one of them; one of them records the import,
        and both answer with the counts of the package."""
        if not self.can_import():
            raise PermissionDenied(f"{RESOURCE}.create")
        upload, package = self.load(token)
        before = _done(upload)
        targets = {c.id for c in self.target_clubs()}
        creates = any(
            actions.get(_src(e)) == "create" for e in package.athletes if _src(e) not in before
        )
        if creates and target_member_club_id not in targets:
            raise ValidationFailed({"target_member_club_id": "exchange.error.target_club"})
        cols = set(columns)
        with_files = "files" in cols
        manifest = package.manifest
        source = str(manifest.get("source_installation", {}).get("id") or "")
        visible = _Visible.of(self.visible_athletes())
        enabled = [h for h in self.handlers()]
        # Files a row writes go with the row when it is rolled back.
        xc = replace(self.xc(target_member_club_id), storage=RowStorage(self.storage, self.session))
        # What the end needs to know about the upload, read before any row can fail: a
        # rollback expires ``upload``, and a session beyond use could not read it again.
        progress = _Progress(upload.id, dict(before))
        about = {
            "source_installation_id": source[:26],
            "source_name": str(manifest.get("source_installation", {}).get("name") or "")[:200],
            "exporter_name": str(manifest.get("exporter") or "")[:200] or None,
            "file_name": upload.file_name,
            "encrypted": upload.encrypted,
        }
        rows: list[tuple[str, str]] = []  # (id in the package, outcome), as this request saw it
        turns = _Turns(
            self.xsettings.import_yield_every_seconds, self.xsettings.import_yield_seconds
        )
        try:
            self._check_confirmed(source, package.athletes, actions, progress, visible, confirmed)
            for entry in package.athletes:
                src = _src(entry)
                if src in progress.done:  # stored by another attempt: left alone
                    rows.append((src, progress.done[src]))
                    continue
                action = actions.get(src, "skip")
                if action not in ACTIONS or action == "skip":
                    rows.append((src, "skipped"))
                    continue
                row = (xc, entry, package, enabled, cols, with_files, source)
                try:
                    rows.append((src, self._import_row(*row, action, visible, progress)))
                except _SessionUnusable:
                    rows.append((src, "errors"))  # the row that met it
                    raise
                turns.give()  # the row is committed or given up: no transaction is open
            return self._finish(progress, about, rows)
        except _SessionUnusable as stop:
            counts = _tally(rows, progress.done)
            finished = self._record_stopped(progress, about, counts)
            if finished is not None:  # by another request, meanwhile: nothing stopped
                return finished
            raise ImportStopped(counts, dict(progress.done)) from stop.__cause__
        except _Gone as gone:
            # Another request went through the same package at the same time and has
            # finished the import: its record says how the whole of it went.
            rec = self._record_of(self.session, progress.upload_id)
            if rec is None:  # nobody finished it: the package's hour ran out
                raise pkg.PackageError("exchange.error.upload_expired") from gone
            return dict(rec.counts)

    def _finish(
        self, progress: _Progress, about: Mapping[str, Any], rows: list[tuple[str, str]]
    ) -> dict[str, int]:
        """The upload is used up and the import is recorded, in one transaction; returns
        the counts of the package. The first statement takes the write lock and takes
        the package away, so of two requests that come here with the same package one
        records the import and the other finds it recorded."""
        path = self._pending_dir() / progress.upload_id

        def remove() -> None:  # the file goes once that is committed
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

        try:
            taken = self.session.execute(
                delete(PendingUpload)
                .where(PendingUpload.id == progress.upload_id)
                .returning(PendingUpload.done)
            ).first()
            rec = self._record_of(self.session, progress.upload_id)
            if taken is None and rec is not None:
                counts = dict(rec.counts)  # another request has finished this import
            else:
                if taken is not None:
                    progress.done = _noted(taken[0])
                counts = _tally(rows, progress.done)
                self._record(self.session, rec, progress, about, counts)
                after_commit(self.session, remove)
            self.session.commit()
            return counts
        except SESSION_ERRORS as e:
            log.error(
                "Exchange import: the import could not be recorded", exc_info=_without_values(e)
            )
            self._give_up()
            raise _SessionUnusable() from e

    def _give_up(self) -> bool:
        """Roll the session back: the transaction ends and the write lock is free. True
        when that worked. When even the rollback fails, the connection is dropped, so
        that it does not go on holding the lock against the record of the import (and
        the session gets a new one when it is used again). The objects the session held
        are detached then: the caller answers without them."""
        try:
            self.session.rollback()
            return True
        except Exception:
            log.exception("Exchange import: the session cannot be rolled back")
            with contextlib.suppress(Exception):
                self.session.invalidate()
            return False

    def _record_of(self, session: Session, upload_id: str) -> ImportRecord | None:
        """The import record of the package, when an attempt at it has written one."""
        return session.scalar(
            select(ImportRecord).where(
                ImportRecord.club_id == self.ctx.club_id, ImportRecord.upload_id == upload_id
            )
        )

    def _record(
        self,
        session: Session,
        rec: ImportRecord | None,
        progress: _Progress,
        about: Mapping[str, Any],
        counts: dict[str, int],
        *,
        stopped: bool = False,
    ) -> None:
        """The import in the list of imports and in the audit log; the caller commits.
        One record per package (``rec``: the one an earlier attempt wrote): an attempt
        that stopped wrote it with the counts so far, the attempt that follows completes
        it. The audit log gets an entry per attempt."""
        if rec is None:
            rec = ImportRecord(club_id=self.ctx.club_id, upload_id=progress.upload_id, **about)
            session.add(rec)
        rec.counts = dict(counts)
        summary = " ".join(f"{k}={v}" for k, v in counts.items())
        record(
            session, "import", "exchange", None, summary=summary + (" stopped" if stopped else "")
        )

    def _record_stopped(
        self, progress: _Progress, about: Mapping[str, Any], counts: dict[str, int]
    ) -> dict[str, int] | None:
        """An import that stopped half way is recorded too, with what it did import: in
        a session of its own, the import's session may be beyond use.

        Returns the counts of the package instead, and writes nothing, when another
        request has finished the same import meanwhile: then the record is there, it
        describes the whole import, and nothing is left to go on with."""
        try:
            with Session(self.session.get_bind()) as fresh:
                bind_actor(fresh, actor_for(self.session))
                with savepoint(fresh):  # the write lock first: nobody finishes it under this
                    rec = self._record_of(fresh, progress.upload_id)
                    parked = fresh.scalar(
                        select(PendingUpload.id).where(PendingUpload.id == progress.upload_id)
                    )
                    if parked is None and rec is not None:
                        return dict(rec.counts)
                    self._record(fresh, rec, progress, about, counts, stopped=True)
                fresh.commit()
        except Exception:
            log.exception("Exchange import: the stopped import could not be recorded")
        return None

    def _import_row(
        self,
        xc: ExchangeContext,
        entry: Mapping[str, Any],
        package: pkg.Package,
        handlers: list[FieldHandler],
        cols: set[str],
        with_files: bool,
        source: str,
        action: str,
        visible: _Visible,
        progress: _Progress,
    ) -> str:
        """One row, committed on its own; returns the count it goes under. On purpose:
        the import holds the write lock of the database for one row at a time (from the
        start of the row's block, the files it re-encodes included, to its commit), and
        what follows a commit (events to subscribers, removing replaced files) happens
        when the row is really stored. Letting the lock go between two rows is not yet a
        turn for the others, the next row takes it at once: that is what ``_Turns`` in
        ``commit`` is for. A row that is stored is noted on the parked package in the
        same transaction: both are committed, or neither.

        A row that raises gives up what it wrote (its savepoint; the files it stored go
        with it), is logged with the traceback and counts as an error; the import goes
        on with the next row. When it is the database or the session that failed
        (``SESSION_ERRORS``: also what the row after a broken one meets when the session
        is left waiting for a rollback; or the rollback itself raises), the import
        stops, with the row counted as an error."""
        try:
            athlete = None
            if action == "update":
                athlete, _how = self._match(source, entry, visible)
                if athlete is None:
                    return "errors"
            outcome = self._apply_row(
                xc, entry, package, handlers, cols, with_files, athlete, source, progress
            )
            # ``progress.done`` is what the package said under the write lock, which is
            # still held: the note is added to that, not to what this request knew.
            src = _src(entry)
            stored = None
            if outcome in DONE and src and src not in progress.done:
                stored = {**progress.done, src: outcome}
                self.session.execute(
                    update(PendingUpload)
                    .where(PendingUpload.id == progress.upload_id)
                    .values(done=stored)
                )
            self.session.commit()
            if stored is not None:
                progress.done = stored
            return outcome
        except _Gone:
            self._give_up()
            raise
        except Exception as e:
            log.error(
                "Exchange import: the row %s failed",
                _row_id(entry),  # the id in the package: no name, no value
                exc_info=_without_values(e),
            )
            # Ends the row's transaction, so the lock is free again.
            if not self._give_up() or isinstance(e, SESSION_ERRORS):
                raise _SessionUnusable() from e
            return "errors"

    def _apply_row(
        self,
        xc: ExchangeContext,
        entry: Mapping[str, Any],
        package: pkg.Package,
        handlers: list[FieldHandler],
        cols: set[str],
        with_files: bool,
        athlete: Athlete | None,
        source: str,
        progress: _Progress,
    ) -> str:
        data = entry.get("data") or {}
        file_refs = entry.get("files") or {}
        created = athlete is None
        outcomes: list[str] = []
        # The row in a savepoint: a row the athlete-creating handler refuses gives up its
        # own writes (``nested.rollback()``), an exception rolls them back and goes on to
        # ``_import_row``, which commits the row or counts the error. Every other handler
        # (and that one on an athlete who is there) has a savepoint of its own inside it
        # (``_apply_handler``): its writes are kept or given up whole.
        with savepoint(self.session) as nested:
            # The block holds the write lock from here to the row's commit. The same
            # package may be on its way in another request (a second click; the request
            # sent again while the first still runs): what the package itself says now,
            # not what this request read at its start, tells whether the row is stored.
            stored = self._stored(progress).get(_src(entry))
            if stored is not None:
                return stored
            for h in handlers:
                if h.key not in data and h.key not in file_refs:
                    continue
                if not h.writable(xc, created and h.creates_athlete):
                    continue
                if athlete is None and not h.creates_athlete:
                    continue  # nothing to attach to (create was proposed or failed)
                blobs = {
                    cat: package.files[name]
                    for cat, name in (file_refs.get(h.key) or {}).items()
                    if with_files and name in package.files
                }
                # A new athlete gets all imported columns the handler offers.
                use_cols = set(h.columns) if created else cols & h.columns
                if not use_cols and not blobs and not (created and h.creates_athlete):
                    continue
                if h.creates_athlete and created:
                    result = h.apply(xc, athlete, data.get(h.key) or {}, blobs, use_cols)
                    if result.outcome == "applied" and result.athlete_id:
                        athlete = self.session.get(Athlete, result.athlete_id)
                    elif result.outcome == "proposed":
                        return "proposed"  # leaving the block keeps the proposal
                    else:
                        nested.rollback()
                        return "errors"
                    outcomes.append(result.outcome)
                    continue
                outcomes.append(
                    self._apply_handler(
                        xc, h, entry, athlete, data.get(h.key) or {}, blobs, use_cols
                    )
                )
            if athlete is not None and (created or any(o == "applied" for o in outcomes)):
                self._link(source, str(entry.get("source_id") or ""), athlete.id)
        if created:
            return "created" if athlete is not None else "errors"
        if "applied" in outcomes:
            return "updated"
        if "proposed" in outcomes:
            return "proposed"
        if "error" in outcomes:
            return "errors"
        return "skipped"

    def _apply_handler(
        self,
        xc: ExchangeContext,
        h: FieldHandler,
        entry: Mapping[str, Any],
        athlete: Athlete | None,
        data: Mapping[str, Any],
        blobs: Mapping[str, bytes],
        use_cols: set[str],
    ) -> str:
        """One handler on an athlete: every handler except the athlete-creating one on a
        new athlete (that one is ``_apply_row``'s own), so also the other handlers on an
        athlete the row has just created. It runs in a savepoint of its own, so its
        writes are kept or given up whole. A handler that answers "error" gives up what
        it wrote; one that raises too (logged by the exception's type and the frames of
        its traceback, never its text: that may quote a value), and the row goes on with
        the next handler. The files it stored go with its savepoint (``RowStorage``). A
        failure of the database or the session is not the handler's: it goes on to
        ``_import_row``, which stops the import."""
        try:
            with savepoint(self.session) as own:
                result = h.apply(xc, athlete, data, blobs, use_cols)
                if result.outcome == "error":
                    own.rollback()
                return result.outcome
        except SESSION_ERRORS:
            raise
        except Exception as e:
            log.error(
                "Exchange import: the fields %s of the row %s failed: %s\n%s",
                h.key,
                _row_id(entry),  # the id in the package: no name, no value
                type(e).__name__,
                "".join(traceback.format_tb(e.__traceback__)).rstrip(),
            )
            return "error"

    def _stored(self, progress: _Progress) -> dict[str, str]:
        """The rows of the parked package that are stored, read from the database now
        (a column, not the object the request loaded at its start)."""
        noted = self.session.execute(
            select(PendingUpload.done).where(PendingUpload.id == progress.upload_id)
        ).first()
        if noted is None:
            raise _Gone()
        progress.done = _noted(noted[0])
        return progress.done

    def _link(self, source: str, source_id: str, athlete_id: str) -> None:
        if not source or not source_id:
            return
        link = self.session.scalar(
            select(ExchangeLink).where(
                ExchangeLink.club_id == self.ctx.club_id,
                ExchangeLink.source_installation_id == source,
                ExchangeLink.source_athlete_id == source_id,
            )
        )
        if link is None:
            self.session.add(
                ExchangeLink(
                    club_id=self.ctx.club_id,
                    source_installation_id=source[:26],
                    source_athlete_id=source_id[:26],
                    athlete_id=athlete_id,
                )
            )
        else:
            link.athlete_id = athlete_id
            link.deleted_at = None
            link.imported_at = utcnow()
        self.session.flush()

    # ---- admin --------------------------------------------------------------------------

    def history(self, limit: int = 50) -> list[ImportRecord]:
        return list(
            self.session.scalars(
                select(ImportRecord)
                .where(ImportRecord.club_id == self.ctx.club_id)
                .order_by(ImportRecord.created_at.desc())
                .limit(limit)
            )
        )


def _src(entry: Mapping[str, Any]) -> str:
    """The id of a row in its package."""
    return str(entry.get("source_id") or "")


def _nameless(entry: Mapping[str, Any]) -> bool:
    """The package does not say who the row is: it cannot make a new athlete."""
    core = (entry.get("data") or {}).get("athletes.core") or {}
    return not (core.get("last_name") and core.get("first_name") and core.get("birth_date"))


def _noted(done: Any) -> dict[str, str]:
    """``PendingUpload.done`` as read: {id of the row in the package: outcome}."""
    noted = done if isinstance(done, dict) else {}
    return {str(src): str(outcome) for src, outcome in noted.items() if outcome in DONE}


def _done(upload: PendingUpload) -> dict[str, str]:
    """The rows of the parked package that an earlier attempt at importing it stored."""
    return _noted(upload.done)


def _tally(rows: Iterable[tuple[str, str]], done: Mapping[str, str]) -> dict[str, int]:
    """The counts of a package: each row once, a stored row under the outcome it was
    stored with (whoever stored it), any other under what became of it in this request."""
    counts = {"created": 0, "updated": 0, "proposed": 0, "skipped": 0, "errors": 0}
    for src, outcome in rows:
        counts[done.get(src, outcome) if src else outcome] += 1
    return counts


def _plain(value: Any) -> Any:
    """Report chips / links -> their text."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if hasattr(value, "label") and not isinstance(value, str | bool | int | float):
        return str(value)
    return value


def _dup_key(last: Any, first: Any, birth: Any) -> tuple[str, str, str]:
    return (norm(str(last or "")), norm(str(first or "")), str(birth or ""))


def _fmt_date(value: str) -> str:
    try:
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    except ValueError:
        return value


def _unknown(key: str) -> FieldHandler:
    """Placeholder for a handler that is not installed here at all."""

    def none(*_a: Any, **_k: Any) -> Any:
        return None

    return FieldHandler(key, "", key, "", frozenset(), none, none, none, none)
