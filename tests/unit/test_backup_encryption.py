"""Encrypted local backups: the format, the recovery key, restore on another computer, and
that everything made by older versions stays readable (``tests/support/backups`` was made
by the code of 1.3.0, before the format moved to core)."""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from app import cli
from app.core import backup, sealed
from app.core.backup import keys, mirror, service
from app.core.backup.keys import BackupKey
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import Club
from app.modules.cloud import crypto
from tests.conftest import make_settings

pytestmark = pytest.mark.sqlite_only("the built-in backups are of SQLite; PostgreSQL has pg_dump")

OLD = Path(__file__).parents[1] / "support" / "backups"
OLD_PLAIN = OLD / "scm-backup-20261201-030000.zip"
MAGIC = b"TEST1"
KEY = bytes(range(32))


@pytest.fixture
def data(settings: Settings) -> Settings:
    settings.ensure_dirs()
    with closing(sqlite3.connect(settings.data_dir / "scm.db")) as conn, conn:
        conn.execute("CREATE TABLE backup_marker (value TEXT)")
        conn.execute("INSERT INTO backup_marker VALUES ('synthetic-marker-value')")
    (settings.uploads_dir / "club1").mkdir(parents=True)
    (settings.uploads_dir / "club1" / "a.txt").write_bytes(b"synthetic-upload-content")
    return settings


def marker(settings: Settings) -> str:
    with closing(sqlite3.connect(settings.data_dir / "scm.db")) as conn:
        return str(conn.execute("SELECT value FROM backup_marker").fetchone()[0])


def turn_on(settings: Settings) -> BackupKey:
    key = keys.start(settings)
    assert keys.confirm(settings, keys.recovery_text(key)[-4:]) is not None
    return key


def other_computer(tmp_path: Path) -> Settings:
    settings = make_settings(tmp_path / "other")
    settings.ensure_dirs()
    return settings


# ---- made by the previous version ---------------------------------------------------------


def test_cloud_copies_made_before_decrypt_exactly(tmp_path: Path) -> None:
    out = tmp_path / "out.zip"
    crypto.decrypt_file(OLD / "cloud-copy-made-by-1.3.enc", out, KEY)
    assert out.read_bytes() == OLD_PLAIN.read_bytes()
    derived = (OLD / "cloud-derived-key-made-by-1.3.enc").read_bytes()
    key = crypto.file_key("synthetic-app-secret")
    assert crypto.decrypt_bytes(derived, key) == b"synthetic " * 5
    with pytest.raises(crypto.WrongKey):
        crypto.decrypt_bytes(derived, KEY)


def test_plain_backup_made_before_restores_with_encryption_on(data: Settings) -> None:
    turn_on(data)
    old = data.backups_dir / OLD_PLAIN.name
    shutil.copyfile(OLD_PLAIN, old)
    assert [b.name for b in backup.list_backups(data)] == [OLD_PLAIN.name]
    assert backup.needed_key(old) is None
    backup.verify_backup(old)
    backup.restore_backup(data, old)
    assert marker(data) == "made by 1.3"
    assert (data.uploads_dir / "club1" / "a.txt").read_bytes() == b"synthetic file"


# ---- the format ---------------------------------------------------------------------------


