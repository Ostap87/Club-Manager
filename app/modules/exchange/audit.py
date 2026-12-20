"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, named, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "exchange_import",
        "entity.exchange_import",
        fields={
            "upload_id": "exchange.import.upload",
            "source_installation_id": "exchange.field.source_installation_id",
            "source_name": "exchange.field.source_name",
            "exporter_name": "exchange.import.exporter",
            "file_name": "exchange.field.file_name",
            "encrypted": "exchange.import.encrypted",
            "counts": "exchange.field.counts",
        },
        title=named("exchange_import", "file_name"),
    ),
    AuditEntity(
        "exchange_link",
        "entity.exchange_link",
        fields={
            "source_installation_id": "exchange.field.source_installation_id",
            "source_athlete_id": "exchange.field.source_athlete_id",
            "imported_at": "exchange.field.imported_at",
        },
        title=owned("exchange_link", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "exchange_preset",
        "entity.exchange_preset",
        fields={
            "name": "exchange.export.preset_name",
            "columns": "exchange.import.columns",
            "file_categories": "exchange.field.file_categories",
        },
        title=named("exchange_preset", "name"),
    ),
]
