"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, joined, named, owned, path

_MAIL = {
    column: f"notifications.mail.{column}"
    for column in ("preset", "host", "port", "security", "address", "username", "sender_name")
}

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "club_mail",
        "notifications.mail.tab",
        important=True,
        fields={
            **_MAIL,
            "password_length": "notifications.field.password_length",
            "password_sealed": "notifications.mail.password",
        },
        values={
            "preset": choice("notifications.mail.preset."),
            "security": choice("notifications.mail.security."),
        },
    ),
    AuditEntity(
        "notification_pref",
        "entity.notification_pref",
        fields={
            "kinds": "notifications.me.kinds",
            "channels": "notifications.me.channels",
            "telegram_linked_at": "notifications.field.telegram_linked_at",
        },
        values={
            "kinds": joined(choice("notifications.kind.")),
            "channels": joined(choice("notifications.channel.")),
        },
        title=owned("notification_pref", "user_id", "user"),
    ),
    AuditEntity(
        "reminder_rule",
        "entity.reminder_rule",
        fields={
            "destination_ids": "notifications.field.destinations",
            "user_ids": "notifications.field.user_ids",
            "effective_from": "notifications.field.effective_from",
        },
        values={"kind": choice("notifications.kind.")},
        title=named("reminder_rule", "name"),
        url=path("/notifications/rules/{id}"),
    ),
    AuditEntity(
        "notification_destination",
        "entity.notification_destination",
        title=named("notification_destination", "name"),
    ),
]
