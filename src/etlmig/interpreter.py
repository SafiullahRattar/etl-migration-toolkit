"""Interpreter for the supported transformation subset: the stand-in for the legacy engine.

A mapping runs as streams of rows flowing from sources to targets. A row is a dictionary keyed
by (instance, port). Passive transformations add their output ports to the row in place, so
ports from parallel passive branches (two lookups fed by one Source Qualifier) stay on the same
row, as they do in PowerCenter. Filter and Router pass on some of the rows they receive.
Aggregator and Joiner start new rows.
"""

import itertools
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from etlmig.errors import ToolkitError
from etlmig.evaluator import evaluate, is_true
from etlmig.expression import Binary, Node, Ref, parse
from etlmig.functions import Value
from etlmig.inventory import inspect_mapping
from etlmig.model import Connector, Instance, Mapping, Repository, Transformation
from etlmig.planner import layers
from etlmig.tabular import Row, conform, read_seed

Context = dict[tuple[str, str], Value]
StreamKey = tuple[str, str | None]
Handler = Callable[[str, Transformation, Sequence[Connector]], None]


class InterpreterError(ToolkitError):
    """A mapping cannot be executed as written."""


class TableStore:
    """Tables by name: loaded by a mapping earlier in the run, or read from a seed file."""

    def __init__(self, repository: Repository, seed_dir: Path) -> None:
        self._repository = repository
        self._seed_dir = seed_dir
        self._tables: dict[str, list[Row]] = {}

    def get(self, name: str) -> list[Row]:
        if name not in self._tables:
            seed_file = self._seed_dir / f"{name}.csv"
            self._tables[name] = read_seed(seed_file, self._repository.table(name))
        return self._tables[name]

    def put(self, name: str, rows: list[Row]) -> None:
        self._tables[name] = rows


def run_mapping(
    repository: Repository, mapping: Mapping, tables: TableStore
) -> dict[str, list[Row]]:
    """Execute one mapping and return the rows it loads into each target table."""
    blockers = inspect_mapping(mapping).manual_items
    if blockers:
        first = blockers[0]
        raise InterpreterError(
            f"mapping {mapping.name} is outside the supported subset: "
            f"{first.location}: {first.detail}"
        )
    return _Run(repository, mapping, tables).execute()


def _equalities(condition: str) -> list[tuple[str, str]]:
    """The port pairs of a lookup or join condition made of equalities joined by AND."""

    def collect(node: Node) -> list[tuple[str, str]]:
        match node:
            case Binary("AND", left, right):
                return collect(left) + collect(right)
            case Binary("=", Ref(first), Ref(second)):
                return [(first, second)]
        raise InterpreterError(f"condition {condition!r} is not a list of port equalities")

    return collect(parse(condition))


