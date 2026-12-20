"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, owned, path

_SECURITY = choice("mail.security.")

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
        },
        values={
            "provider": choice("mail.preset."),
            "imap_security": _SECURITY,
            "smtp_security": _SECURITY,
        },
        title=owned("mailbox", "owner_user_id", "user"),
        url=path("/mail/mailboxes/{id}"),
    ),
    AuditEntity(
        "mailbox_share",
        "entity.mailbox_share",
        fields={"mailbox_id": "entity.mailbox", "level": "mail.access.level"},
        values={"level": choice("mail.level.")},
        title=owned("mailbox_share", "grantee_user_id", "user"),
    ),
]
