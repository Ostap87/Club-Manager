"""Cloud provider interface. Implementations do network I/O and are used only from
background jobs and connect threads, never from a web request."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


class ProviderError(Exception):
    """Base error. ``code`` is a short machine code, safe for logs and the UI (no PII)."""

    code = "error"

    def __init__(self, code: str | None = None) -> None:
        super().__init__(code or self.code)
        if code:
            self.code = code


class TransientError(ProviderError):
    """Retry later (network, 429, 5xx, rate limits)."""

    code = "transient"

    def __init__(self, code: str | None = None, retry_after: float | None = None) -> None:
        super().__init__(code)
        self.retry_after = retry_after


class PermanentError(ProviderError):
    """Retrying the same request will not help (bad request, file too large...)."""

    code = "permanent"


class AuthError(ProviderError):
    """The connection is no longer authorized (revoked, expired): reconnect needed."""

    code = "auth"


class QuotaExceeded(ProviderError):
    """The cloud is full."""

    code = "quota"


class NotFoundError(ProviderError):
    code = "not_found"


@dataclass(frozen=True)
class DeviceCode:
    device_code: str
    user_code: str
    verification_url: str
    expires_in: int
    interval: int


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: float  # unix time

    def to_json(self) -> str:
        import json

        return json.dumps(
            {"a": self.access_token, "r": self.refresh_token, "e": self.expires_at},
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> Tokens:
        import json

        d = json.loads(raw)
        return cls(str(d["a"]), str(d["r"]), float(d["e"]))


class Pending(Exception):
    """Device authorization: the user has not approved yet. ``slow_down`` asks to poll
    less often."""

    def __init__(self, slow_down: bool = False) -> None:
        super().__init__("pending")
        self.slow_down = slow_down


@dataclass(frozen=True)
class UploadMeta:
    folder: tuple[str, ...]  # e.g. ("Sport Club Manager", "Club", "medical")
    name: str  # file name in the cloud (no personal data)
    mime: str = "application/octet-stream"
    description: str = ""


@dataclass(frozen=True)
class Quota:
    used: int
    total: int | None


@dataclass(frozen=True)
class RemoteFile:
    id: str
    name: str
    size: int | None = None


class CloudProvider(ABC):
    """One connected account. ``tokens`` may be refreshed during calls; read
    :attr:`tokens` afterwards and store them if :attr:`tokens_changed`."""

    name: str
    label_key: str

    @abstractmethod
    def start_device_flow(self) -> DeviceCode: ...

    @abstractmethod
    def poll_device_flow(self, device_code: str) -> Tokens:
        """Return tokens, raise :class:`Pending` while waiting, :class:`AuthError` when
        denied or expired."""

    @abstractmethod
    def connect(self, tokens: Tokens) -> None:
        """Use these tokens for the following calls."""

    @abstractmethod
    def disconnect(self) -> None:
        """Revoke the tokens at the provider (best effort)."""

    @abstractmethod
    def account_email(self) -> str | None: ...

    @abstractmethod
    def upload(self, key: str, data: bytes | Path, meta: UploadMeta) -> str:
        """Upload and return the remote id. ``key`` is the local storage key (for logs)."""

    @abstractmethod
    def download(self, remote_id: str, dest: Path | None = None) -> bytes | None:
        """Bytes, or written to ``dest`` (then returns None)."""

    @abstractmethod
    def delete(self, remote_id: str) -> None: ...

    @abstractmethod
    def exists(self, remote_id: str) -> bool: ...

    @abstractmethod
    def list_files(self, folder: tuple[str, ...]) -> list[RemoteFile]:
        """Files (not folders) in a folder; empty when the folder does not exist."""

    @abstractmethod
    def quota(self) -> Quota: ...

    @property
    @abstractmethod
    def tokens(self) -> Tokens | None: ...

    tokens_changed: bool = False
