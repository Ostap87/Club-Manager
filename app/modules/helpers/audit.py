"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.describe import contact_summary
from app.core.audit.labels import AuditEntity, choice, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "helper",
        "entity.helper",
        title=owned("helper", "owner_user_id", "user"),
        url=path("/helpers/{id}"),
        summary=contact_summary,
    ),
    AuditEntity(
        "helper_share",
        "entity.helper_share",
        important=True,
        fields={"level": "helpers.access.level"},
        values={"level": choice("helpers.level.")},
        title=owned("helper_share", "grantee_user_id", "user"),
    ),
]
