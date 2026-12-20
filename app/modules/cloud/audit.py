"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity

# Not a table: the entries about the club's cloud copies.
ENTITIES: list[AuditEntity] = [AuditEntity("cloud", "entity.cloud")]
