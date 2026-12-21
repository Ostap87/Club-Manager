"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "club_info",
        "entity.club_info",
        fields={"contacts": "clubinfo.section.contacts"},
    ),
]
