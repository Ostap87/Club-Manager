"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, named

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "report_template",
        "entity.report_template",
        fields={
            "description": "reports.template.description",
            "dataset": "reports.dataset",
            "definition": "reports.field.definition",
        },
        title=named("report_template", "name"),
    ),
]
