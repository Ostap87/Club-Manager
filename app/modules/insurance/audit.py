"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "insurance_policy",
        "entity.insurance_policy",
        important=True,
        fields={
            "scan_key": "insurance.field.scan",
            "event_name": "insurance.field.event_name",
        },
        title=owned("insurance_policy", "athlete_id", "athlete", "policy_number"),
    ),
    AuditEntity(
        "insurance_policy_upload",
        "entity.insurance_policy_upload",
        important=True,
        fields={
            "policy_id": "insurance.entity.insurance_policy",
            "valid_until": "insurance.field.valid_until",
        },
        values={"status": choice("insurance.upload.status.")},
        title=owned("insurance_policy_upload", "athlete_id", "athlete"),
    ),
]
