"""Cloud command line (disaster recovery and key export)::

    python -m app.modules.cloud key-export        # print the cloud encryption key (the page
                                                  # /admin/cloud/key shows it too)
    python -m app.modules.cloud fetch-backup [--name scm-backup-....zip]
    python -m app.modules.cloud restore-missing   # download files missing locally
    python -m app.modules.cloud decrypt FILE.enc [--out FILE]   # a copy downloaded by hand

Run with the server stopped for ``restore-missing`` after a restore, as described in
``docs/cloud.md``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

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
    dc = sub.add_parser("decrypt", help="decrypt a .enc file downloaded from the cloud by hand")
    dc.add_argument("file")
    dc.add_argument("--out", help="default: the same name without .enc")
    args = parser.parse_args(argv)

    settings = Settings()
    if args.cmd == "decrypt":
        from app.modules.cloud import crypto
        from app.modules.cloud.service import files_key

        configure_storage(settings)
        source = Path(args.file)
        target = Path(args.out) if args.out else source.with_name(source.name.removesuffix(".enc"))
        if not source.is_file():
            raise SystemExit(f"No such file: {source}")
        if target == source or target.exists():
            raise SystemExit(f"Refusing to overwrite {target}: choose another name with --out.")
        try:
            crypto.decrypt_file(source, target, files_key(settings))
        except crypto.WrongKey:
            target.unlink(missing_ok=True)
            raise SystemExit(
                "Wrong encryption key: set SCM_CLOUD_ENCRYPTION_KEY to the saved key."
            ) from None
        except crypto.CryptoError:
            target.unlink(missing_ok=True)
            raise SystemExit("The file is damaged or is not an encrypted cloud copy.") from None
        print(f"Decrypted to {target}.")
        return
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
            if counts["reconnect"]:
                print(
                    f"{counts['reconnect']} cloud account(s) must be connected again first "
                    "(Settings -> Хмара -> Підключити знову): the stored Google "
                    "permission was revoked, or it was sealed with another app secret key "
                    "(a restore on a new disk). Then run restore-missing again.",
                    file=sys.stderr,
                )
                raise SystemExit(1)
    finally:
        session.close()


if __name__ == "__main__":
    main()
