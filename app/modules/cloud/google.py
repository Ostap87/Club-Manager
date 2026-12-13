"""Google Drive provider (REST API v3 with ``httpx``; no Google SDK).

* Authorization: OAuth 2.0 device flow ("TVs and Limited Input devices" client) with the
  single scope ``drive.file``: the app sees only files it created itself.
* Layout: ``Sport Club Manager/<club>/<area>/<file>`` and ``Sport Club Manager/backups``.
  Folder ids are cached by the caller (:attr:`folder_cache`).
* Uploads up to 5 MiB use a multipart request; larger ones a resumable session in 8 MiB
  chunks. Deletion moves the file to the Drive trash (recoverable for 30 days).
* Tokens and file contents are never logged; errors carry short codes only.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx

from app.modules.cloud.provider import (
    AuthError,
    CloudProvider,
    DeviceCode,
    NotFoundError,
    Pending,
    PermanentError,
    ProviderError,
    Quota,
    QuotaExceeded,
    RemoteFile,
    Tokens,
    TransientError,
    UploadMeta,
)

log = logging.getLogger("scm.cloud.google")

SCOPE = "https://www.googleapis.com/auth/drive.file"
DEVICE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"
SIMPLE_LIMIT = 5 * 1024 * 1024
RESUMABLE_CHUNK = 8 * 1024 * 1024  # a multiple of 256 KiB, as Drive requires
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


def _reason(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, str):
        return err
    if isinstance(err, dict):
        errors = err.get("errors") or []
        if errors and isinstance(errors[0], dict):
            return str(errors[0].get("reason") or "")
        return str(err.get("status") or "")
    return ""


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    try:
        return float(value) if value else None
    except ValueError:
        return None


def map_error(resp: httpx.Response) -> ProviderError:
    """HTTP error -> provider error with a short code (never the response body)."""
    status = resp.status_code
    reason = _reason(resp)
    if status == 401:
        return AuthError("unauthorized")
    if status == 403 and reason in ("storageQuotaExceeded", "quotaExceeded"):
        return QuotaExceeded("quota")
    if status == 403 and reason in ("rateLimitExceeded", "userRateLimitExceeded"):
        return TransientError("rate_limited", _retry_after(resp))
    if status == 429:
        return TransientError("rate_limited", _retry_after(resp))
    if status == 404:
        return NotFoundError("not_found")
    if status >= 500 or status == 408:
        return TransientError(f"http_{status}", _retry_after(resp))
    if status == 403:
        return PermanentError(f"forbidden_{reason}" if reason else "forbidden")
    return PermanentError(f"http_{status}")


class GoogleDriveProvider(CloudProvider):
    name = "google_drive"
    label_key = "cloud.provider.google_drive"

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        folder_cache: dict[str, str] | None = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self._http = httpx.Client(timeout=timeout, transport=transport)
        self._tokens: Tokens | None = None
        self.tokens_changed = False
        self.folder_cache: dict[str, str] = dict(folder_cache or {})
        self.folders_changed = False

    def close(self) -> None:
        self._http.close()

    # ---- low level ---------------------------------------------------------------------

    def _send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        try:
            return self._http.request(method, url, **kw)
        except httpx.TimeoutException as e:
            raise TransientError("timeout") from e
        except httpx.HTTPError as e:
            raise TransientError("network") from e

    def _token_request(self, data: dict[str, str]) -> dict[str, Any]:
        resp = self._send("POST", TOKEN_URL, data=data)
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code == 200 and isinstance(body, dict):
            return body
        error = body.get("error") if isinstance(body, dict) else None
        if error == "authorization_pending":
            raise Pending()
        if error == "slow_down":
            raise Pending(slow_down=True)
        if error in ("access_denied", "expired_token", "invalid_grant", "invalid_client"):
            raise AuthError(str(error))
        if resp.status_code >= 500 or resp.status_code == 429:
            raise TransientError(f"http_{resp.status_code}")
        raise PermanentError(f"token_{error or resp.status_code}")

    def _bearer(self) -> dict[str, str]:
        if self._tokens is None:
            raise AuthError("not_connected")
        if self._tokens.expires_at - 60 < time.time():
            self._refresh()
        assert self._tokens is not None
        return {"Authorization": f"Bearer {self._tokens.access_token}"}

    def _refresh(self) -> None:
        if self._tokens is None or not self._tokens.refresh_token:
            raise AuthError("not_connected")
        body = self._token_request(
            {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self._tokens.refresh_token,
                "grant_type": "refresh_token",
            }
        )
        self._tokens = Tokens(
            access_token=str(body["access_token"]),
            # Google normally keeps the refresh token; a new one replaces it.
            refresh_token=str(body.get("refresh_token") or self._tokens.refresh_token),
            expires_at=time.time() + float(body.get("expires_in", 3600)),
        )
        self.tokens_changed = True

    def _api(
        self, method: str, url: str, *, ok: tuple[int, ...] = (200,), **kw: Any
    ) -> httpx.Response:
        headers = dict(kw.pop("headers", {}) or {})
        for attempt in range(2):
            resp = self._send(method, url, headers={**headers, **self._bearer()}, **kw)
            if resp.status_code == 401 and attempt == 0:
                self._refresh()  # access token expired early or was revoked
                continue
            if resp.status_code in ok:
                return resp
            raise map_error(resp)
        raise AuthError("unauthorized")

    # ---- device flow -------------------------------------------------------------------

    def start_device_flow(self) -> DeviceCode:
        resp = self._send("POST", DEVICE_URL, data={"client_id": self.client_id, "scope": SCOPE})
        if resp.status_code != 200:
            err = map_error(resp)
            if isinstance(err, PermanentError):
                raise PermanentError(f"device_{_reason(resp) or resp.status_code}")
            raise err
        body = resp.json()
        return DeviceCode(
            device_code=str(body["device_code"]),
            user_code=str(body["user_code"]),
            verification_url=str(
                body.get("verification_url") or body.get("verification_uri") or ""
            ),
            expires_in=int(body.get("expires_in", 1800)),
            interval=int(body.get("interval", 5)),
        )

    def poll_device_flow(self, device_code: str) -> Tokens:
        body = self._token_request(
            {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "device_code": device_code,
                "grant_type": DEVICE_GRANT,
            }
        )
        scopes = str(body.get("scope", "")).split()
        if scopes and SCOPE not in scopes:
            raise AuthError("scope_not_granted")
        if not body.get("refresh_token"):
            raise AuthError("no_refresh_token")
        tokens = Tokens(
            access_token=str(body["access_token"]),
            refresh_token=str(body["refresh_token"]),
            expires_at=time.time() + float(body.get("expires_in", 3600)),
        )
        self._tokens = tokens
        return tokens

    def connect(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.tokens_changed = False

    def disconnect(self) -> None:
        if self._tokens is None:
            return
        token = self._tokens.refresh_token or self._tokens.access_token
        try:
            self._send("POST", REVOKE_URL, data={"token": token})
        except ProviderError:
            log.warning("Google token revoke failed (network); tokens deleted locally anyway")
        self._tokens = None

    @property
    def tokens(self) -> Tokens | None:
        return self._tokens

    # ---- account / quota -----------------------------------------------------------------

    def _about(self) -> dict[str, Any]:
        resp = self._api(
            "GET", f"{API}/about", params={"fields": "user(emailAddress),storageQuota"}
        )
        data = resp.json()
        return data if isinstance(data, dict) else {}

    def account_email(self) -> str | None:
        user = self._about().get("user") or {}
        email = user.get("emailAddress")
        return str(email) if email else None

    def quota(self) -> Quota:
        q = self._about().get("storageQuota") or {}
        limit = q.get("limit")
        return Quota(used=int(q.get("usage", 0) or 0), total=int(limit) if limit else None)

    # ---- folders -------------------------------------------------------------------------

    @staticmethod
    def _q(value: str) -> str:
        return value.replace("\\", "\\\\").replace("'", "\\'")

    def _folder(self, path: tuple[str, ...]) -> str:
        parent = "root"
        for depth in range(1, len(path) + 1):
            cache_key = "/".join(path[:depth])
            cached = self.folder_cache.get(cache_key)
            if cached:
                parent = cached
                continue
            name = path[depth - 1]
            query = (
                f"name = '{self._q(name)}' and mimeType = '{FOLDER_MIME}' "
                f"and '{parent}' in parents and trashed = false"
            )
            resp = self._api(
                "GET", f"{API}/files", params={"q": query, "fields": "files(id)", "spaces": "drive"}
            )
            files = resp.json().get("files") or []
            if files:
                folder_id = str(files[0]["id"])
            else:
                created = self._api(
                    "POST",
                    f"{API}/files",
                    params={"fields": "id"},
                    json={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]},
                )
                folder_id = str(created.json()["id"])
            self.folder_cache[cache_key] = folder_id
            self.folders_changed = True
            parent = folder_id
        return parent

    def _find_folder(self, path: tuple[str, ...]) -> str | None:
        """Like :meth:`_folder` but never creates anything."""
        parent = "root"
        for name in path:
            query = (
                f"name = '{self._q(name)}' and mimeType = '{FOLDER_MIME}' "
                f"and '{parent}' in parents and trashed = false"
            )
            resp = self._api(
                "GET", f"{API}/files", params={"q": query, "fields": "files(id)", "spaces": "drive"}
            )
            files = resp.json().get("files") or []
            if not files:
                return None
            parent = str(files[0]["id"])
        return parent

    def list_files(self, folder: tuple[str, ...]) -> list[RemoteFile]:
        parent = self._find_folder(folder)
        if parent is None:
            return []
        out: list[RemoteFile] = []
        page: str | None = None
        while True:
            params = {
                "q": f"'{parent}' in parents and mimeType != '{FOLDER_MIME}' and trashed = false",
                "fields": "nextPageToken, files(id, name, size)",
                "spaces": "drive",
                "pageSize": "200",
            }
            if page:
                params["pageToken"] = page
            body = self._api("GET", f"{API}/files", params=params).json()
            for f in body.get("files") or []:
                size = f.get("size")
                out.append(RemoteFile(str(f["id"]), str(f["name"]), int(size) if size else None))
            page = body.get("nextPageToken")
            if not page:
                return out

    def forget_folders(self) -> None:
        self.folder_cache.clear()
        self.folders_changed = True

    # ---- files -----------------------------------------------------------------------------

    def upload(self, key: str, data: bytes | Path, meta: UploadMeta) -> str:
        try:
            parent = self._folder(meta.folder)
            return self._upload(parent, data, meta)
        except NotFoundError:
            # A cached folder was deleted in Drive: rebuild the path once.
            self.forget_folders()
            parent = self._folder(meta.folder)
            return self._upload(parent, data, meta)

    def _upload(self, parent: str, data: bytes | Path, meta: UploadMeta) -> str:
        size = data.stat().st_size if isinstance(data, Path) else len(data)
        metadata = {"name": meta.name, "parents": [parent], "mimeType": meta.mime}
        if meta.description:
            metadata["description"] = meta.description
        if size <= SIMPLE_LIMIT:
            content = data.read_bytes() if isinstance(data, Path) else data
            boundary = "scm-boundary-7d1f3e"
            body = (
                (
                    f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
                    f"{json.dumps(metadata)}\r\n--{boundary}\r\nContent-Type: {meta.mime}\r\n\r\n"
                ).encode()
                + content
                + f"\r\n--{boundary}--\r\n".encode()
            )
            resp = self._api(
                "POST",
                f"{UPLOAD_API}/files",
                params={"uploadType": "multipart", "fields": "id"},
                headers={"Content-Type": f"multipart/related; boundary={boundary}"},
                content=body,
            )
            return str(resp.json()["id"])
        start = self._api(
            "POST",
            f"{UPLOAD_API}/files",
            params={"uploadType": "resumable", "fields": "id"},
            headers={"X-Upload-Content-Type": meta.mime, "X-Upload-Content-Length": str(size)},
            json=metadata,
        )
        session_url = start.headers.get("Location")
        if not session_url:
            raise TransientError("no_upload_session")
        offset = 0
        source = data if isinstance(data, Path) else None
        fh = source.open("rb") if source else None
        stalled = 0
        try:
            while offset < size:
                if fh is not None:
                    fh.seek(offset)
                    chunk = fh.read(RESUMABLE_CHUNK)
                else:
                    assert isinstance(data, bytes)
                    chunk = data[offset : offset + RESUMABLE_CHUNK]
                end = offset + len(chunk) - 1
                resp = self._api(
                    "PUT",
                    session_url,
                    ok=(200, 201, 308),
                    headers={"Content-Range": f"bytes {offset}-{end}/{size}"},
                    content=chunk,
                )
                if resp.status_code in (200, 201):
                    return str(resp.json()["id"])
                # "Range: bytes=0-8388607" tells what Google has. Without the header it
                # has received nothing yet: send again from the start.
                rng = resp.headers.get("Range")
                received = int(rng.rsplit("-", 1)[1]) + 1 if rng else 0
                stalled = stalled + 1 if received <= offset else 0
                if stalled >= 3:
                    break  # no progress: a transient error, the upload is retried later
                offset = received
        finally:
            if fh is not None:
                fh.close()
        raise TransientError("upload_incomplete")

    def download(self, remote_id: str, dest: Path | None = None) -> bytes | None:
        url = f"{API}/files/{remote_id}"
        if dest is None:
            return self._api("GET", url, params={"alt": "media"}).content
        headers = self._bearer()
        try:
            with self._http.stream("GET", url, params={"alt": "media"}, headers=headers) as resp:
                if resp.status_code != 200:
                    resp.read()
                    raise map_error(resp)
                with dest.open("wb") as fh:
                    for part in resp.iter_bytes():
                        fh.write(part)
        except httpx.TimeoutException as e:
            raise TransientError("timeout") from e
        except httpx.HTTPError as e:
            raise TransientError("network") from e
        return None

    def delete(self, remote_id: str) -> None:
        try:
            self._api(
                "PATCH", f"{API}/files/{remote_id}", params={"fields": "id"}, json={"trashed": True}
            )
        except NotFoundError:
            return  # already gone

    def exists(self, remote_id: str) -> bool:
        try:
            resp = self._api("GET", f"{API}/files/{remote_id}", params={"fields": "id,trashed"})
        except NotFoundError:
            return False
        return not resp.json().get("trashed", False)
