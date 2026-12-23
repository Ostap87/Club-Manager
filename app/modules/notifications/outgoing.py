"""The club's outgoing mail: one place for reminders (e-mail channel) and for the core's
own letters (password reset, through the ``core.mailer`` extension point).

Where the settings come from, in this order:

1. ``SCM_NOTIFY_SMTP_*`` in the server's environment (``.env``), when
   ``SCM_NOTIFY_SMTP_HOST`` and ``SCM_NOTIFY_SMTP_FROM`` are set: the page is read-only.
2. The club's row in ``club_mail``, entered by an administrator on
   Settings -> "Автоматичні листи". The password is sealed (Fernet, key derived by HKDF from
   the application secret, like 2FA secrets and mailbox passwords) and never shown.

Dry run (``SCM_NOTIFY_DRY_RUN``, on by default in ``dev`` / ``test``) writes one line to
the log instead of sending: no address, no subject, no text.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import smtplib
import ssl
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.modules.notifications.models import ClubMail
from app.modules.notifications.settings import NotifySettings, get_notify_settings

log = logging.getLogger("scm.notifications")

SECURITY = ("starttls", "ssl", "none")


@dataclass(frozen=True)
class Preset:
    key: str
    host: str
    port: int
    security: str


PRESETS: dict[str, Preset] = {
    p.key: p
    for p in (
        Preset("gmail", "smtp.gmail.com", 587, "starttls"),
        Preset("outlook", "smtp-mail.outlook.com", 587, "starttls"),
        Preset("ukrnet", "smtp.ukr.net", 465, "ssl"),
        Preset("custom", "", 587, "starttls"),
    )
}

# ---- the password at rest -----------------------------------------------------------------

_PREFIX = "n1:"


class PasswordUnreadable(Exception):
    """The stored password cannot be decrypted (the application secret changed)."""


def _fernet(app_secret: str, *, info: bytes = b"scm-club-mail-password-v1") -> Fernet:
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(
        app_secret.encode()
    )
    return Fernet(base64.urlsafe_b64encode(key))


def seal(password: str, app_secret: str) -> str:
    return _PREFIX + _fernet(app_secret).encrypt(password.encode()).decode()


def unseal(stored: str | None, app_secret: str) -> str:
    if not stored or not stored.startswith(_PREFIX):
        raise PasswordUnreadable()
    try:
        return _fernet(app_secret).decrypt(stored[len(_PREFIX) :].encode()).decode()
    except InvalidToken as e:
        raise PasswordUnreadable() from e


# ---- the settings in effect ---------------------------------------------------------------


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str
    sender: str  # the From header
    username: str | None
    password: str | None
    timeout: int = 20
    source: str = "page"  # "page" | "env"

    def __repr__(self) -> str:  # never the password, also not in a traceback
        return f"SmtpConfig({self.host}:{self.port}, {self.security}, source={self.source})"


def env_config(ns: NotifySettings) -> SmtpConfig | None:
    if not ns.smtp_configured:
        return None
    assert ns.smtp_host and ns.smtp_from
    return SmtpConfig(
        host=ns.smtp_host,
        port=ns.smtp_port,
        security=ns.smtp_tls,
        sender=ns.smtp_from,
        username=ns.smtp_user,
        password=ns.smtp_password.get_secret_value() if ns.smtp_password else None,
        timeout=ns.smtp_timeout,
        source="env",
    )


def club_row(session: Session, club_id: str) -> ClubMail | None:
    return session.scalar(
        select(ClubMail).where(ClubMail.club_id == club_id, ClubMail.deleted_at.is_(None))
    )


def page_config(row: ClubMail | None, app_secret: str, timeout: int = 20) -> SmtpConfig | None:
    if row is None or not row.is_active or not row.host or not row.address:
        return None
    password = None
    if row.password_sealed:
        try:
            password = unseal(row.password_sealed, app_secret)
        except PasswordUnreadable:
            return None
    sender = formataddr((row.sender_name, row.address)) if row.sender_name else row.address
    return SmtpConfig(
        host=row.host,
        port=row.port,
        security=row.security,
        sender=sender,
        username=row.username or row.address,
        password=password,
        timeout=timeout,
    )


def config_for(
    session: Session,
    club_id: str,
    ns: NotifySettings | None = None,
    settings: Settings | None = None,
) -> SmtpConfig | None:
    ns = ns or get_notify_settings()
    env = env_config(ns)
    if env is not None:
        return env
    settings = settings or get_settings()
    return page_config(club_row(session, club_id), settings.resolved_secret_key(), ns.smtp_timeout)


# ---- sending -----------------------------------------------------------------------------

SmtpFactory = Callable[[SmtpConfig], Any]


def default_smtp(c: SmtpConfig) -> Any:
    if c.security == "ssl":
        return smtplib.SMTP_SSL(
            c.host, c.port, timeout=c.timeout, context=ssl.create_default_context()
        )
    smtp = smtplib.SMTP(c.host, c.port, timeout=c.timeout)
    if c.security == "starttls":
        smtp.starttls(context=ssl.create_default_context())
    return smtp


# The end of the reason when the connection broke after the letter was handed over.
MAYBE_SENT = "may have been sent"


def send_mail(
    c: SmtpConfig, to: str, subject: str, text: str, factory: SmtpFactory | None = None
) -> str | None:
    """Send one plain-text message. Returns None, or a short reason without the
    password, the address or the text."""
    mail = EmailMessage()
    mail["Subject"] = subject
    mail["From"] = c.sender
    mail["To"] = to
    mail.set_content(text)
    handed_over = False
    try:
        smtp = (factory or default_smtp)(c)
        try:
            if c.username and c.password:  # a local relay without a password: no AUTH
                smtp.login(c.username, c.password)
            handed_over = True
            smtp.send_message(mail)
        finally:
            with contextlib.suppress(smtplib.SMTPException, OSError):
                smtp.quit()
    except smtplib.SMTPRecipientsRefused:
        return "recipient"
    except smtplib.SMTPNotSupportedError as e:
        # Raised before anything is sent: the server does not take such an address.
        return "recipient" if handed_over else f"unreachable ({type(e).__name__})"
    except smtplib.SMTPAuthenticationError as e:
        return f"auth ({e.smtp_code})"
    except smtplib.SMTPResponseException as e:
        return f"smtp {e.smtp_code}"
    except ssl.SSLError:
        return "tls"
    except (smtplib.SMTPException, OSError) as e:
        reason = f"unreachable ({type(e).__name__})"
        return f"{reason}, {MAYBE_SENT}" if handed_over else reason
    return None


# What a dry run "sent", kept only while SCM_ENV=test, so tests can follow a link.
TEST_OUTBOX: deque[tuple[str, str, str]] = deque(maxlen=50)


class ClubMailer:
    """The ``core.mailer`` contribution of this module."""

    def __init__(self, factory: SmtpFactory | None = None) -> None:
        self.factory = factory

    def configured(self, session: Session, settings: Settings, club_id: str) -> bool:
        return config_for(session, club_id, settings=settings) is not None

    def send(
        self, session: Session, settings: Settings, club_id: str, to: str, subject: str, text: str
    ) -> bool:
        ns = get_notify_settings()
        config = config_for(session, club_id, ns, settings)
        if config is None:
            return False
        if ns.is_dry_run(settings.env):
            log.info("Dry run: a letter of the application written to the log instead of sending")
            if settings.env == "test":
                TEST_OUTBOX.append((to, subject, text))
            return True
        error = send_mail(config, to, subject, text, self.factory)
        if error:
            log.warning("A letter of the application was not sent: %s", error)
            return False
        return True


MAILER = ClubMailer()
