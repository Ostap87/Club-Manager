"""Shop command line: the catalogue import for an operator::

    python -m app.modules.shop import catalogue.csv --photos C:\\photos --club my-club --dry-run
    python -m app.modules.shop import catalogue.csv --photos C:\\photos --club my-club

The same code path and the same report as the page "Магазин" -> "Імпорт"; the changes
are recorded in the audit log as done from the command line.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import select

from app.core import i18n
from app.core.audit.service import bind_actor, install_audit_hooks
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import init_db
from app.core.i18n import get_translator
from app.core.models import Club, Role
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.core.storage import configure_storage


def _print(report: object, t: object, dry_run: bool) -> None:
    from app.modules.shop.importer import ImportReport

    assert isinstance(report, ImportReport)
    gettext = t.gettext  # type: ignore[attr-defined]
    for r in report.rows:
        line = f"line {r.line:>4}  {r.code or '-':<20} {r.outcome:<7} {r.name}"
        print(line)
        for c in r.changes:
            print(f"            {c.field}: {c.old} -> {c.new}")
        if r.photo_state:
            print(f"            photo {r.photo}: {r.photo_state}")
        for f, key in r.errors.items():
            print(f"            {f}: {gettext(key)}")
    if report.ignored:
        print("ignored columns: " + ", ".join(report.ignored))
    s = report.summary
    print(
        f"create={s['create']} update={s['update']} same={s['same']} refused={s['error']}"
        + (
            " (dry run: nothing written)"
            if dry_run
            else " (applied)"
            if report.committed
            else " (nothing to apply)"
        )
    )


def _utf8_output() -> None:
    """Item names are Ukrainian; a redirected or piped output on Windows is in a code
    page that has no such letters, and the report would die on the first of them (after
    the import was committed). UTF-8 always, and never an error for a character."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> None:
    _utf8_output()
    parser = argparse.ArgumentParser(prog="python -m app.modules.shop")
    sub = parser.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="import the catalogue from a CSV file")
    imp.add_argument("file", help="the catalogue CSV")
    imp.add_argument("--photos", help="a folder with the photos named in the photo column")
    imp.add_argument("--club", required=True, help="the club's slug")
    imp.add_argument("--dry-run", action="store_true", help="only check and report")
    args = parser.parse_args(argv)

    settings = Settings()
    source = Path(args.file)
    if not source.is_file():
        raise SystemExit(f"No such file: {source}")
    folder = Path(args.photos) if args.photos else None
    if folder is not None and not folder.is_dir():
        raise SystemExit(f"No such folder: {folder}")
    db = init_db(settings.db_url)
    install_audit_hooks()
    storage = configure_storage(settings)
    registry.load(settings.modules)
    if "shop" not in registry:
        raise SystemExit("The shop module is not installed (SCM_MODULES).")
    i18n.setup([settings.default_locale], [m.locale_dir for m in registry.all() if m.locale_dir])
    from app.core.errors import ValidationFailed
    from app.modules.shop.import_router import run
    from app.modules.shop.importer import CatalogueImporter
    from app.modules.shop.photos import NoPhotos, Photos
    from app.modules.shop.service import ShopService

    session = db.session()
    try:
        club = session.scalar(select(Club).where(Club.slug == args.club))
        if club is None:
            raise SystemExit(f"No club with the slug {args.club!r}.")
        actor = Actor(None, "cli", club.id, Role.ADMIN)
        bind_actor(session, actor)
        ctx = ClubContext(club_id=club.id, actor=actor)
        t = get_translator(settings.default_locale)
        svc = ShopService(
            session,
            ctx,
            PermissionService(session, actor),
            storage,
            settings.max_upload_mb,
        )
        photos = Photos.from_dir(folder) if folder is not None else NoPhotos()
        try:
            report = run(
                CatalogueImporter(svc, t),
                session,
                source.read_bytes(),
                photos,
                commit=not args.dry_run,
                source="cli",
            )
        except ValidationFailed as exc:
            raise SystemExit(
                "; ".join(f"{k}: {t.gettext(v)}" for k, v in exc.errors.items())
            ) from None
        _print(report, t, args.dry_run)
    finally:
        session.close()


if __name__ == "__main__":
    main()
