"""Google Drive provider against an in-memory fake (httpx.MockTransport): device flow,
token refresh and revocation, folders, simple and resumable uploads, download, delete,
quota, error mapping, and no token in the logs."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import httpx
import pytest

from app.modules.cloud import google
from app.modules.cloud.google import GoogleDriveProvider, map_error
from app.modules.cloud.provider import (
    AuthError,
    NotFoundError,
    Pending,
    PermanentError,
    QuotaExceeded,
    Tokens,
    TransientError,
    UploadMeta,
)
from tests.api.test_cloud_fake_google import ACCESS, REFRESH, FakeGoogle

META = UploadMeta(("Sport Club Manager", "Club", "medical"), "01ABC.pdf.enc")


def _provider(fake: FakeGoogle) -> GoogleDriveProvider:
    return GoogleDriveProvider("client-id", "client-secret", transport=fake.transport())


def _connected(fake: FakeGoogle, *, expires_in: float = 3600) -> GoogleDriveProvider:
    p = _provider(fake)
    p.connect(Tokens(ACCESS, REFRESH, time.time() + expires_in))
    return p


def test_device_flow_pending_slow_down_authorized_then_denied() -> None:
    fake = FakeGoogle(slow_down_once=True)
    p = _provider(fake)
    code = p.start_device_flow()
    assert code.user_code == "ABC-DEF-GHIJ" and code.verification_url.endswith("/device")
    with pytest.raises(Pending) as slow:
        p.poll_device_flow(code.device_code)
    assert slow.value.slow_down
    with pytest.raises(Pending) as pending:
        p.poll_device_flow(code.device_code)
    assert not pending.value.slow_down
    fake.approved = True
    tokens = p.poll_device_flow(code.device_code)
    assert tokens.refresh_token == REFRESH and tokens.expires_at > time.time()
    device = fake.requests[0]
    assert b"drive.file" in device.content  # the only scope requested
    assert b"auth%2Fdrive+" not in device.content and b"drive.readonly" not in device.content

    denied = FakeGoogle(denied=True)
    with pytest.raises(AuthError) as e:
        _provider(denied).poll_device_flow("x")
    assert e.value.code == "access_denied"


def test_expired_access_token_is_refreshed_and_revoked_refresh_token_fails() -> None:
    fake = FakeGoogle()
    p = _connected(fake, expires_in=-10)
    assert p.account_email() == "club@example.org"
    assert fake.refreshes == 1 and p.tokens_changed
    assert p.tokens is not None and p.tokens.access_token.endswith("-1")

    # a 401 with a still-valid token also triggers one refresh
    fake2 = FakeGoogle()
    p2 = _connected(fake2)
    fake2.access_token = "rotated-by-google"
    fake2.refreshes = 0
    assert p2.quota().used == fake2.quota_usage
    assert fake2.refreshes == 1 and p2.tokens_changed

    revoked = FakeGoogle(revoked=True)
    with pytest.raises(AuthError) as e:
        _connected(revoked, expires_in=-10).quota()
    assert e.value.code == "invalid_grant"


def test_upload_creates_folders_once_and_download_delete_exists() -> None:
    fake = FakeGoogle()
    p = _connected(fake)
    rid = p.upload("club/medical/01ABC.pdf", b"secret-bytes", META)
    folders = [f for f in fake.files.values() if f.get("folder")]
    assert [f["name"] for f in folders] == ["Sport Club Manager", "Club", "medical"]
    assert fake.files[rid]["data"] == b"secret-bytes" and fake.files[rid]["name"] == META.name
    searches = sum(
        1 for r in fake.requests if r.method == "GET" and r.url.path == "/drive/v3/files"
    )
    p.upload("club/medical/02.pdf", b"two", META)
    assert (
        sum(1 for r in fake.requests if r.method == "GET" and r.url.path == "/drive/v3/files")
        == searches
    )
    assert p.folders_changed and len(p.folder_cache) == 3

    assert p.download(rid) == b"secret-bytes"
    assert p.exists(rid)
    p.delete(rid)
    assert fake.files[rid]["trashed"] is True
    assert not p.exists(rid)
    assert not p.exists("missing")
    p.delete("missing")  # already gone: no error


def test_resumable_upload_and_streamed_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(google, "SIMPLE_LIMIT", 10)
    monkeypatch.setattr(google, "RESUMABLE_CHUNK", 16)
    fake = FakeGoogle()
    p = _connected(fake)
    src = tmp_path / "backup.zip.enc"
    src.write_bytes(b"z" * 50)
    rid = p.upload("backups/x.zip", src, META)
    assert fake.files[rid]["data"] == b"z" * 50
    puts = [r for r in fake.requests if r.url.path.startswith("/upload/session/")]
    assert len(puts) == 4 and puts[0].headers["Content-Range"] == "bytes 0-15/50"
    dest = tmp_path / "down.enc"
    assert p.download(rid, dest) is None and dest.read_bytes() == b"z" * 50


def test_resumable_308_without_range_means_nothing_was_received(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Google: a 308 with no Range header means no bytes arrived. The chunk is sent again
    instead of being skipped; without any progress the upload fails as transient."""
    monkeypatch.setattr(google, "SIMPLE_LIMIT", 10)
    monkeypatch.setattr(google, "RESUMABLE_CHUNK", 16)
    fake = FakeGoogle(drop_ranges=2)
    rid = _connected(fake).upload("backups/x.zip", b"abcdefghijklmnopqrstuvwxyz" * 2, META)
    assert fake.files[rid]["data"] == b"abcdefghijklmnopqrstuvwxyz" * 2
    stuck = FakeGoogle(drop_ranges=10)
    with pytest.raises(TransientError):
        _connected(stuck).upload("backups/x.zip", b"z" * 50, META)
    assert not [f for f in stuck.files.values() if not f.get("folder")]


