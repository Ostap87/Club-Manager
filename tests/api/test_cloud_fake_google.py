"""In-memory Google OAuth + Drive v3 server for httpx.MockTransport (test helper, no tests)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx

ACCESS = "ya29.access-token-SECRET"
REFRESH = "1//refresh-token-SECRET"


@dataclass
class FakeGoogle:
    approved: bool = False  # the user approved the device code
    denied: bool = False
    slow_down_once: bool = False
    drop_ranges: int = 0  # answer this many chunks with 308 and no Range (nothing received)
    revoked: bool = False  # the user removed the app's access in the Google account
    quota_limit: int | None = 15 * 1024**3
    quota_usage: int = 1024**3
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    fail_next: list[tuple[int, dict[str, Any], dict[str, str]]] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    access_token: str = ACCESS
    refreshes: int = 0
    revokes: int = 0
    _next: int = 0
    _sessions: dict[str, dict[str, Any]] = field(default_factory=dict)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _id(self) -> str:
        self._next += 1
        return f"f{self._next:04d}"

    def _form(self, request: httpx.Request) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        host, path = url.host, url.path
        if host == "oauth2.googleapis.com":
            return self._oauth(path, self._form(request))
        if self.fail_next:
            status, body, headers = self.fail_next.pop(0)
            return httpx.Response(status, json=body, headers=headers)
        # Removing the app in the Google account kills the access token at once (seen live).
        if self.revoked or request.headers.get("Authorization") != f"Bearer {self.access_token}":
            return httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
        if path == "/drive/v3/about":
            q: dict[str, Any] = {"usage": str(self.quota_usage)}
            if self.quota_limit:
                q["limit"] = str(self.quota_limit)
            return httpx.Response(
                200, json={"user": {"emailAddress": "club@example.org"}, "storageQuota": q}
            )
        if path == "/drive/v3/files" and request.method == "GET":
            query = url.params.get("q", "")
            if "mimeType != " in query:  # list the files of a folder
                listed = [
                    {"id": fid, "name": f["name"], "size": str(len(f["data"]))}
                    for fid, f in self.files.items()
                    if not f.get("folder")
                    and f"'{f['parent']}' in parents" in query
                    and not f.get("trashed")
                ]
                return httpx.Response(200, json={"files": listed})
            found = [
                {"id": fid}
                for fid, f in self.files.items()
                if f.get("folder")
                and f"name = '{f['name']}'" in query
                and f"'{f['parent']}' in parents" in query
                and not f.get("trashed")
            ]
            return httpx.Response(200, json={"files": found})
        if path == "/drive/v3/files" and request.method == "POST":
            body = json.loads(request.content)
            fid = self._id()
            self.files[fid] = {"name": body["name"], "parent": body["parents"][0], "folder": True}
            return httpx.Response(200, json={"id": fid})
        if path == "/upload/drive/v3/files":
            kind = url.params.get("uploadType")
            if kind == "multipart":
                raw = request.content
                meta_start = raw.index(b"{")
                meta_end = raw.index(b"}\r\n") + 1
                meta = json.loads(raw[meta_start:meta_end])
                data_start = raw.index(b"\r\n\r\n", meta_end) + 4
                data = raw[data_start : raw.rindex(b"\r\n--")]
                fid = self._id()
                self.files[fid] = {"name": meta["name"], "parent": meta["parents"][0], "data": data}
                return httpx.Response(200, json={"id": fid})
            if kind == "resumable":
                meta = json.loads(request.content)
                sid = f"s{len(self._sessions)}"
                self._sessions[sid] = {
                    "meta": meta,
                    "data": b"",
                    "size": int(request.headers["X-Upload-Content-Length"]),
                }
                return httpx.Response(
                    200, headers={"Location": f"https://www.googleapis.com/upload/session/{sid}"}
                )
        if path.startswith("/upload/session/"):
            sid = path.rsplit("/", 1)[-1]
            sess = self._sessions[sid]
            if self.drop_ranges:
                self.drop_ranges -= 1
                if not sess["data"]:
                    return httpx.Response(308)
                return httpx.Response(308, headers={"Range": f"bytes=0-{len(sess['data']) - 1}"})
            sess["data"] += request.content
            if len(sess["data"]) < sess["size"]:
                return httpx.Response(308, headers={"Range": f"bytes=0-{len(sess['data']) - 1}"})
            fid = self._id()
            self.files[fid] = {
                "name": sess["meta"]["name"],
                "parent": sess["meta"]["parents"][0],
                "data": sess["data"],
            }
            return httpx.Response(200, json={"id": fid})
        if path.startswith("/drive/v3/files/"):
            fid = path.rsplit("/", 1)[-1]
            f = self.files.get(fid)
            if f is None:
                return httpx.Response(404, json={"error": {"errors": [{"reason": "notFound"}]}})
            if request.method == "PATCH":
                f["trashed"] = json.loads(request.content).get("trashed", False)
                return httpx.Response(200, json={"id": fid})
            if url.params.get("alt") == "media":
                return httpx.Response(200, content=f["data"])
            return httpx.Response(200, json={"id": fid, "trashed": f.get("trashed", False)})
        return httpx.Response(400, json={"error": "unexpected"})

    def _oauth(self, path: str, form: dict[str, str]) -> httpx.Response:
        if path == "/device/code":
            return httpx.Response(
                200,
                json={
                    "device_code": "DEVICE-CODE-SECRET",
                    "user_code": "ABC-DEF-GHIJ",  # Google's real format: XXX-XXX-XXXX
                    "verification_url": "https://www.google.com/device",
                    "expires_in": 1800,
                    "interval": 5,
                },
            )
        if path == "/revoke":
            self.revokes += 1
            # Real Google answers 400 when the user already removed the app's access.
            return httpx.Response(400 if self.revoked else 200)
        grant = form.get("grant_type", "")
        if grant.endswith("device_code"):
            if self.denied:
                return httpx.Response(428, json={"error": "access_denied"})
            if self.slow_down_once:
                self.slow_down_once = False
                return httpx.Response(428, json={"error": "slow_down"})
            if not self.approved:
                return httpx.Response(428, json={"error": "authorization_pending"})
            return httpx.Response(
                200,
                json={
                    "access_token": self.access_token,
                    "refresh_token": REFRESH,
                    "expires_in": 3599,
                    "scope": "https://www.googleapis.com/auth/drive.file",
                    "token_type": "Bearer",
                },
            )
        if grant == "refresh_token":
            if self.revoked or form.get("refresh_token") != REFRESH:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.refreshes += 1
            self.access_token = f"{ACCESS}-{self.refreshes}"
            return httpx.Response(200, json={"access_token": self.access_token, "expires_in": 3599})
        return httpx.Response(400, json={"error": "unsupported_grant_type"})
