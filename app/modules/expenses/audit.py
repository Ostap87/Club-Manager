"""What the change log shows for this module's tables (extension point
``audit.entity``): the labels of the forms and which record an entry is about."""

from app.core.audit.labels import AuditEntity, money, named, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "expense",
        "entity.expense",
        important=True,
        values={"amount": money()},
        title=owned("expense", "category_id", "expense_category", "spent_on"),
        url=path("/expenses/{id}/edit"),
    ),
    AuditEntity(
        "expense_category",
        "entity.expense_category",
        important=True,
        fields={"is_active": "expenses.category.is_active"},
        title=named("expense_category", "name"),
    ),
]
