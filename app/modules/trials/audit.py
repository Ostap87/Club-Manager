"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, money, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "trial",
        "entity.trial",
        important_fields=frozenset({"consent_at", "price"}),
        fields={
            "first_contact_on": "trials.field.first_contact",
            "price": "trials.option.price",
            "possible_duplicate": "trials.duplicate",
            "request_data": "trials.field.request_data",
            "consent_at": "trials.field.consent",
            "link_id": "trials.links.open",
            "ip_hash": "trials.field.ip_hash",
        },
        values={
            "status": choice("trials.status."),
            "source": choice("trials.source."),
            "price": money(),
        },
        title=owned("trial", "athlete_id", "athlete", "trial_date"),
        url=path("/trials/{id}"),
    ),
    AuditEntity(
        "trial_link",
        "entity.trial_link",
        fields={"token": "trials.field.token"},
        title=owned("trial_link", "member_club_id", "member_club"),
    ),
]