class _Run:
    def __init__(self, repository: Repository, mapping: Mapping, tables: TableStore) -> None:
        self._repository = repository
        self._mapping = mapping
        self._tables = tables
        self._instances = {instance.name: instance for instance in mapping.instances}
        self._incoming: dict[str, list[Connector]] = defaultdict(list)
        for connector in mapping.connectors:
            self._incoming[connector.to_instance].append(connector)
        edges = {(c.from_instance, c.to_instance) for c in mapping.connectors}
        self._order = [name for layer in layers(self._instances, edges) for name in layer]
        self._position = {name: index for index, name in enumerate(self._order)}
        self._streams: dict[StreamKey, list[Context]] = {}
        self._sequences: dict[str, Iterator[int]] = {}
        self._loaded: dict[str, list[Row]] = defaultdict(list)

    def execute(self) -> dict[str, list[Row]]:
        handlers: dict[str, Handler] = {
            "Source Qualifier": self._source_qualifier,
            "Expression": self._expression,
            "Filter": self._filter,
            "Lookup Procedure": self._lookup,
            "Joiner": self._joiner,
            "Router": self._router,
            "Aggregator": self._aggregator,
            "Sequence": self._sequence,
        }
        for name in self._order:
            instance = self._instances[name]
            if instance.type == "SOURCE":
                rows = self._tables.get(instance.transformation_name)
                self._streams[(name, None)] = [
                    {(name, column): value for column, value in row.items()} for row in rows
                ]
            elif instance.type == "TARGET":
                self._load_target(instance, self._incoming[name])
            else:
                transformation = self._mapping.transformation(instance.transformation_name)
                handlers[transformation.type](name, transformation, self._incoming[name])
        return dict(self._loaded)

    def _error(self, where: str, problem: object) -> InterpreterError:
        return InterpreterError(f"{self._mapping.name} / {where}: {problem}")

    def _evaluate(
        self, node: Node, row: Row, where: str, group: Sequence[Row] | None = None
    ) -> Value:
        try:
            return evaluate(node, row, group)
        except ToolkitError as error:
            raise self._error(where, error) from error

    def _stream_key(self, connector: Connector) -> StreamKey:
        """The stream a connector reads: a Router has one per output group."""
        instance = self._instances[connector.from_instance]
        if instance.transformation_type != "Router":
            return (connector.from_instance, None)
        router = self._mapping.transformation(instance.transformation_name)
        port = next(p for p in router.ports if p.name == connector.from_field)
        return (connector.from_instance, port.group)

    def _rows_into(
        self, name: str, connectors: Sequence[Connector]
    ) -> Iterator[tuple[Context, Row]]:
        """Each upstream row, with the values its connectors deliver to this instance's ports.

        The rows come from the latest upstream instance in the pipeline. A Sequence Generator
        is not a stream: it hands one new value to each row that asks.
        """
        feeding = [c for c in connectors if c.from_instance not in self._sequences]
        if not feeding:
            raise self._error(name, "no rows are connected to this instance")
        latest = max(feeding, key=lambda c: self._position[c.from_instance])
        for context in self._streams[self._stream_key(latest)]:
            values: Row = {}
            drawn: dict[str, int] = {}
            for connector in connectors:
                source = connector.from_instance
                if source in self._sequences:
                    if connector.from_field != "NEXTVAL":
                        raise self._error(name, f"{source}.{connector.from_field} is not supported")
                    if source not in drawn:
                        drawn[source] = next(self._sequences[source])
                    values[connector.to_field] = drawn[source]
                elif (source, connector.from_field) in context:
                    values[connector.to_field] = context[(source, connector.from_field)]
                else:
                    port = f"{source}.{connector.from_field}"
                    raise self._error(name, f"{port} is not on the same pipeline; join it first")
            yield context, values

    @staticmethod
    def _extend(context: Context, name: str, outputs: Row) -> Context:
        context.update({(name, port): value for port, value in outputs.items()})
        return context

    def _source_qualifier(
        self, name: str, t: Transformation, connectors: Sequence[Connector]
    ) -> None:
        if t.attribute("Select Distinct") == "YES":
            raise self._error(name, "Select Distinct is not supported")
        rows = list(self._rows_into(name, connectors))
        sorted_ports = [p.name for p in t.ports[: int(t.attribute("Number Of Sorted Ports") or 0)]]

        def sort_key(item: tuple[Context, Row]) -> tuple[Value, ...]:
            key = tuple(item[1].get(port) for port in sorted_ports)
            if None in key:
                raise self._error(
                    name, "NULL in a sorted port; its position depends on the database"
                )
            return key

        if sorted_ports:
            rows.sort(key=sort_key)
        self._streams[(name, None)] = [
            self._extend(context, name, values) for context, values in rows
        ]

    def _expression(self, name: str, t: Transformation, connectors: Sequence[Connector]) -> None:
        derived = {p.name: parse(p.derived_expression) for p in t.ports if p.derived_expression}
        stream = []
        for context, values in self._rows_into(name, connectors):
            row: Row = {p.name: values.get(p.name) for p in t.ports if p.is_input}
            for port, node in derived.items():
                row[port] = self._evaluate(node, row, f"{name}.{port}")
            outputs = {p.name: row[p.name] for p in t.ports if p.is_output}
            stream.append(self._extend(context, name, outputs))
        self._streams[(name, None)] = stream

    def _filter(self, name: str, t: Transformation, connectors: Sequence[Connector]) -> None:
        condition = parse(t.attribute("Filter Condition"))
        self._streams[(name, None)] = [
            self._extend(context, name, values)
            for context, values in self._rows_into(name, connectors)
            if is_true(self._evaluate(condition, values, f"{name}.Filter Condition"))
        ]

    def _lookup(self, name: str, t: Transformation, connectors: Sequence[Connector]) -> None:
        """A connected lookup: each row gets the columns of its single match, or NULLs.

        NULL keys match NULL keys, as PowerCenter lookups do. More than one match is an
        error, because which row wins depends on cache order.
        """
        lookup_ports = {p.name for p in t.ports if p.is_lookup}
        pairs = [
            (a, b) if a in lookup_ports else (b, a)
            for a, b in _equalities(t.attribute("Lookup condition"))
        ]
        table = t.attribute("Lookup table name")
        missing = lookup_ports - {field.name for field in self._repository.table(table).fields}
        if missing:
            raise self._error(name, f"{table} has no column {', '.join(sorted(missing))}")
        index: dict[tuple[Value, ...], list[Row]] = defaultdict(list)
        for row in self._tables.get(table):
            index[tuple(row[column] for column, _ in pairs)].append(row)

        stream = []
        for context, values in self._rows_into(name, connectors):
            key = tuple(values.get(port) for _, port in pairs)
            matches = index.get(key, [])
            if len(matches) > 1:
                raise self._error(name, f"{len(matches)} rows of {table} match {key}")
            match = matches[0] if matches else {}
            outputs = {
                p.name: match.get(p.name) if p.is_lookup else values.get(p.name)
                for p in t.ports
                if p.is_output
            }
            stream.append(self._extend(context, name, outputs))
        self._streams[(name, None)] = stream

    def _joiner(self, name: str, t: Transformation, connectors: Sequence[Connector]) -> None:
        """Join the master and detail streams on equal keys. NULL keys never match."""
        master_ports = {p.name for p in t.ports if p.is_master}
        pairs = [
            (a, b) if a in master_ports else (b, a)
            for a, b in _equalities(t.attribute("Join Condition"))
        ]
        master = list(self._rows_into(name, [c for c in connectors if c.to_field in master_ports]))
        detail = self._rows_into(name, [c for c in connectors if c.to_field not in master_ports])
        join_type = t.attribute("Join Type")
        if join_type not in (
            "Normal Join",
            "Master Outer Join",
            "Detail Outer Join",
            "Full Outer Join",
        ):
            raise self._error(name, f"join type {join_type!r} is not supported")

        index: dict[tuple[Value, ...], list[int]] = defaultdict(list)
        for position, (_, values) in enumerate(master):
            key = tuple(values.get(port) for port, _ in pairs)
            if None not in key:
                index[key].append(position)

        ports = [p.name for p in t.ports if p.is_output]
        stream: list[Context] = []
        matched: set[int] = set()

        def emit(master_row: tuple[Context, Row], detail_row: tuple[Context, Row]) -> None:
            values = {**master_row[1], **detail_row[1]}
            outputs = {port: values.get(port) for port in ports}
            stream.append(self._extend({**master_row[0], **detail_row[0]}, name, outputs))

        nothing: tuple[Context, Row] = ({}, {})
        for detail_row in detail:
            positions = index.get(tuple(detail_row[1].get(port) for _, port in pairs), [])
            matched.update(positions)
            for position in positions:
                emit(master[position], detail_row)
            # A master outer join keeps every detail row, matched or not.
            if not positions and join_type in ("Master Outer Join", "Full Outer Join"):
                emit(nothing, detail_row)
        if join_type in ("Detail Outer Join", "Full Outer Join"):
            for position, master_row in enumerate(master):
                if position not in matched:
                    emit(master_row, nothing)
        self._streams[(name, None)] = stream

    def _router(self, name: str, t: Transformation, connectors: Sequence[Connector]) -> None:
        """Send each row to every group whose condition holds, or to the default group."""
        conditions = {g.name: parse(g.expression) for g in t.groups if g.expression}
        fallback = [g.name for g in t.groups if g.type == "OUTPUT/DEFAULT"]
        for group in (*conditions, *fallback):
            self._streams[(name, group)] = []

        for context, values in self._rows_into(name, connectors):
            chosen = [
                group
                for group, condition in conditions.items()
                if is_true(self._evaluate(condition, values, f"{name}.group {group}"))
            ]
            for group in chosen or fallback:
                outputs = {p.name: values.get(p.ref_field) for p in t.ports if p.group == group}
                self._streams[(name, group)].append(self._extend(context, name, outputs))

    def _aggregator(self, name: str, t: Transformation, connectors: Sequence[Connector]) -> None:
        """One row per group. A port that is not an aggregate takes the group's last row."""
        group_ports = [p.name for p in t.ports if p.group_by]
        derived = {p.name: parse(p.derived_expression) for p in t.ports if p.derived_expression}
        groups: dict[tuple[Value, ...], list[Row]] = defaultdict(list)
        for _, values in self._rows_into(name, connectors):
            groups[tuple(values.get(port) for port in group_ports)].append(values)

        stream: list[Context] = []
        for rows in groups.values():
            row = dict(rows[-1])
            for port, node in derived.items():
                row[port] = self._evaluate(node, row, f"{name}.{port}", rows)
            stream.append({(name, p.name): row.get(p.name) for p in t.ports if p.is_output})
        self._streams[(name, None)] = stream

    def _sequence(self, name: str, t: Transformation, connectors: Sequence[Connector]) -> None:
        start = int(t.attribute("Current Value") or 1)
        self._sequences[name] = itertools.count(start, int(t.attribute("Increment By") or 1))

    def _load_target(self, instance: Instance, connectors: Sequence[Connector]) -> None:
        table = self._repository.targets[instance.transformation_name]
        for _, values in self._rows_into(instance.name, connectors):
            try:
                row = {field.name: conform(values.get(field.name), field) for field in table.fields}
            except ToolkitError as error:
                raise self._error(instance.name, error) from error
            self._loaded[table.name].append(row)
