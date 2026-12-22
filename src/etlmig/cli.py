"""Command line entry point: etlmig assess | plan | baseline | reconcile."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from etlmig import __version__
from etlmig.errors import ToolkitError
from etlmig.inventory import build_inventory
from etlmig.inventory_report import render_inventory
from etlmig.parser import load_repository


def _columns(rows: Sequence[Sequence[object]]) -> str:
    """Rows as left aligned text columns, the first row being the header."""
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(
            str(value).ljust(width) for value, width in zip(row, widths, strict=True)
        ).rstrip()
        for row in rows
    )


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _write_json(path: Path, data: object) -> None:
    _write(path, json.dumps(data, indent=2) + "\n")


def _assess(args: argparse.Namespace) -> int:
    repository = load_repository(args.exports)
    inventory = build_inventory(repository)
    print(
        f"Parsed {len(repository.mappings)} mappings, {len(repository.workflows)} workflows, "
        f"{len(repository.sources)} sources and {len(repository.targets)} targets."
    )
    print()
    rows: list[Sequence[object]] = [
        ("Mapping", "Transformations", "Expressions", "Complexity", "Manual items")
    ]
    rows += [
        (
            m.name,
            len(m.transformations),
            len(m.expressions),
            f"{m.complexity} ({m.band})",
            len(m.manual_items),
        )
        for m in inventory.mappings
    ]
    print(_columns(rows))
    print()
    print(f"Manual attention: {len(inventory.manual_items)} item(s)")
    for item in inventory.manual_items:
        print(f"  {item.location}: {item.category}")
    _write(args.out / "inventory.md", render_inventory(inventory, repository))
    _write_json(args.out / "inventory.json", inventory.to_json())
    print()
    print(f"Wrote inventory.md and inventory.json to {args.out.as_posix()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="etlmig",
        description="Assess, sequence and reconcile a legacy PowerCenter ETL migration.",
    )
    parser.add_argument("--version", action="version", version=f"etlmig {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    exports = argparse.ArgumentParser(add_help=False)
    exports.add_argument(
        "exports",
        type=Path,
        help="a PowerCenter XML export file, or a directory of export files",
    )

    assess = commands.add_parser(
        "assess",
        parents=[exports],
        help="inventory the exports and flag what needs manual attention",
        description="Parse the exports and write an inventory: every source, target, "
        "transformation and expression, a complexity score per mapping, and the constructs "
        "that need manual attention.",
    )
    assess.add_argument("--out", type=Path, default=Path("out/assess"), help="report directory")
    assess.set_defaults(run=_assess)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.run(args))
    except ToolkitError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