@pytest.mark.parametrize("size", [0, 1, 99, 100, 101, 200, 250])
def test_writer_and_reader_agree_with_the_streams(
    size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sealed, "CHUNK", 100)
    content = os.urandom(size)
    written = io.BytesIO()
    writer = sealed.SealedWriter(written, KEY, MAGIC)
    for start in range(0, size, 33):
        writer.write(content[start : start + 33])
    writer.finish()
    plain = io.BytesIO()
    sealed.decrypt_stream(io.BytesIO(written.getvalue()), plain, KEY, MAGIC)
    assert plain.getvalue() == content

    streamed = io.BytesIO()
    sealed.encrypt_stream(io.BytesIO(content), streamed, KEY, MAGIC)
    assert len(streamed.getvalue()) == len(written.getvalue())
    reader = io.BufferedReader(sealed.SealedReader(io.BytesIO(streamed.getvalue()), KEY, MAGIC))
    assert reader.read() == content
    if size > 1:
        reader.seek(-size // 2, os.SEEK_END)
        assert reader.read() == content[-size // 2 :]


def test_reader_refuses_what_was_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sealed, "CHUNK", 100)
    out = io.BytesIO()
    sealed.encrypt_stream(io.BytesIO(b"x" * 250), out, KEY, MAGIC)
    good = out.getvalue()
    whole = 4 + 100 + 16
    first, second = (good[21 + i * whole : 21 + (i + 1) * whole] for i in range(2))
    broken = {
        "a bit": good[:60] + bytes([good[60] ^ 1]) + good[61:],
        "the end": good[:-1],
        "the last chunk": good[: 21 + 2 * whole],
        "the order": good[:21] + second + first + good[21 + 2 * whole :],
        "the length": good[:21] + b"\0\0\0\x01" + good[25:],
        "everything": good[:21],
    }
    for what, raw in broken.items():
        with pytest.raises(sealed.Corrupted):
            io.BufferedReader(sealed.SealedReader(io.BytesIO(raw), KEY, MAGIC)).read()
            pytest.fail(what)
    with pytest.raises(sealed.WrongKey):
        sealed.SealedReader(io.BytesIO(good), b"k" * 32, MAGIC)
    with pytest.raises(sealed.Corrupted):  # one kind of file does not pass for another
        sealed.SealedReader(io.BytesIO(good), KEY, b"SCMB1")


# ---- the recovery key ---------------------------------------------------------------------


def test_recovery_key_survives_handwriting() -> None:
    key = BackupKey(KEY)
    text = keys.recovery_text(key)
    assert [len(g) for g in text.split("-")] == [4] * 14
    assert keys.parse_recovery(text).secret == KEY
    assert keys.parse_recovery("  " + text.lower().replace("-", " ")).secret == KEY
    # Digits and Cyrillic letters that look like the Latin ones.
    alike = text.translate(str.maketrans("OIBACE", "018\u0410\u0421\u0415"))
    assert alike != text
    assert keys.parse_recovery(alike).secret == KEY
    assert repr(KEY) not in repr(key)


def test_a_slip_in_the_key_is_noticed() -> None:
    text = keys.recovery_text(BackupKey(KEY))
    changed = ("B" if text[0] != "B" else "C") + text[1:]
    for wrong in (changed, text[:-1], text + "A", "", "not a key"):
        with pytest.raises(keys.KeyMistyped):
            keys.parse_recovery(wrong)


def test_nothing_is_encrypted_until_the_key_is_confirmed(data: Settings) -> None:
    key = keys.start(data)
    assert keys.start(data).id == key.id  # asked again: the same key, not another one
    assert backup.create_backup(data).name.endswith(".zip")
    assert keys.confirm(data, "AAAA") is None or keys.recovery_text(key).endswith("AAAA")
    assert keys.confirm(data, "") is None
    assert keys.load(data).active is None
    confirmed = keys.confirm(data, keys.recovery_text(key).lower())
    assert confirmed is not None and confirmed.id == key.id
    assert backup.create_backup(data).encrypted


def test_a_damaged_key_file_is_put_aside_not_overwritten(data: Settings) -> None:
    turn_on(data)
    path = data.data_dir / keys.KEYS_NAME
    path.write_text("{ damaged", encoding="utf-8")
    assert keys.load(data).active is None
    assert not backup.create_backup(data).encrypted  # a backup is still made
    keys.start(data)
    aside = list(data.data_dir.glob(keys.KEYS_NAME + ".damaged-*"))
    assert [p.read_text(encoding="utf-8") for p in aside] == ["{ damaged"]


# ---- create, verify, restore --------------------------------------------------------------


def test_encrypted_backup_shows_nothing_and_holds_no_key(data: Settings) -> None:
    key = turn_on(data)
    info = backup.create_backup(data)
    raw = info.path.read_bytes()
    assert info.name.endswith(".scmenc") and raw.startswith(service.SEALED_MAGIC)
    for plain in (b"scm.db", b"uploads/", b"manifest", b"synthetic", key.secret):
        assert plain not in raw
    status = json.dumps(backup.read_status(data))
    assert keys.recovery_text(key) not in status and info.name in status
    out = data.data_dir / "opened.zip"
    backup.decrypt_backup(info.path, out, key, settings=data)
    with zipfile.ZipFile(out) as zf:
        assert zf.testzip() is None
        assert set(zf.namelist()) == {"scm.db", "uploads/club1/a.txt", "manifest.json"}
        for name in zf.namelist():
            assert key.secret not in zf.read(name)
    assert backup.get_health(data).level == "ok"


def test_verify_tells_a_wrong_key_from_a_damaged_file(data: Settings) -> None:
    key = turn_on(data)
    info = backup.create_backup(data)
    assert backup.verify_backup(info.path, [key])["file_count"] == 1
    assert backup.verify_backup(info.path, settings=data)["file_count"] == 1
    with pytest.raises(backup.BackupKeyNeeded, match=f"number {key.number}"):
        backup.verify_backup(info.path)
    other = BackupKey(KEY)
    with pytest.raises(backup.BackupError, match="Wrong recovery key.*" + other.number):
        backup.verify_backup(info.path, [other])
    raw = bytearray(info.path.read_bytes())
    raw[len(raw) // 2] ^= 1
    info.path.write_bytes(raw)
    with pytest.raises(backup.BackupError, match="damaged or incomplete"):
        backup.verify_backup(info.path, [key])
    info.path.write_bytes(raw[:-10])
    with pytest.raises(backup.BackupError, match="damaged or incomplete"):
        backup.restore_backup(data, info.path, [key])
    assert marker(data) == "synthetic-marker-value"
    assert not list(data.data_dir.glob("restore-previous-*"))


def test_changed_key_leaves_older_backups_readable(data: Settings) -> None:
    first = turn_on(data)
    old = backup.create_backup(data)
    second = keys.start(data)
    assert keys.load(data).active == keys.load(data).keys[first.id]  # until confirmed
    keys.confirm(data, keys.recovery_text(second))
    new = backup.create_backup(data)
    assert backup.needed_key(old.path) == first.number
    assert backup.needed_key(new.path) == second.number
    for info in (old, new):
        backup.verify_backup(info.path, settings=data)
    keys.turn_off(data)
    assert not backup.create_backup(data).encrypted
    backup.restore_backup(data, old.path)


def test_cancelled_key_is_forgotten_and_the_active_one_stays(data: Settings) -> None:
    active = turn_on(data)
    waiting = keys.start(data)
    keys.cancel(data)
    ring = keys.load(data)
    assert set(ring.keys) == {active.id} and ring.pending is None
    assert ring.active is not None and waiting.id != active.id


def test_retention_counts_both_kinds(data: Settings) -> None:
    data.backup_retention_count = 2
    shutil.copyfile(OLD_PLAIN, data.backups_dir / OLD_PLAIN.name)
    plain = backup.create_backup(data)
    turn_on(data)
    sealed_one = backup.create_backup(data)
    assert [b.name for b in backup.list_backups(data)] == [sealed_one.name, plain.name]


def test_names_of_both_kinds_never_share_a_second(data: Settings) -> None:
    turn_on(data)
    a = backup.create_backup(data)
    keys.turn_off(data)
    b = backup.create_backup(data)
    assert a.name.split(".")[0] != b.name.split(".")[0]


# ---- a crash in the middle ----------------------------------------------------------------


def test_failure_leaves_no_file_behind(data: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    turn_on(data)
    before = backup.create_backup(data)

    def fail(*_a: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(service, "read_manifest", fail)
    with pytest.raises(backup.BackupError):
        backup.create_backup(data)
    assert [p.name for p in data.backups_dir.iterdir()] != []
    assert not list(data.backups_dir.glob("*.part"))
    assert not list(data.data_dir.glob(".backup-tmp-*"))
    assert [b.name for b in backup.list_backups(data)] == [before.name]


def test_leftovers_of_a_killed_run_are_swept(data: Settings) -> None:
    left = data.data_dir / ".backup-tmp-x"
    unpacked = data.data_dir / ".restore-tmp-x"
    part = data.backups_dir / "scm-backup-20260101-030000.zip.part"
    foreign = data.backups_dir / "someone.part"
    for folder in (left, unpacked):
        folder.mkdir()
        (folder / "scm.db").write_bytes(b"plain")
    part.write_bytes(b"plain")
    foreign.write_bytes(b"not ours")
    with service.backup_lock(data):  # somebody is working: nothing is touched
        service.sweep_leftovers(data)
        assert left.exists() and part.exists()
    service.sweep_leftovers(data)
    assert not left.exists() and not unpacked.exists() and not part.exists()
    assert foreign.exists()


# ---- the second copy ----------------------------------------------------------------------


def test_second_place_takes_encrypted_backups(data: Settings, tmp_path: Path) -> None:
    folder = tmp_path / "disk" / "backups"
    folder.mkdir(parents=True)
    turn_on(data)
    info = backup.create_backup(data)
    mirror._copy(info, folder)
    assert (folder / info.name).read_bytes() == info.path.read_bytes()
    mirror._prune(folder, 1)
    assert [p.name for p in folder.iterdir()] == [info.name]


# ---- the command line, on another computer ------------------------------------------------


def _asked(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    left = list(answers)
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return left.pop(0)

    monkeypatch.setattr(cli.getpass, "getpass", ask)
    return asked


@pytest.fixture
def moved(
    data: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Settings, Path, BackupKey]:
    """Only the encrypted file has reached another computer."""
    from app.core.db import Database

    key = turn_on(data)
    database = Database(data.db_url)
    with database.session() as db:
        db.add(Club(name="Synthetic", slug="synthetic", created_at=utcnow()))
        db.commit()
        keys.remember(db, key)
        db.commit()
    database.dispose()
    info = backup.create_backup(data)
    there = other_computer(tmp_path)
    file = tmp_path / "from-usb.scmenc"
    shutil.copyfile(info.path, file)
    monkeypatch.setattr(cli, "get_settings", lambda: there)
    return there, file, key


def test_restore_asks_for_the_key_and_goes_on_encrypting(
    moved: tuple[Settings, Path, BackupKey],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    there, file, key = moved
    text = keys.recovery_text(key)
    asked = _asked(monkeypatch, "mistyped", text)
    cli.main(["backup", "restore", str(file), "--yes"])
    out = capsys.readouterr()
    assert len(asked) == 2 and "not a recovery key" in out.err
    assert text not in out.out + out.err
    assert marker(there) == "synthetic-marker-value"
    assert keys.load(there).active is not None
    assert backup.create_backup(there).encrypted


def test_restore_with_a_key_file(moved: tuple[Settings, Path, BackupKey], tmp_path: Path) -> None:
    there, file, key = moved
    saved = tmp_path / "recovery-key.txt"
    saved.write_text(f"Title\r\n{keys.recovery_text(key)}\r\nText\r\n", encoding="utf-8-sig")
    cli.main(["backup", "check", str(file), "--key-file", str(saved)])
    assert keys.load(there).keys == {}  # a check keeps nothing
    cli.main(["backup", "restore", str(file), "--yes", "--key-file", str(saved)])
    assert marker(there) == "synthetic-marker-value"


def test_restore_with_another_key_changes_nothing(
    moved: tuple[Settings, Path, BackupKey], monkeypatch: pytest.MonkeyPatch
) -> None:
    there, file, key = moved
    _asked(monkeypatch, keys.recovery_text(BackupKey(KEY)))
    with pytest.raises(SystemExit, match=f"Wrong recovery key.*{key.number}"):
        cli.main(["backup", "restore", str(file), "--yes"])
    assert not (there.data_dir / "scm.db").exists()
    assert keys.load(there).keys == {}


def test_decrypt_writes_a_plain_zip_older_versions_read(
    moved: tuple[Settings, Path, BackupKey], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _there, file, key = moved
    _asked(monkeypatch, keys.recovery_text(key))
    out = tmp_path / "plain.zip"
    cli.main(["backup", "decrypt", str(file), "--out", str(out)])
    assert backup.verify_backup(out)["format_version"] == 1
    with pytest.raises(SystemExit, match="not encrypted"):
        cli.main(["backup", "decrypt", str(out)])


def test_list_names_the_key(
    data: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = turn_on(data)
    backup.create_backup(data)
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    cli.main(["backup", "list"])
    assert f"encrypted, key {key.number}" in capsys.readouterr().out


def test_no_option_takes_the_key_itself(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["backup", "restore", "--help"])
    text = capsys.readouterr().out
    assert "--key-file" in text and "--key " not in text


def test_the_plain_zip_never_lands_among_the_backups(
    data: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    turn_on(data)
    info = backup.create_backup(data)
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    before = sorted(p.name for p in data.backups_dir.iterdir())
    inside = str(data.backups_dir / "plain.zip")
    with pytest.raises(SystemExit, match="folder of the backups"):
        cli.main(["backup", "decrypt", info.name, "--out", inside])
    monkeypatch.chdir(data.backups_dir)
    with pytest.raises(SystemExit, match="folder of the backups"):
        cli.main(["backup", "decrypt", info.name])
    assert sorted(p.name for p in data.backups_dir.iterdir()) == before
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    cli.main(["backup", "decrypt", info.name])
    (out,) = here.iterdir()
    assert not backup.is_valid_backup_name(out.name)
    assert backup.verify_backup(out)["format_version"] == 1


def test_a_check_survives_a_backup_that_runs_meanwhile(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn_on(data)
    info = backup.create_backup(data)
    real = service._integrity_check

    def meanwhile(db: Path) -> None:
        with service.backup_lock(data):
            service._sweep(data)
        real(db)

    monkeypatch.setattr(service, "_integrity_check", meanwhile)
    backup.verify_backup(info.path, settings=data)
    old = data.data_dir / f"{service.CHECK_PREFIX}old"  # what a crash left
    old.mkdir()
    long_ago = utcnow().timestamp() - 2 * 24 * 3600
    os.utime(old, (long_ago, long_ago))
    service.sweep_leftovers(data)
    assert not old.exists()


def test_a_key_file_that_cannot_be_read_is_no_plain_backup(
    data: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn_on(data)
    monkeypatch.setattr(keys, "READ_AGAIN_AFTER", (0, 0))
    real, left = keys._read, [2]

    def held(settings: Settings) -> keys.KeyRing | None:
        if left[0]:
            left[0] -= 1
            raise PermissionError
        return real(settings)

    monkeypatch.setattr(keys, "_read", held)
    assert backup.create_backup(data).encrypted  # held for a moment only
    left[0] = 100
    with pytest.raises(backup.BackupError, match="cannot be read"):
        backup.create_backup(data)
    assert [b.encrypted for b in backup.list_backups(data)] == [True]
    status = backup.read_status(data)
    assert status is not None and status["ok"] is False


@pytest.mark.parametrize("content", [b"", b"SCMB", b"\0" * 5000])
def test_a_file_without_its_beginning_is_damaged(
    data: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
) -> None:
    turn_on(data)
    info = backup.create_backup(data)
    info.path.write_bytes(content)
    monkeypatch.setattr(cli, "get_settings", lambda: data)
    for command in ("check", "decrypt"):
        with pytest.raises(SystemExit, match="is damaged"):
            cli.main(["backup", command, info.name])
    with pytest.raises(SystemExit, match="is damaged"):
        cli.main(["backup", "restore", info.name, "--yes"])
    assert marker(data) == "synthetic-marker-value"
    cli.main(["backup", "list"])
    assert "DAMAGED" in capsys.readouterr().out


def test_a_plain_zip_under_the_other_name_still_opens(data: Settings) -> None:
    """What a file is decides, not its name."""
    info = backup.create_backup(data)
    renamed = info.path.with_suffix(".scmenc")
    info.path.rename(renamed)
    assert not backup.is_damaged(renamed)
    assert backup.verify_backup(renamed, settings=data)["format_version"] == 1
