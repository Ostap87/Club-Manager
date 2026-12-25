"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from typing import Any

from app.core.audit.labels import AuditEntity, choice, field_key, owned, path
from app.core.i18n import Translator
from app.core.storage.space import format_size

_SECURITY = choice("mail.security.")


def _fields(t: Translator, value: Any) -> str | None:
    """The settings a change touched, by their labels (``["imap_port"]`` -> «Порт IMAP»)."""
    if not isinstance(value, list | tuple):
        return None
    words = []
    for name in value:
        key = field_key("mailbox", str(name), t.has)
        words.append(t.gettext(key) if key else str(name))
    return ", ".join(words) or None


def _size(t: Translator, value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return format_size(value, t.gettext)


ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "mailbox",
        "entity.mailbox",
        fields={
            "provider": "mail.mailbox.provider",
            "imap_port": "mail.field.imap_port",
            "imap_security": "mail.field.imap_security",
            "smtp_port": "mail.field.smtp_port",
            "smtp_security": "mail.field.smtp_security",
            "sync_enabled": "mail.field.sync_enabled",
            "fields": "mail.audit.field.fields",
            "count": "mail.audit.field.count",
            "recipients": "mail.audit.field.recipients",
            "size": "mail.audit.field.size",
            "attachments": "mail.audit.field.attachments",
            "author": "mail.audit.field.author",
        },
        refs={"author": "user"},
        values={
            "provider": choice("mail.preset."),
            "imap_security": _SECURITY,
            "smtp_security": _SECURITY,
            "fields": _fields,
            "size": _size,
        },
        lists=frozenset({"fields"}),
        title=owned("mailbox", "owner_user_id", "user"),
        url=path("/mail/mailboxes/{id}"),
    ),
    AuditEntity(
        "mailbox_share",
        "entity.mailbox_share",
        important=True,
        fields={"mailbox_id": "entity.mailbox", "level": "mail.access.level"},
        values={"level": choice("mail.level.")},
        title=owned("mailbox_share", "grantee_user_id", "user"),
    ),
]
