"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "insurance_policy",
        "entity.insurance_policy",
        important=True,
        fields={"scan_key": "insurance.field.scan"},
        title=owned("insurance_policy", "athlete_id", "athlete", "policy_number"),
    ),
]
