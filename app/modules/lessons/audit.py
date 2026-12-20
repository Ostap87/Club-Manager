"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, named, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "lesson",
        "entity.lesson",
        fields={
            "ref": "lessons.field.ref",
            "section_id": "lessons.field.section",
            "duration_min": "lessons.field.duration",
        },
        values={
            "provider": choice("lessons.provider."),
            "level": choice("lessons.level."),
            "audience": choice("lessons.audience."),
        },
        title=named("lesson", "title"),
        url=path("/lessons/{id}/edit"),
    ),
    AuditEntity(
        "lesson_section",
        "entity.lesson_section",
        title=named("lesson_section", "name"),
    ),
]
