"""Markdown and Mermaid rendering of the migration plan."""

from etlmig.inventory import Inventory
from etlmig.markdown import listing, table
from etlmig.model import Repository
from etlmig.planner import Plan


def render_mermaid(plan: Plan, repository: Repository, inventory: Inventory) -> str:
    """A flowchart with one box per workflow, one node per mapping and one edge per
    dependency: solid for a source, dotted for a lookup."""
    wave_of = {m: number for number, wave in enumerate(plan.waves, start=1) for m in wave}

    def node(mapping: str) -> str:
        manual = ", manual work" if inventory.mapping(mapping).manual_items else ""
        return f'{mapping}["{mapping}<br/>wave {wave_of[mapping]}{manual}"]'

    lines = ["flowchart LR"]
    placed: set[str] = set()
    for workflow in plan.workflow_order:
        lines.append(f"    subgraph {workflow}")
        for mapping in repository.workflows[workflow].mapping_names:
            if mapping not in placed:
                lines.append(f"        {node(mapping)}")
                placed.add(mapping)
        lines.append("    end")
    lines += [f"    {node(mapping)}" for mapping in plan.sequence if mapping not in placed]

    drawn: set[tuple[str, str]] = set()
    for dependency in sorted(plan.dependencies, key=lambda d: d.kind == "workflow"):
        pair = (dependency.upstream, dependency.downstream)
        if dependency.kind == "workflow":
            if pair not in drawn:
                lines.append(f"    {pair[0]} -->|session order| {pair[1]}")
        else:
            arrow = "-->" if dependency.kind == "source" else "-.->"
            lines.append(f"    {pair[0]} {arrow}|{dependency.via}| {pair[1]}")
        drawn.add(pair)
    return "\n".join(lines)


def render_plan(plan: Plan, repository: Repository, inventory: Inventory) -> str:
    workflow_of: dict[str, list[str]] = {}
    for workflow in repository.workflows.values():
        for mapping in workflow.mapping_names:
            workflow_of.setdefault(mapping, []).append(workflow.name)

    lines = [
        "# Migration plan",
        "",
        f"{len(plan.sequence)} mappings in {len(plan.waves)} waves. A mapping can be migrated "
        "and reconciled once every mapping it depends on, all in earlier waves, is done.",
        "",
        "## Waves",
        "",
    ]
    lines += table(
        ["Wave", "Mapping", "Workflow", "Complexity", "Manual items", "Depends on"],
        [
            [
                number,
                mapping,
                listing(workflow_of.get(mapping, [])),
                f"{inventory.mapping(mapping).complexity} ({inventory.mapping(mapping).band})",
                len(inventory.mapping(mapping).manual_items),
                listing(plan.upstream_of(mapping)),
            ]
            for number, wave in enumerate(plan.waves, start=1)
            for mapping in wave
        ],
    )

    lines += ["", "## Dependencies", ""]
    lines += table(
        ["Upstream", "Downstream", "Why"],
        [[d.upstream, d.downstream, d.reason] for d in plan.dependencies],
    )

    lines += ["", "## Workflow order", ""]
    for number, workflow in enumerate(plan.workflow_order, start=1):
        after = [up for up, down in plan.workflow_dependencies if down == workflow]
        suffix = f" (after {', '.join(after)})" if after else ""
        lines.append(f"{number}. {workflow}{suffix}")

    lines += [
        "",
        "## Tables that must exist before wave 1",
        "",
        "Read by the mappings but loaded by none of them: " + listing(plan.external_tables) + ".",
        "",
        "## Dependency graph",
        "",
        "Solid arrows are source reads, dotted arrows are lookups.",
        "",
        "```mermaid",
        render_mermaid(plan, repository, inventory),
        "```",
    ]
    return "\n".join(lines) + "\n"
