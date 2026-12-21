"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, named, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "cabinet_announcement",
        "entity.cabinet_announcement",
        fields={"title": "messages.news.title", "body": "messages.news.body"},
        values={"audience": choice("messages.audience.")},
        title=named("cabinet_announcement", "title"),
    ),
    AuditEntity(
        "cabinet_message",
        "entity.cabinet_message",
        fields={"from_staff": "messages.field.from_staff"},
        title=owned("cabinet_message", "athlete_id", "athlete"),
    ),
]
