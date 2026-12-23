"""What the change log shows for this module's tables (extension point ``audit.entity``)."""

from app.core.audit.labels import AuditEntity, choice, money, named, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "equipment_item",
        "entity.equipment_item",
        values={
            "kind": choice("equipment.kind."),
            "condition": choice("equipment.condition."),
        },
        title=named("equipment_item", "name", "inventory_number"),
        url=path("/equipment/items/{id}"),
    ),
    AuditEntity(
        "equipment_issue",
        "entity.equipment_issue",
        important_fields=frozenset({"deposit"}),
        values={"returned_condition": choice("equipment.condition."), "deposit": money()},
        title=owned("equipment_issue", "item_id", "equipment_item", "issued_on"),
    ),
]
