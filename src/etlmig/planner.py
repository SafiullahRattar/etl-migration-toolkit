"""Dependency graph across mappings and workflows, and a migration sequence in waves.

A mapping depends on another when it reads or looks up a table the other loads, or when its
session follows the other's session in a workflow. Waves are the layers of a topological
sort: everything in a wave can be migrated once the earlier waves are done.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass

from etlmig.errors import ToolkitError
from etlmig.model import Repository, Workflow


class CycleError(ToolkitError):
    """The dependencies loop, so no migration order exists."""

    def __init__(self, cycle: list[str]) -> None:
        super().__init__("dependency cycle: " + " -> ".join(cycle))
        self.cycle = cycle


@dataclass(frozen=True)
class Dependency:
    """Why one mapping must come after another: kind is source, lookup or workflow, and via
    names the table or the workflow that links them."""

    upstream: str
    downstream: str
    kind: str
    via: str

    @property
    def reason(self) -> str:
        if self.kind == "workflow":
            return f"session order in {self.via}"
        return f"{self.via} is read as a {self.kind}"


@dataclass(frozen=True)
class Plan:
    waves: tuple[tuple[str, ...], ...]
    dependencies: tuple[Dependency, ...]
    workflow_order: tuple[str, ...]
    workflow_dependencies: tuple[tuple[str, str], ...]
    external_tables: tuple[str, ...]

    @property
    def sequence(self) -> tuple[str, ...]:
        """Every mapping, in an order that respects all dependencies."""
        return tuple(mapping for wave in self.waves for mapping in wave)

    def upstream_of(self, mapping: str) -> tuple[str, ...]:
        names = {d.upstream for d in self.dependencies if d.downstream == mapping}
        return tuple(sorted(names))

    def to_json(self) -> dict[str, object]:
        return {
            "waves": [
                {"wave": number, "mappings": list(wave)}
                for number, wave in enumerate(self.waves, start=1)
            ],
            "dependencies": [asdict(dependency) for dependency in self.dependencies],
            "workflow_order": list(self.workflow_order),
            "workflow_dependencies": [list(pair) for pair in self.workflow_dependencies],
            "external_tables": list(self.external_tables),
        }


def layers(nodes: Iterable[str], edges: Iterable[tuple[str, str]]) -> tuple[tuple[str, ...], ...]:
    """Topological layers of a graph given as (upstream, downstream) edges."""
    upstream: dict[str, set[str]] = {node: set() for node in nodes}
    for before, after in edges:
        upstream[after].add(before)

    result: list[tuple[str, ...]] = []
    remaining = set(upstream)
    while remaining:
        ready = sorted(node for node in remaining if not upstream[node] & remaining)
        if not ready:
            raise CycleError(_find_cycle(remaining, upstream))
        result.append(tuple(ready))
        remaining -= set(ready)
    return tuple(result)


def _find_cycle(remaining: set[str], upstream: dict[str, set[str]]) -> list[str]:
    """Walk upstream from any stuck node until one repeats; that loop is a cycle."""
    path = [min(remaining)]
    while True:
        previous = min(upstream[path[-1]] & remaining)
        if previous in path:
            loop = path[path.index(previous) :]
            return [*reversed(loop), loop[-1]]
        path.append(previous)


def build_plan(repository: Repository) -> Plan:
    loaders: dict[str, list[str]] = defaultdict(list)
    for mapping in repository.mappings.values():
        for table in mapping.target_tables:
            loaders[table].append(mapping.name)

    dependencies: set[Dependency] = set()
    external: set[str] = set()
    for mapping in repository.mappings.values():
        reads = [(table, "source") for table in mapping.source_tables]
        reads += [(table, "lookup") for table in mapping.lookup_tables]
        for table, kind in reads:
            if table not in loaders:
                external.add(table)
            for loader in loaders[table]:
                if loader != mapping.name:
                    dependencies.add(Dependency(loader, mapping.name, kind, table))
    for workflow in repository.workflows.values():
        dependencies.update(_session_order(workflow))

    ordered = tuple(sorted(dependencies, key=lambda d: (d.downstream, d.upstream, d.kind, d.via)))
    waves = layers(repository.mappings, {(d.upstream, d.downstream) for d in ordered})

    workflow_of = {
        mapping: workflow.name
        for workflow in repository.workflows.values()
        for mapping in workflow.mapping_names
    }
    workflow_pairs = {
        (workflow_of[d.upstream], workflow_of[d.downstream])
        for d in ordered
        if d.upstream in workflow_of and d.downstream in workflow_of
    }
    workflow_dependencies = tuple(sorted(pair for pair in workflow_pairs if pair[0] != pair[1]))
    workflow_layers = layers(repository.workflows, workflow_dependencies)

    return Plan(
        waves=waves,
        dependencies=ordered,
        workflow_order=tuple(name for layer in workflow_layers for name in layer),
        workflow_dependencies=workflow_dependencies,
        external_tables=tuple(sorted(external)),
    )


def _session_order(workflow: Workflow) -> Iterator[Dependency]:
    """A dependency for each pair of sessions joined by links, through any other tasks."""
    mapping_of = {task.name: task.mapping_name for task in workflow.tasks}
    incoming: dict[str, list[str]] = defaultdict(list)
    for link in workflow.links:
        incoming[link.to_task].append(link.from_task)

    def sessions_before(task: str, seen: set[str]) -> Iterator[str]:
        for previous in incoming[task]:
            if previous in seen:
                continue
            seen.add(previous)
            if mapping_of.get(previous):
                yield previous
            else:
                yield from sessions_before(previous, seen)

    for task, mapping in mapping_of.items():
        if mapping is None:
            continue
        for previous in sessions_before(task, {task}):
            before = mapping_of[previous]
            if before is not None and before != mapping:
                yield Dependency(before, mapping, "workflow", workflow.name)
