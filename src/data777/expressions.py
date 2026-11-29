"""FiftyOne-style ViewField (`F`) expression builder that compiles cleanly into DATA777 Predicates."""

from __future__ import annotations

from typing import Any

from .filters import Predicate


class ViewExpression:
    """Represents one or more AND-combined Predicates built from `F("field")` expressions."""

    def __init__(self, predicates: list[Predicate]):
        self.predicates = predicates

    def __and__(self, other: "ViewExpression") -> "ViewExpression":
        return ViewExpression(self.predicates + other.predicates)

    def to_predicates(self) -> list[Predicate]:
        return list(self.predicates)


class F:
    """FiftyOne-inspired field expression builder.

    Examples:
        F("width") >= 1024
        (F("label") == "car") & (F("confidence") > 0.7)
        F("tags").contains("hard_case")
    """

    def __init__(self, name: str):
        self.name = name

    def __eq__(self, other: Any) -> ViewExpression:  # type: ignore[override]
        return ViewExpression([Predicate(field=self.name, op="eq", value=other)])

    def __ne__(self, other: Any) -> ViewExpression:  # type: ignore[override]
        return ViewExpression([Predicate(field=self.name, op="neq", value=other)])

    def __gt__(self, other: Any) -> ViewExpression:
        return ViewExpression([Predicate(field=self.name, op="gt", value=other)])

    def __ge__(self, other: Any) -> ViewExpression:
        return ViewExpression([Predicate(field=self.name, op="gte", value=other)])

    def __lt__(self, other: Any) -> ViewExpression:
        return ViewExpression([Predicate(field=self.name, op="lt", value=other)])

    def __le__(self, other: Any) -> ViewExpression:
        return ViewExpression([Predicate(field=self.name, op="lte", value=other)])

    def is_in(self, values: list[Any]) -> ViewExpression:
        return ViewExpression([Predicate(field=self.name, op="in", value=list(values))])

    def contains(self, values: str | list[str], all_values: bool = True) -> ViewExpression:
        items = [values] if isinstance(values, str) else list(values)
        return ViewExpression([Predicate(field=self.name, op="all" if all_values else "any", value=items)])
