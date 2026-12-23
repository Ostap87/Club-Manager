"""What the change log shows for this module's tables (extension point ``audit.entity``)."""

from app.core.audit.labels import AuditEntity, choice

ENTITIES: list[AuditEntity] = [
    AuditEntity("athlete_tag", "entity.athlete_tag", values={"color": choice("color.")}),
]
