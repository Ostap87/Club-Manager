"""What the change log shows for this module's tables (extension point
``audit.entity``)."""

from app.core.audit.labels import AuditEntity, choice, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "private_training",
        "entity.private_training",
        fields={"coach_user_id": "private_training.field.coach"},
        values={"status": choice("private_training.status.")},
        title=owned("private_training", "coach_user_id", "user", "held_on"),
        url=path("/private-trainings/{id}"),
    ),
    AuditEntity(
        "private_training_athlete",
        "entity.private_training_athlete",
        fields={"training_id": "entity.private_training"},
        title=owned("private_training_athlete", "athlete_id", "athlete"),
    ),
]
