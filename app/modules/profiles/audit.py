"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.describe import contact_summary
from app.core.audit.labels import AuditEntity, choice, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "user_profile",
        "entity.user_profile",
        values={"preferred_channel": choice("profiles.channel.")},
        title=owned("user_profile", "user_id", "user"),
        summary=contact_summary,
    ),
    AuditEntity(
        "coach_assignment",
        "entity.coach_assignment",
        title=owned("coach_assignment", "user_id", "user"),
        url=path("/admin/coaches/{id}"),
    ),
]
