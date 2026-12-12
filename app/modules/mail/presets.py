"""Server presets for common providers. ``security``: ``ssl`` (implicit TLS),
``starttls`` or ``none`` (only for a server on the local network)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    key: str
    label_key: str
    imap_host: str
    imap_port: int
    imap_security: str
    smtp_host: str
    smtp_port: int
    smtp_security: str
    # The provider stores sent messages in "Sent" by itself (no IMAP APPEND needed).
    saves_sent: bool = False
    note_key: str | None = None


PRESETS: dict[str, Preset] = {
    p.key: p
    for p in (
        Preset(
            "gmail",
            "mail.preset.gmail",
            "imap.gmail.com",
            993,
            "ssl",
            "smtp.gmail.com",
            465,
            "ssl",
            saves_sent=True,
            note_key="mail.preset.gmail.note",
        ),
        Preset(
            "outlook",
            "mail.preset.outlook",
            "outlook.office365.com",
            993,
            "ssl",
            "smtp.office365.com",
            587,
            "starttls",
            saves_sent=True,
            note_key="mail.preset.outlook.note",
        ),
        Preset(
            "ukrnet",
            "mail.preset.ukrnet",
            "imap.ukr.net",
            993,
            "ssl",
            "smtp.ukr.net",
            465,
            "ssl",
            note_key="mail.preset.ukrnet.note",
        ),
        Preset(
            "iua",
            "mail.preset.iua",
            "imap.i.ua",
            993,
            "ssl",
            "smtp.i.ua",
            465,
            "ssl",
            note_key="mail.preset.iua.note",
        ),
        Preset("other", "mail.preset.other", "", 993, "ssl", "", 465, "ssl"),
    )
}
SECURITY = ("ssl", "starttls", "none")
