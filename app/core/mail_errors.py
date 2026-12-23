"""What went wrong with a letter, from the short code stored for it.

Both mail paths (the club's automatic letters and the mailboxes of «Електронна пошта») store
a short code, never the server's text: ``[imap_|smtp_]reason[_NNN]``, e.g. ``auth``,
``auth_535``, ``smtp_auth_534``, ``recipients_550``, ``smtp_554``, ``imap_busy``. This
module turns such a code into a :class:`MailProblem`: the category of the hint shown to the
user (``mail_error.hint.<category>``) and the technical code shown to an administrator.
Pure: no translations, no database, no modules."""

from __future__ import annotations

import re
from dataclasses import dataclass

CATEGORIES = (
    "auth",
    "auth_app_password",
    "auth_tls_required",
    "recipient",
    "sender",
    "rejected",
    "too_large",
    "busy",
    "refused",
    "timeout",
    "dns",
    "tls",
    "cert",
    "unconfirmed",
    "password",
    "network",
    "server",
    "internal",
    "attachment_missing",
)

# The reasons that keep their own category.
_PLAIN = {
    "busy": "busy",
    "refused": "refused",
    "timeout": "timeout",
    "dns": "dns",
    "tls": "tls",
    "cert": "cert",
    "unconfirmed": "unconfirmed",
    "password": "password",
    "network": "network",
    "server": "server",
    "internal": "internal",
    "recipients": "recipient",
    "recipient": "recipient",
    "sender": "sender",
    "attachment_missing": "attachment_missing",
}
# Failures the next run may get past on its own.
_TRANSIENT = {"busy", "refused", "timeout", "dns", "tls", "cert", "network"}

_CODE = re.compile(r"^(?:(imap|smtp)_)?([a-z]+(?:_[a-z]+)*)?(?:_?(\d{3}|\dxx))?$")
SAFE_CODE = re.compile(r"^[a-z0-9_]{1,40}$")

# What an administrator sees for a reason without an SMTP code.
_LABELS = {
    "refused": "connection refused",
    "timeout": "timeout",
    "dns": "DNS",
    "tls": "TLS",
    "cert": "TLS certificate",
    "unconfirmed": "unconfirmed",
    "password": "password",
    "network": "network",
    "server": "server",
    "internal": "internal",
    "recipient": "recipient",
    "sender": "sender",
    "rejected": "rejected",
    "too_large": "too large",
}


@dataclass(frozen=True)
class MailProblem:
    category: str
    stage: str | None  # "imap" | "smtp" | None
    smtp_code: int | None
    transient: bool
    code: str  # the stored code it came from

    @property
    def tech(self) -> str:
        """The technical code for an administrator: «SMTP 535», «IMAP AUTHENTICATIONFAILED».
        Built from the stored code only, so no server text can get into it."""
        if self.smtp_code is not None:
            return f"SMTP {self.smtp_code}"
        if self.stage == "imap" and self.category == "auth":
            return "IMAP AUTHENTICATIONFAILED"
        if self.stage == "imap" and self.category == "busy":
            return "IMAP UNAVAILABLE"
        label = _LABELS.get(self.category, self.category)
        return f"{self.stage.upper()} {label}" if self.stage else label


def _problem(category: str, stage: str | None, number: int | None, code: str) -> MailProblem:
    return MailProblem(category, stage, number, category in _TRANSIENT, code)


