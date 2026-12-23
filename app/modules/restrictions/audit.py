"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "restriction",
        "entity.restriction",
        important=True,
        values={"level": choice("restrictions.level.")},
        # The restriction's own title is private: the athlete names the record.
        title=owned("restriction", "athlete_id", "athlete", "since"),
        medical=True,
    ),
]
