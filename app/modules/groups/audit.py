"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, named, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "training_group",
        "entity.training_group",
        title=named("training_group", "name"),
        url=path("/schedule/groups/{id}"),
    ),
    AuditEntity(
        "training_group_member",
        "entity.training_group_member",
        title=owned("training_group_member", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "training_group_waitlist",
        "entity.training_group_waitlist",
        fields={
            "added_on": "training_group_waitlist.field.added_on",
            "outcome": "training_group_waitlist.field.outcome",
        },
        title=owned("training_group_waitlist", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "training_plan",
        "entity.training_plan",
        fields={
            "week_start": "groups.field.week_start",
            "theme": "groups.plan.field.theme",
            "content": "groups.plan.field.content",
        },
        title=owned("training_plan", "group_id", "training_group", "week_start"),
    ),
    AuditEntity(
        "training_session_change",
        "entity.training_session_change",
        values={"kind": choice("groups.change.kind.")},
        title=owned("training_session_change", "group_id", "training_group", "held_on"),
    ),
    AuditEntity(
        "training_slot",
        "entity.training_slot",
        values={"weekday": choice("groups.weekday.")},
        title=owned("training_slot", "group_id", "training_group", "starts_at"),
    ),
]