def classify(code: str | None, stage: str | None = None) -> MailProblem | None:
    """The problem of a stored code (legacy codes too); ``None`` for no code or ``ok``.
    ``stage`` is used when the code itself does not say where it failed."""
    if not code or code == "ok":
        return None
    m = _CODE.match(code.strip().lower())
    if m is None:
        return _problem("server", stage, None, code)
    prefix, reason, digits = m.groups()
    stage = prefix or stage
    number = int(digits) if digits and digits.isdigit() else None
    four = bool(digits) and digits[0] == "4"
    if reason is None and prefix == "smtp" and digits:  # smtp_554, smtp_4xx
        reason = "smtp"
    if reason == "smtp" and prefix is None and stage is None:
        stage = "smtp"
    if reason == "auth":
        if four:
            return MailProblem("busy", stage or "smtp", number, True, code)
        category = {534: "auth_app_password", 530: "auth_tls_required"}.get(number or 0, "auth")
        return _problem(category, stage or ("smtp" if number else None), number, code)
    if reason == "smtp":
        if four:
            return MailProblem("busy", "smtp", number, True, code)
        category = {554: "rejected", 552: "too_large"}.get(number or 0, "server")
        return _problem(category, "smtp", number, code)
    if reason in _PLAIN:
        if reason in ("recipients", "recipient", "sender") and number and not stage:
            stage = "smtp"
        return _problem(_PLAIN[reason], stage, number, code)
    return _problem("server", stage, number, code)


def from_send_mail(err: str | None) -> str | None:
    """The stored code of a reason of ``notifications.outgoing.send_mail``:
    ``"auth (535)"`` -> ``auth_535``, ``"smtp 554"`` -> ``smtp_554``, ``"recipient"`` ->
    ``recipients``, ``"unreachable (TimeoutError)"`` -> ``timeout``."""
    if not err:
        return None
    m = re.fullmatch(r"auth \((\d{3})\)", err)
    if m:
        return f"auth_{m.group(1)}"
    m = re.fullmatch(r"smtp (\d{3})", err)
    if m:
        return f"smtp_{m.group(1)}"
    if err == "recipient":
        return "recipients"
    if err in ("tls", "cert", "timeout", "dns", "refused"):
        return err
    m = re.fullmatch(r"unreachable \((\w+)\)(?:, may have been sent)?", err)
    if m:
        return {
            "TimeoutError": "timeout",
            "timeout": "timeout",
            "ConnectionRefusedError": "refused",
            "gaierror": "dns",
            "SSLCertVerificationError": "cert",
        }.get(m.group(1), "network")
    return "server"


def safe_code(code: str | None) -> str | None:
    """A code taken from a request: kept if it fits the grammar, otherwise ``server``."""
    if not code:
        return None
    return code if SAFE_CODE.match(code) else "server"


def format_test(imap: str | None, smtp: str | None) -> str:
    """``test_result`` of a mailbox: ``imap=<code|ok|-> smtp=<code|ok|->`` (fits 64)."""
    return f"imap={(imap or '-')[:26]} smtp={(smtp or '-')[:26]}"


def parse_test(value: str | None) -> dict[str, str | None]:
    """The two parts of a stored ``test_result``: ``{"imap": "ok"|code|None, "smtp": …}``
    (``None`` = not checked). Reads the legacy single code too: ``smtp_tls`` means IMAP
    passed; ``imap_x`` means SMTP was not tried; a bare ``auth`` names no part."""
    if not value:
        return {"imap": None, "smtp": None}
    if value.startswith("imap="):
        parts = dict(p.split("=", 1) for p in value.split() if "=" in p)
        return {k: (None if parts.get(k, "-") == "-" else parts.get(k)) for k in ("imap", "smtp")}
    if value == "ok":
        return {"imap": "ok", "smtp": "ok"}
    if value.startswith("smtp_"):
        return {"imap": "ok", "smtp": value.removeprefix("smtp_")}
    if value.startswith("imap_"):
        return {"imap": value.removeprefix("imap_"), "smtp": None}
    if value == "password":
        return {"imap": "password", "smtp": "password"}
    return {"imap": None, "smtp": None, "unknown": value}


def first_failure(parts: dict[str, str | None]) -> str | None:
    """The legacy single ``test_result`` code: the first failing part, stage-prefixed."""
    for stage in ("imap", "smtp"):
        value = parts.get(stage)
        if value and value != "ok":
            return value if value == "password" else f"{stage}_{value}"
    return parts.get("unknown")
