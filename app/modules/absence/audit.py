"""What the change log shows for this module's table (extension point ``audit.entity``)."""

from app.core.audit.labels import AuditEntity, choice, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "absence_notice",
        "entity.absence_notice",
        values={"reason": choice("absence.reason.")},
        title=owned("absence_notice", "athlete_id", "athlete", "first_on"),
    )
]
