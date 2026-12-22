"""Markdown rendering of the assessment inventory."""

from collections.abc import Iterable, Sequence

from etlmig.inventory import SUPPORTED_FUNCTIONS, Inventory, MappingInventory
from etlmig.markdown import cell, code, listing, table
from etlmig.model import Repository, Table


def render_inventory(inventory: Inventory, repository: Repository) -> str:
    mappings = inventory.mappings
    lines = ["# Assessment inventory", ""]
    lines += table(
        ["Mappings", "Workflows", "Sources", "Targets", "Transformations", "Expressions", "Manual"],
        [
            [
                len(mappings),
                len(repository.workflows),
                len(repository.sources),
                len(repository.targets),
                sum(len(m.transformations) for m in mappings),
                sum(len(m.expressions) for m in mappings),
                len(inventory.manual_items),
            ]
        ],
    )

    lines += ["", "## Mappings", ""]
    lines += table(
        ["Mapping", "Sources", "Lookups", "Targets", "Transformations", "Complexity", "Manual"],
        [
            [
                m.name,
                listing(m.sources),
                listing(m.lookups),
                listing(m.targets),
                len(m.transformations),
                f"{m.complexity} ({m.band})",
                len(m.manual_items),
            ]
            for m in mappings
        ],
    )

    lines += ["", "## Manual attention", ""]
    if inventory.manual_items:
        lines += table(
            ["Where", "Category", "Detail"],
            [[i.location, i.category, cell(i.detail)] for i in inventory.manual_items],
        )
    else:
        lines.append("Nothing needs manual attention.")

    lines += ["", "## Sources", ""]
    lines += _tables(repository.sources.values(), mappings)
    lines += ["", "## Targets", ""]
    lines += _tables(repository.targets.values(), mappings)

    lines += ["", "## Functions in use", ""]
    lines += table(
        ["Function", "Uses", "Interpreted"],
        [
            [name, uses, "yes" if name in SUPPORTED_FUNCTIONS else "no"]
            for name, uses in sorted(inventory.function_uses.items())
        ],
    )

    lines += ["", "## Mapping details"]
    for mapping in mappings:
        lines += _mapping_details(mapping)
    return "\n".join(lines) + "\n"


def _tables(tables: Iterable[Table], mappings: Sequence[MappingInventory]) -> list[str]:
    """One row per table, with the mappings that load it and the mappings that read it."""
    return table(
        ["Table", "Database", "Columns", "Loaded by", "Read by"],
        [
            [
                item.name,
                item.database_type,
                len(item.fields),
                listing(m.name for m in mappings if item.name in m.targets),
                listing(m.name for m in mappings if item.name in (*m.sources, *m.lookups)),
            ]
            for item in sorted(tables, key=lambda item: item.name)
        ],
    )


def _mapping_details(mapping: MappingInventory) -> list[str]:
    lines = ["", f"### {mapping.name}", ""]
    if mapping.description:
        lines += [mapping.description, ""]
    lines += [f"Complexity: {mapping.complexity} ({mapping.band})", ""]
    lines += table(
        ["Transformation", "Type", "Ports"],
        [[t.name, t.type, t.ports] for t in mapping.transformations],
    )
    lines.append("")
    lines += table(
        ["Transformation", "Port or condition", "Expression"],
        [[e.transformation, e.port, code(e.text)] for e in mapping.expressions],
    )
    return lines
