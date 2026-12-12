"""Cloud command line (disaster recovery and key export)::

    python -m app.modules.cloud key-export        # print the cloud encryption key
    python -m app.modules.cloud fetch-backup [--name scm-backup-....zip]
    python -m app.modules.cloud restore-missing   # download files missing locally

Run with the server stopped for ``restore-missing`` after a restore, as described in
``docs/cloud.md``.
"""

from __future__ import annotations

import argparse
import sys

from app.core.config import Settings
from app.core.db import get_db, init_db
from app.core.modules.registry import registry
from app.core.storage import configure_storage


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.modules.cloud")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("key-export", help="print the key that encrypts cloud copies (keep it safe)")
    fb = sub.add_parser("fetch-backup", help="download a backup zip from the cloud")
    fb.add_argument("--name")
    sub.add_parser("restore-missing", help="download cloud copies of files missing locally")
    args = parser.parse_args(argv)

    settings = Settings()
    if args.cmd == "key-export":
        from app.modules.cloud.crypto import export_key
        from app.modules.cloud.service import files_key

        configure_storage(settings)
        print(export_key(files_key(settings)))
        print(
            "Store this key offline (password manager). On a new installation set "
            "SCM_CLOUD_ENCRYPTION_KEY to it to read existing encrypted copies.",
            file=sys.stderr,
        )
        return
    init_db(settings.db_url)
    configure_storage(settings)
    registry.load(settings.modules)
    if "cloud" not in registry:
        raise SystemExit("The cloud module is not installed (SCM_MODULES).")
    from app.modules.cloud import sync

    session = get_db().session()
    try:
        if args.cmd == "fetch-backup":
            name = sync.fetch_backup(session, settings, args.name)
            print(f"Downloaded {name} into {settings.backups_dir}.")
            print(f"Restore it with: python -m app.cli backup restore {name} --yes")
        else:
            counts = sync.restore_missing(session, settings)
            print(
                f"Restored {counts['restored']}, failed {counts['failed']}, "
                f"already present {counts['present']}."
            )
    finally:
        session.close()


if __name__ == "__main__":
    main()
