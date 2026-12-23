"""The dashboard only reports on mailboxes shared with the viewer."""

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.i18n import get_translator
from app.modules.mail.models import Mailbox, MailOutbox
from tests.conftest import Seed


def test_mail_widget_waiting_and_private_status(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    box = Mailbox(
        club_id=seed.club.id,
        owner_user_id=seed.admin.id,
        display_name="Widget mailbox",
        address="widget@example.org",
        imap_host="imap.example.org",
        smtp_host="smtp.example.org",
        username="widget",
        status="auth",
        last_sync_at=datetime(2025, 8, 17, tzinfo=UTC),
        password_blob="never-in-dashboard",
    )
    db.add(box)
    db.flush()
    for state in ("queued", "sending", "sent", "error"):
        db.add(MailOutbox(club_id=seed.club.id, mailbox_id=box.id, status=state))
    db.commit()
    page = admin_client.get("/").text
    widget = page.split("data-mail-widget>", 1)[1].split("</ul>", 1)[0]
    gettext = get_translator("uk").gettext
    assert gettext("mail_error.hint.auth") in widget
    assert gettext("mail.status.queued_count", n=2) in widget
    assert "2025" in widget and "never-in-dashboard" not in page
    assert "Widget mailbox" not in coach_client.get("/?home=1").text
    box.status = "ok"
    box.test_status = "error"
    box.test_result = "imap=ok smtp=timeout"
    db.commit()
    widget = admin_client.get("/").text.split("data-mail-widget>", 1)[1].split("</ul>", 1)[0]
    assert gettext("mail_error.hint.timeout") in widget
