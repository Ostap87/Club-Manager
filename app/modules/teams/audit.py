"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, named, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "team",
        "entity.team",
        values={"status": choice("teams.status.")},
        title=named("team", "name"),
        url=path("/teams/{id}"),
    ),
    AuditEntity(
        "team_leg",
        "entity.team_leg",
        fields={
            "team_id": "entity.team",
            "members": "teams.audit.members",
            "staff": "teams.audit.staff",
        },
        refs={"members": "team_member", "staff": "team_staff"},
        lists=frozenset({"members", "staff"}),
        values={"kind": choice("teams.leg_kind."), "transport": choice("teams.transport.")},
        title=owned("team_leg", "team_id", "team", "title"),
    ),
    AuditEntity(
        "team_member",
        "entity.team_member",
        fields={"team_id": "entity.team"},
        values={
            "role": choice("teams.member_role."),
            "status": choice("teams.member_status."),
        },
        title=owned("team_member", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "team_staff",
        "entity.team_staff",
        fields={"team_id": "entity.team"},
        values={"role": choice("teams.staff_role.")},
        title=owned("team_staff", "team_id", "team", "name"),
    ),
]
