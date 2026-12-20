"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "medical_certificate",
        "entity.medical_certificate",
        title=owned("medical_certificate", "athlete_id", "athlete", "issued_on"),
        url=path("/medical/{id}"),
        medical=True,
    ),
]
