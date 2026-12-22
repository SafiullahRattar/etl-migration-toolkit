"""Compact constructors for building small repositories in tests."""

from collections.abc import Mapping as MappingType
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from etlmig.interpreter import TableStore
from etlmig.model import (
    Connector,
    Field,
    Instance,
    Mapping,
    Port,
    Repository,
    RouterGroup,
    Table,
    Transformation,
)
from etlmig.tabular import Row


def field(name: str, datatype: str = "int", precision: int = 10, scale: int = 0) -> Field:
    return Field(name, datatype, precision, scale, nullable=True, primary_key=False)


def table(name: str, role: Literal["source", "target"], *fields: Field) -> Table:
    return Table(name, role, "Microsoft SQL Server", fields)


def port(
    name: str,
    roles: str = "INPUT/OUTPUT",
    expression: str | None = None,
    group: str | None = None,
    ref_field: str | None = None,
) -> Port:
    return Port(name, "string", frozenset(roles.split("/")), expression, False, group, ref_field)


def transformation(
    name: str,
    kind: str,
    ports: Sequence[Port],
    groups: Sequence[RouterGroup] = (),
    **attributes: str,
) -> Transformation:
    named = {key.replace("_", " "): value for key, value in attributes.items()}
    return Transformation(name, kind, tuple(ports), named, tuple(groups))


def connect(
    source: str, target: str, fields: Sequence[str] | MappingType[str, str]
) -> list[Connector]:
    """Connectors between two instances: same-named ports, or a {from: to} mapping."""
    pairs = fields.items() if isinstance(fields, MappingType) else [(f, f) for f in fields]
    return [Connector(source, from_field, target, to_field) for from_field, to_field in pairs]


def mapping(
    name: str,
    sources: Sequence[str],
    targets: Sequence[str],
    transformations: Sequence[Transformation],
    connectors: Sequence[Connector],
) -> Mapping:
    instances = [Instance(s, "SOURCE", s, "Source Definition") for s in sources]
    instances += [Instance(t, "TARGET", t, "Target Definition") for t in targets]
    instances += [Instance(t.name, "TRANSFORMATION", t.name, t.type) for t in transformations]
    return Mapping(name, "", tuple(transformations), tuple(instances), tuple(connectors))


def repository(tables: Sequence[Table], *mappings: Mapping) -> Repository:
    return Repository(
        sources={t.name: t for t in tables if t.role == "source"},
        targets={t.name: t for t in tables if t.role == "target"},
        mappings={m.name: m for m in mappings},
        workflows={},
    )


def store(repo: Repository, **tables: list[Row]) -> TableStore:
    """A table store holding the given rows, with no seed files behind it."""
    tables_store = TableStore(repo, Path("no-seed-files"))
    for name, rows in tables.items():
        tables_store.put(name, rows)
    return tables_store
