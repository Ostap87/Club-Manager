"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, named, owned, path

_TOURNAMENT = {
    column: f"competitions.tfield.{column}"
    for column in (
        "name",
        "starts_on",
        "ends_on",
        "location",
        "organizer",
        "federation_id",
        "level",
        "registration_deadline",
        "member_club_id",
        "hidden",
    )
}

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "tournament",
        "entity.tournament",
        fields=_TOURNAMENT,
        values={"level": choice("competitions.level.")},
        title=named("tournament", "name"),
        url=path("/tournaments/{id}"),
    ),
    AuditEntity(
        "tournament_registration",
        "entity.tournament_registration",
        values={"status": choice("competitions.status.")},
        title=owned("tournament_registration", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "tournament_request",
        "entity.tournament_request",
        important=True,
        fields={
            "tournament_id": "entity.tournament",
            "registration_id": "entity.tournament_registration",
        },
        values={"status": choice("competitions.request.status.")},
        title=owned("tournament_request", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "competition_result",
        "entity.competition_result",
        title=owned("competition_result", "athlete_id", "athlete", "event_name"),
    ),
]
