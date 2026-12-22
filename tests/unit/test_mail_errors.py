"""The mail problem classifier: a stored code (never server text) -> a category with a
hint, the part that failed and the technical code an administrator may see."""

from __future__ import annotations

import pytest

from app.core import mail_errors
from app.core.i18n import get_translator


@pytest.mark.parametrize("accepted", [True, False])
def test_quit_timeout_does_not_trigger_a_resend(
    monkeypatch: pytest.MonkeyPatch, accepted: bool
) -> None:
    import smtplib
    from unittest.mock import Mock

    from app.modules.mail.transport import MailError, ServerConfig, stdlib_sender

    smtp = Mock()
    smtp.quit.side_effect = TimeoutError
    monkeypatch.setattr(smtplib, "SMTP", lambda *args, **kwargs: smtp)
    config = ServerConfig("smtp.test", 25, "none", "user", "test")
    if accepted:
        stdlib_sender(config, "a@example.org", ["b@example.org"], b"test")
    else:
        smtp.sendmail.side_effect = smtplib.SMTPServerDisconnected
        with pytest.raises(MailError, match="unconfirmed") as exc:
            stdlib_sender(config, "a@example.org", ["b@example.org"], b"test")
        assert not exc.value.transient
    smtp.sendmail.assert_called_once()


@pytest.mark.parametrize(
    ("code", "category", "stage", "smtp_code", "tech"),
    [
        ("auth_535", "auth", "smtp", 535, "SMTP 535"),
        ("smtp_535", "server", "smtp", 535, "SMTP 535"),
        ("auth_534", "auth_app_password", "smtp", 534, "SMTP 534"),
        ("auth_530", "auth_tls_required", "smtp", 530, "SMTP 530"),
        ("auth_454", "busy", "smtp", 454, "SMTP 454"),
        ("smtp_554", "rejected", "smtp", 554, "SMTP 554"),
        ("smtp_552", "too_large", "smtp", 552, "SMTP 552"),
        ("smtp_tls", "tls", "smtp", None, None),
        ("imap_auth", "auth", "imap", None, None),
        ("timeout", "timeout", None, None, None),
        ("unconfirmed", "unconfirmed", None, None, None),
        ("password", "password", None, None, None),
    ],
)
def test_codes_are_classified(
    code: str, category: str, stage: str | None, smtp_code: int | None, tech: str | None
) -> None:
    p = mail_errors.classify(code)
    assert p is not None
    assert (p.category, p.stage, p.smtp_code) == (category, stage, smtp_code)
    if tech:
        assert p.tech == tech


def test_every_category_has_a_hint() -> None:
    t = get_translator("uk")
    for category in mail_errors.CATEGORIES:
        assert t.has(f"mail_error.hint.{category}"), category
    assert "пароль додатка" in t.gettext("mail_error.hint.auth")


def test_no_code_is_no_problem_and_unknown_text_never_leaks() -> None:
    assert mail_errors.classify(None) is None and mail_errors.classify("ok") is None
    p = mail_errors.classify("535 5.7.8 Username and Password not accepted")
    assert p is not None and p.category == "server"
    assert "Username" not in p.tech
    assert mail_errors.safe_code("auth_535") == "auth_535"
    assert mail_errors.safe_code("<b>535 bad password</b>") == "server"


def test_reasons_of_the_club_mail_sender() -> None:
    assert mail_errors.from_send_mail(None) is None
    assert mail_errors.from_send_mail("auth (535)") == "auth_535"
    assert mail_errors.from_send_mail("smtp 554") == "smtp_554"
    assert mail_errors.from_send_mail("recipient") == "recipients"
    assert mail_errors.from_send_mail("unreachable (TimeoutError)") == "timeout"
    assert mail_errors.from_send_mail("something else") == "server"


def test_both_parts_of_the_connection_test() -> None:
    stored = mail_errors.format_test("ok", "auth_535")
    assert len(stored) <= 64
    assert mail_errors.parse_test(stored) == {"imap": "ok", "smtp": "auth_535"}
    assert mail_errors.parse_test(mail_errors.format_test("imap_auth", None)) == {
        "imap": "imap_auth",
        "smtp": None,
    }
    # Legacy single codes: an SMTP failure means IMAP passed.
    assert mail_errors.parse_test("smtp_tls") == {"imap": "ok", "smtp": "tls"}
    assert mail_errors.first_failure({"imap": "ok", "smtp": "auth_535"}) == "smtp_auth_535"
    assert mail_errors.first_failure({"imap": "ok", "smtp": "ok"}) is None
