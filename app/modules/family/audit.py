"""What the change log shows for this module's tables (extension point ``audit.entity``).
Both decide who sees a child's cabinet, so their entries are kept longer."""

from app.core.audit.labels import AuditEntity, choice, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "family_invite",
        "entity.family_invite",
        important=True,
        values={"choice": choice("family.choice."), "status": choice("family.invite.status.")},
        title=owned("family_invite", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "family_relation",
        "entity.family_relation",
        important=True,
        values={"kind": choice("family.word."), "status": choice("family.status.")},
        title=owned("family_relation", "athlete_id", "athlete"),
    ),
]
