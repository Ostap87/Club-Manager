"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, named, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "attendance_session",
        "entity.attendance_session",
        fields={"coach_user_id": "attendance.field.coach_user_id"},
        values={"marks": choice("attendance.status.")},
        title=owned("attendance_session", "discipline_id", "discipline", "held_on"),
        url=path("/attendance/sessions/{id}"),
        keyed={"marks": "athlete"},
    ),
    AuditEntity(
        "attendance_code",
        "entity.attendance_code",
        title=owned("attendance_code", "athlete_id", "athlete"),
    ),
    AuditEntity(
        "attendance_device",
        "entity.attendance_device",
        title=named("attendance_device", "name"),
    ),
]
