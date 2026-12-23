"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "portal_link",
        "entity.portal_link",
        important=True,
        values={"relation": choice("portal.relation.")},
        title=owned("portal_link", "athlete_id", "athlete"),
    ),
]
