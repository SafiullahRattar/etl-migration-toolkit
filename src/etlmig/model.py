"""Typed model of the parts of a PowerCenter repository export that the toolkit reads."""

from dataclasses import dataclass
from typing import Literal

from etlmig.errors import ToolkitError

Kind = Literal["integer", "decimal", "string", "date"]

_INTEGER_TYPES = frozenset({"int", "integer", "smallint", "bigint", "tinyint"})
_DECIMAL_TYPES = frozenset({"decimal", "numeric"})
_NUMBER_TYPES = frozenset({"number", "number(p,s)"})
_STRING_TYPES = frozenset(
    {"char", "nchar", "varchar", "varchar2", "nvarchar", "nvarchar2", "string", "nstring"}
)
_DATE_TYPES = frozenset({"date", "datetime", "datetime2", "smalldatetime"})


class ModelError(ToolkitError):
    """The export refers to something the model cannot represent."""


@dataclass(frozen=True)
class Field:
    """A column of a source or target definition."""

    name: str
    datatype: str
    precision: int
    scale: int
    nullable: bool
    primary_key: bool

    @property
    def kind(self) -> Kind:
        """The value family the column holds, whatever the database calls its type."""
        datatype = self.datatype.lower()
        if datatype in _INTEGER_TYPES:
            return "integer"
        if datatype in _NUMBER_TYPES:
            return "decimal" if self.scale else "integer"
        if datatype in _DECIMAL_TYPES:
            return "decimal"
        if datatype in _STRING_TYPES:
            return "string"
        if datatype in _DATE_TYPES:
            return "date"
        raise ModelError(f"column {self.name}: datatype {self.datatype!r} is not supported")


@dataclass(frozen=True)
class Table:
    """A SOURCE or TARGET definition."""

    name: str
    role: Literal["source", "target"]
    database_type: str
    fields: tuple[Field, ...]

    @property
    def key_columns(self) -> tuple[str, ...]:
        return tuple(field.name for field in self.fields if field.primary_key)


@dataclass(frozen=True)
class Port:
    """A TRANSFORMFIELD: one port of a transformation."""

    name: str
    datatype: str
    roles: frozenset[str]
    expression: str | None
    group_by: bool
    group: str | None
    ref_field: str | None

    @property
    def is_input(self) -> bool:
        return "INPUT" in self.roles

    @property
    def is_output(self) -> bool:
        return "OUTPUT" in self.roles

    @property
    def is_lookup(self) -> bool:
        return "LOOKUP" in self.roles

    @property
    def is_master(self) -> bool:
        return "MASTER" in self.roles

    @property
    def derived_expression(self) -> str | None:
        """The expression of a port that computes a value instead of passing its input on."""
        if self.is_input or self.expression is None:
            return None
        return self.expression


@dataclass(frozen=True)
class RouterGroup:
    name: str
    type: str
    expression: str | None


@dataclass(frozen=True)
class Transformation:
    name: str
    type: str
    ports: tuple[Port, ...]
    attributes: dict[str, str]
    groups: tuple[RouterGroup, ...]

    def attribute(self, name: str) -> str:
        """A TABLEATTRIBUTE value, or an empty string when the export leaves it out."""
        return self.attributes.get(name, "").strip()


@dataclass(frozen=True)
class Instance:
    """An INSTANCE: a source, target or transformation placed in a mapping."""

    name: str
    type: Literal["SOURCE", "TARGET", "TRANSFORMATION"]
    transformation_name: str
    transformation_type: str


@dataclass(frozen=True)
class Connector:
    from_instance: str
    from_field: str
    to_instance: str
    to_field: str


@dataclass(frozen=True)
class Mapping:
    name: str
    description: str
    transformations: tuple[Transformation, ...]
    instances: tuple[Instance, ...]
    connectors: tuple[Connector, ...]

    def transformation(self, name: str) -> Transformation:
        for transformation in self.transformations:
            if transformation.name == name:
                return transformation
        raise ModelError(f"mapping {self.name}: no transformation named {name}")

    def _tables(self, instance_type: str) -> tuple[str, ...]:
        names = {i.transformation_name for i in self.instances if i.type == instance_type}
        return tuple(sorted(names))

    @property
    def source_tables(self) -> tuple[str, ...]:
        return self._tables("SOURCE")

    @property
    def target_tables(self) -> tuple[str, ...]:
        return self._tables("TARGET")

    @property
    def lookup_tables(self) -> tuple[str, ...]:
        names = {
            t.attribute("Lookup table name")
            for t in self.transformations
            if t.type == "Lookup Procedure"
        }
        return tuple(sorted(names - {""}))


@dataclass(frozen=True)
class Task:
    """A TASKINSTANCE of a workflow. Session tasks carry the mapping they run."""

    name: str
    type: str
    mapping_name: str | None


@dataclass(frozen=True)
class Link:
    from_task: str
    to_task: str
    condition: str


@dataclass(frozen=True)
class Workflow:
    name: str
    tasks: tuple[Task, ...]
    links: tuple[Link, ...]

    @property
    def mapping_names(self) -> tuple[str, ...]:
        return tuple(task.mapping_name for task in self.tasks if task.mapping_name)


@dataclass(frozen=True)
class Repository:
    """Everything parsed from one or more export files."""

    sources: dict[str, Table]
    targets: dict[str, Table]
    mappings: dict[str, Mapping]
    workflows: dict[str, Workflow]

    def table(self, name: str) -> Table:
        """The definition of a table, preferring the target definition when both exist."""
        table = self.targets.get(name) or self.sources.get(name)
        if table is None:
            raise ModelError(f"no source or target definition for table {name}")
        return table
