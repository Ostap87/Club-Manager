"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "medical_certificate",
        "entity.medical_certificate",
        important=True,
        title=owned("medical_certificate", "athlete_id", "athlete", "issued_on"),
        url=path("/medical/{id}"),
        medical=True,
    ),
    AuditEntity(
        "medical_certificate_upload",
        "entity.medical_certificate_upload",
        important=True,
        fields={"certificate_id": "medical.entity"},
        values={"status": choice("medical.upload.status.")},
        title=owned("medical_certificate_upload", "athlete_id", "athlete"),
        medical=True,
    ),
]
