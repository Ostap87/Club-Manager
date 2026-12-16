"""Exchange packages between installations: export, upload, preview, commit.

Export: the user picks athletes they can see, fields from the sharing vocabulary that they
can read, and file categories they can read. Values go into the package twice: formatted
reference values for every selected column, and raw values from the module handlers
(``exchange.field_handler``) that can be imported.

Import: the uploaded package is validated (``package.read``) and parked server-side
under a token for preview. Commit applies the chosen rows through the module handlers,
so RBAC and the propose flow are exactly those of the regular forms.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import groupby
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import savepoint, utcnow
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
from app.modules.athletes.domain import fold
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.queries import has_disciplines, in_clubs, scoped, search
from app.modules.athletes.service import MemberClubService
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

RESOURCE = "exchange"
APP_VERSION = "1.0"
PENDING_MINUTES = 60
ACTIONS = ("create", "update", "skip")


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

    @property
    def default_action(self) -> str:
        return {"new": "create", "duplicate": "update"}.get(self.status, "skip")


@dataclass
class Preview:
    token: str
    upload: PendingUpload
    manifest: dict[str, Any]
    rows: list[RowPreview]
    importable_columns: list[tuple[str, str]]  # (column key, label) that handlers can write
    skipped_handlers: list[tuple[str, str]]  # (label, reason) for the whole package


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
        self.today = today or date.today()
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
        rc = RunContext(self.session, self.ctx, self.t, self.today)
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
        now = datetime.now(UTC)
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

    def discard(self, row: PendingUpload) -> None:
        with contextlib.suppress(OSError):
            (self._pending_dir() / row.id).unlink(missing_ok=True)
        self.session.execute(delete(PendingUpload).where(PendingUpload.id == row.id))

    # ---- preview ------------------------------------------------------------------------

    def _match(
        self, source_install: str, entry: Mapping[str, Any], visible: Mapping[str, Athlete]
    ) -> tuple[Athlete | None, str | None]:
        link = self.session.scalar(
            select(ExchangeLink).where(
                ExchangeLink.club_id == self.ctx.club_id,
                ExchangeLink.source_installation_id == source_install,
                ExchangeLink.source_athlete_id == str(entry.get("source_id")),
                ExchangeLink.deleted_at.is_(None),
            )
        )
        if link is not None and link.athlete_id in visible:
            return visible[link.athlete_id], "link"
        core = entry.get("data", {}).get("athletes.core", {})
        key = _dup_key(core.get("last_name"), core.get("first_name"), core.get("birth_date"))
        if key[0] and key[2]:
            for a in visible.values():
                if _dup_key(a.last_name, a.first_name, a.birth_date.isoformat()) == key:
                    return a, "name"
        return None, None

    def preview(self, token: str) -> Preview:
        if not self.can_import():
            raise PermissionDenied(f"{RESOURCE}.create")
        upload, package = self.load(token)
        manifest = package.manifest
        source = str(manifest.get("source_installation", {}).get("id") or "")
        visible = {a.id: a for a in self.visible_athletes()}
        enabled = {h.key: h for h in self.handlers()}
        all_handlers = {h.key: h for _, h in self.all_handlers()}
        xc = self.xc()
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
            if not match and not (core.get("last_name") and core.get("first_name") and birth):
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
    ) -> dict[str, int]:
        if not self.can_import():
            raise PermissionDenied(f"{RESOURCE}.create")
        upload, package = self.load(token)
        targets = {c.id for c in self.target_clubs()}
        creates = any(actions.get(str(e.get("source_id"))) == "create" for e in package.athletes)
        if creates and target_member_club_id not in targets:
            raise ValidationFailed({"target_member_club_id": "exchange.error.target_club"})
        cols = set(columns)
        with_files = "files" in cols
        source = str(package.manifest.get("source_installation", {}).get("id") or "")
        visible = {a.id: a for a in self.visible_athletes()}
        enabled = [h for h in self.handlers()]
        xc = self.xc(target_member_club_id)
        counts = {"created": 0, "updated": 0, "proposed": 0, "skipped": 0, "errors": 0}
        for entry in package.athletes:
            src = str(entry.get("source_id") or "")
            action = actions.get(src, "skip")
            if action not in ACTIONS or action == "skip":
                counts["skipped"] += 1
                continue
            match, _how = self._match(source, entry, visible)
            if action == "update" and match is None:
                counts["errors"] += 1
                continue
            outcome = self._apply_row(
                xc,
                entry,
                package,
                enabled,
                cols,
                with_files,
                None if action == "create" else match,
                source,
            )
            counts[outcome] += 1
        self.discard(upload)
        manifest = package.manifest
        self.session.add(
            ImportRecord(
                club_id=self.ctx.club_id,
                source_installation_id=source[:26],
                source_name=str(manifest.get("source_installation", {}).get("name") or "")[:200],
                exporter_name=str(manifest.get("exporter") or "")[:200] or None,
                file_name=upload.file_name,
                encrypted=upload.encrypted,
                counts=counts,
            )
        )
        record(
            self.session,
            "import",
            "exchange",
            None,
            summary=" ".join(f"{k}={v}" for k, v in counts.items()),
        )
        self.session.commit()
        return counts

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
    ) -> str:
        data = entry.get("data") or {}
        file_refs = entry.get("files") or {}
        created = athlete is None
        outcomes: list[str] = []
        # The row in a savepoint of the import's transaction: a row that fails gives up
        # its own writes only, and nothing is committed before the whole import is. An
        # exception rolls the row back and goes on to the caller.
        with savepoint(self.session) as nested:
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
                result = h.apply(xc, athlete, data.get(h.key) or {}, blobs, use_cols)
                if h.creates_athlete and created:
                    if result.outcome == "applied" and result.athlete_id:
                        athlete = self.session.get(Athlete, result.athlete_id)
                    elif result.outcome == "proposed":
                        return "proposed"  # leaving the block keeps the proposal
                    else:
                        nested.rollback()
                        return "errors"
                outcomes.append(result.outcome)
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


def _plain(value: Any) -> Any:
    """Report chips / links -> their text."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if hasattr(value, "label") and not isinstance(value, str | bool | int | float):
        return str(value)
    return value


def _dup_key(last: Any, first: Any, birth: Any) -> tuple[str, str, str]:
    return (fold(str(last or "")), fold(str(first or "")), str(birth or ""))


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