def test_quota_and_unlimited() -> None:
    fake = FakeGoogle()
    q = _connected(fake).quota()
    assert (q.used, q.total) == (fake.quota_usage, fake.quota_limit)
    assert _connected(FakeGoogle(quota_limit=None)).quota().total is None


def _resp(
    status: int, body: object = None, headers: dict[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(status, json=body or {}, headers=headers or {})


def test_error_mapping() -> None:
    rate = map_error(_resp(429, headers={"Retry-After": "30"}))
    assert isinstance(rate, TransientError) and rate.retry_after == 30
    full = map_error(_resp(403, {"error": {"errors": [{"reason": "storageQuotaExceeded"}]}}))
    assert isinstance(full, QuotaExceeded)
    limited = map_error(_resp(403, {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}))
    assert isinstance(limited, TransientError)
    assert isinstance(map_error(_resp(503)), TransientError)
    assert isinstance(map_error(_resp(404)), NotFoundError)
    assert isinstance(map_error(_resp(401)), AuthError)
    assert isinstance(map_error(_resp(400)), PermanentError)


def test_upload_errors_are_raised_as_codes() -> None:
    fake = FakeGoogle()
    p = _connected(fake)
    p.upload("k", b"1", META)  # folders exist now
    fake.fail_next.append((403, {"error": {"errors": [{"reason": "storageQuotaExceeded"}]}}, {}))
    with pytest.raises(QuotaExceeded):
        p.upload("k", b"2", META)
    fake.fail_next.append((500, {}, {}))
    with pytest.raises(TransientError) as e:
        p.upload("k", b"3", META)
    assert e.value.code == "http_500"

    def broken(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    offline = GoogleDriveProvider("c", "s", transport=httpx.MockTransport(broken))
    offline.connect(Tokens(ACCESS, REFRESH, time.time() + 3600))
    with pytest.raises(TransientError) as e2:
        offline.quota()
    assert e2.value.code == "network"


def test_tokens_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeGoogle(approved=True)
    p = _provider(fake)
    code = p.start_device_flow()
    p.poll_device_flow(code.device_code)
    p.upload("club/medical/x.pdf", b"data", META)
    p._tokens = Tokens(ACCESS, REFRESH, 0)  # force a refresh
    p.quota()
    p.disconnect()
    assert fake.revokes == 1
    for secret in (ACCESS, REFRESH, "DEVICE-CODE-SECRET", "client-secret"):
        assert secret not in caplog.text
