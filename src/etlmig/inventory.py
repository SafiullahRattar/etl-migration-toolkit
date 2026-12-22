"""Inventory of a repository: what each mapping contains, how complex it is, and what in it
needs a person because the toolkit cannot interpret it."""

from collections import Counter
from dataclasses import asdict, dataclass

from etlmig.evaluator import problems
from etlmig.expression import Call, ExpressionError, Ref, parse, walk
from etlmig.functions import AGGREGATE_FUNCTIONS, LAZY_FUNCTIONS, SCALAR_FUNCTIONS
from etlmig.model import Mapping, Repository, Transformation

# Transformation types the baseline interpreter executes, with their complexity weight.
SUPPORTED_TRANSFORMATIONS: dict[str, int] = {
    "Source Qualifier": 1,
    "Expression": 1,
    "Filter": 1,
    "Sequence": 1,
    "Lookup Procedure": 3,
    "Aggregator": 3,
    "Router": 3,
    "Joiner": 4,
}
SUPPORTED_FUNCTIONS = frozenset({*SCALAR_FUNCTIONS, *AGGREGATE_FUNCTIONS, *LAZY_FUNCTIONS})
UNSUPPORTED_TRANSFORMATION_WEIGHT = 5
MANUAL_ITEM_WEIGHT = 5
MEDIUM_FROM = 11
HIGH_FROM = 21

_SQL_ATTRIBUTES = (
    "Sql Query",
    "User Defined Join",
    "Source Filter",
    "Pre SQL",
    "Post SQL",
    "Lookup Sql Override",
    "Lookup Source Filter",
)
_EXPRESSION_ATTRIBUTES = (
    "Filter Condition",
    "Join Condition",
    "Lookup condition",
    "Update Strategy Expression",
)
_RUN_TIME_VARIABLES = frozenset({"SYSDATE", "SESSSTARTTIME"})
_ORCHESTRATION_TASKS = frozenset({"Start", "Session"})


@dataclass(frozen=True)
class ExpressionUse:
    """One expression or condition, and where it sits."""

    transformation: str
    port: str
    text: str
    functions: tuple[str, ...]


@dataclass(frozen=True)
class ManualItem:
    """Something a person has to migrate by hand."""

    location: str
    category: str
    detail: str


@dataclass(frozen=True)
class TransformationSummary:
    name: str
    type: str
    ports: int


@dataclass(frozen=True)
class MappingInventory:
    name: str
    description: str
    sources: tuple[str, ...]
    lookups: tuple[str, ...]
    targets: tuple[str, ...]
    transformations: tuple[TransformationSummary, ...]
    expressions: tuple[ExpressionUse, ...]
    manual_items: tuple[ManualItem, ...]
    complexity: int

    @property
    def band(self) -> str:
        if self.complexity >= HIGH_FROM:
            return "High"
        return "Medium" if self.complexity >= MEDIUM_FROM else "Low"


@dataclass(frozen=True)
class Inventory:
    mappings: tuple[MappingInventory, ...]
    workflow_items: tuple[ManualItem, ...]

    def mapping(self, name: str) -> MappingInventory:
        return next(mapping for mapping in self.mappings if mapping.name == name)

    @property
    def manual_items(self) -> tuple[ManualItem, ...]:
        items = [item for mapping in self.mappings for item in mapping.manual_items]
        return (*items, *self.workflow_items)

    @property
    def function_uses(self) -> Counter[str]:
        return Counter(
            function
            for mapping in self.mappings
            for expression in mapping.expressions
            for function in expression.functions
        )

    def to_json(self) -> dict[str, object]:
        return {
            "mappings": [{**asdict(mapping), "band": mapping.band} for mapping in self.mappings],
            "workflow_items": [asdict(item) for item in self.workflow_items],
        }


def build_inventory(repository: Repository) -> Inventory:
    mappings = tuple(inspect_mapping(m) for _, m in sorted(repository.mappings.items()))
    workflow_items = tuple(
        ManualItem(
            location=f"{workflow.name} / {task.name}",
            category="Workflow task",
            detail=f"{task.type} task has to be rebuilt in the new orchestrator",
        )
        for _, workflow in sorted(repository.workflows.items())
        for task in workflow.tasks
        if task.type not in _ORCHESTRATION_TASKS
    )
    return Inventory(mappings, workflow_items)


def inspect_mapping(mapping: Mapping) -> MappingInventory:
    """Inventory one mapping: its expressions, manual attention items and complexity."""
    expressions: list[ExpressionUse] = []
    manual_items: list[ManualItem] = []
    complexity = 0

    for transformation in mapping.transformations:
        where = f"{mapping.name} / {transformation.name}"
        weight = SUPPORTED_TRANSFORMATIONS.get(transformation.type)
        if weight is None:
            weight = UNSUPPORTED_TRANSFORMATION_WEIGHT
            detail = f"{transformation.type} transformation is not interpreted"
            manual_items.append(ManualItem(where, "Unsupported transformation", detail))
        complexity += weight

        for attribute in _SQL_ATTRIBUTES:
            if sql := transformation.attribute(attribute):
                detail = f"{attribute}: {sql}"
                manual_items.append(ManualItem(where, "SQL override", detail))

        for port, text in _expressions(transformation):
            functions, items = _inspect(f"{where}.{port}", text)
            expressions.append(ExpressionUse(transformation.name, port, text, functions))
            manual_items.extend(items)

    complexity += len(expressions) + MANUAL_ITEM_WEIGHT * len(manual_items)
    return MappingInventory(
        name=mapping.name,
        description=mapping.description,
        sources=mapping.source_tables,
        lookups=mapping.lookup_tables,
        targets=mapping.target_tables,
        transformations=tuple(
            TransformationSummary(t.name, t.type, len(t.ports)) for t in mapping.transformations
        ),
        expressions=tuple(expressions),
        manual_items=tuple(manual_items),
        complexity=complexity,
    )


def _expressions(transformation: Transformation) -> list[tuple[str, str]]:
    """Every derived port expression, condition and router group filter, with its label."""
    found = [
        (port.name, port.derived_expression)
        for port in transformation.ports
        if port.derived_expression
    ]
    found += [
        (attribute, transformation.attribute(attribute))
        for attribute in _EXPRESSION_ATTRIBUTES
        if transformation.attribute(attribute)
    ]
    found += [
        (f"group {group.name}", group.expression)
        for group in transformation.groups
        if group.expression
    ]
    return found


def _inspect(location: str, text: str) -> tuple[tuple[str, ...], list[ManualItem]]:
    """The functions an expression calls, and the reasons it cannot be interpreted."""
    try:
        tree = parse(text)
    except ExpressionError as error:
        return (), [ManualItem(location, "Unparsed expression", str(error))]

    nodes = list(walk(tree))
    functions = tuple(dict.fromkeys(n.function for n in nodes if isinstance(n, Call)))
    items = [ManualItem(location, "Unsupported function", problem) for problem in problems(tree)]
    for name in sorted({n.name.upper() for n in nodes if isinstance(n, Ref)} & _RUN_TIME_VARIABLES):
        detail = f"{name} changes on every run, so its column cannot be reconciled"
        items.append(ManualItem(location, "Run-time variable", detail))
    return functions, items
