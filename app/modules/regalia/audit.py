"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, owned

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "athlete_title",
        "entity.athlete_title",
        values={"kind": choice("regalia.kind.")},
        title=owned("athlete_title", "athlete_id", "athlete", "name"),
    ),
    AuditEntity(
        "rank_award",
        "entity.rank_award",
        title=owned("rank_award", "athlete_id", "athlete", "awarded_on"),
    ),
    AuditEntity(
        "grading_rule",
        "entity.grading_rule",
        fields={
            column: f"regalia.field.{column}"
            for column in ("stripe_months", "stripe_trainings", "belt_months", "belt_trainings")
        },
        title=owned("grading_rule", "rank_id", "sport_rank"),
    ),
]
