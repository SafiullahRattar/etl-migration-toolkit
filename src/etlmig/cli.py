"""Command line entry point: etlmig assess | plan | baseline | reconcile."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from etlmig import __version__
from etlmig.baseline import run_baseline
from etlmig.errors import ToolkitError
from etlmig.inventory import build_inventory
from etlmig.inventory_report import render_inventory
from etlmig.parser import load_repository
from etlmig.plan_report import render_plan
from etlmig.planner import build_plan
from etlmig.reconcile import reconcile
from etlmig.reconcile_report import render_html, render_markdown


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


def _plan(args: argparse.Namespace) -> int:
    repository = load_repository(args.exports)
    plan = build_plan(repository)
    print(f"{len(plan.sequence)} mappings in {len(plan.waves)} waves")
    print()
    for number, wave in enumerate(plan.waves, start=1):
        print(f"Wave {number}: {', '.join(wave)}")
    print()
    print(f"Workflow order: {', '.join(plan.workflow_order)}")
    _write(args.out / "plan.md", render_plan(plan, repository, build_inventory(repository)))
    _write_json(args.out / "plan.json", plan.to_json())
    print(f"Wrote plan.md and plan.json to {args.out.as_posix()}")
    return 0


def _baseline(args: argparse.Namespace) -> int:
    results = run_baseline(load_repository(args.exports), args.data, args.out)
    rows: list[Sequence[object]] = [("Wave", "Mapping", "Result")]
    rows += [(result.wave, result.mapping, result.status) for result in results]
    print(_columns(rows))
    print()
    tables = sum(len(result.rows) for result in results)
    print(f"Wrote {tables} baseline tables to {args.out.as_posix()}")
    return 0


def _reconcile(args: argparse.Namespace) -> int:
    result = reconcile(
        load_repository(args.exports),
        args.baseline,
        args.candidate,
        args.label,
        args.mapping,
        args.sample,
    )
    rows: list[Sequence[object]] = [
        ("Mapping", "Table", "Baseline rows", "Rebuild rows", "Verdict")
    ]
    for mapping in result.mappings:
        for table in mapping.tables:
            rebuilt = "no output" if table.candidate_rows is None else table.candidate_rows
            verdict = "PASS" if table.passed else "FAIL"
            rows.append((mapping.mapping, table.table, table.baseline_rows, rebuilt, verdict))
    print(f"Reconciling {args.label} against the baseline")
    print()
    print(_columns(rows))
    for mapping in result.mappings:
        for table in mapping.tables:
            for problem in table.problems:
                print(f"  {table.table}: {problem}")
    print()
    passed = sum(mapping.passed for mapping in result.mappings)
    verdict = "PASS" if result.passed else "FAIL"
    print(f"{verdict}: {passed} of {len(result.mappings)} mapping(s) match the baseline")
    _write(args.out / "reconciliation.md", render_markdown(result))
    _write(args.out / "reconciliation.html", render_html(result))
    print(f"Wrote reconciliation.md and reconciliation.html to {args.out.as_posix()}")
    return 0 if result.passed else 1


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
    assess.add_argument(
        "--out", type=Path, default=Path("out/assess"), metavar="DIR", help="report directory"
    )
    assess.set_defaults(run=_assess)

    plan = commands.add_parser(
        "plan",
        parents=[exports],
        help="sequence the mappings into migration waves by dependency",
        description="Build the dependency graph across mappings and workflows (a table loaded "
        "by one mapping and read or looked up by another, plus workflow links) and write the "
        "migration sequence in waves as Markdown, JSON and a Mermaid graph. A dependency "
        "cycle is reported as an error.",
    )
    plan.add_argument(
        "--out", type=Path, default=Path("out/plan"), metavar="DIR", help="report directory"
    )
    plan.set_defaults(run=_plan)

    baseline = commands.add_parser(
        "baseline",
        parents=[exports],
        help="execute the mappings over seed data to produce the legacy baseline",
        description="Run every mapping in plan order through the built-in interpreter of the "
        "supported PowerCenter subset and write each target table as JSON Lines. This output "
        "stands in for the results of the legacy system. Mappings with manual attention "
        "items are skipped.",
    )
    baseline.add_argument(
        "--data",
        type=Path,
        required=True,
        metavar="DIR",
        help="directory of seed CSV files, one per source table (TABLE.csv, empty field = NULL)",
    )
    baseline.add_argument(
        "--out", type=Path, default=Path("out/baseline"), metavar="DIR", help="output directory"
    )
    baseline.set_defaults(run=_baseline)

    check = commands.add_parser(
        "reconcile",
        parents=[exports],
        help="compare a rebuild's output with the baseline and report parity",
        description="Compare each target table a rebuild produced with the baseline: row "
        "counts, column set, null count, sum and checksum per column, and a row by row diff "
        "on the table's key with a sample of the differences. Writes a Markdown and an HTML "
        "report. Exits with 1 when any mapping fails.",
    )
    check.add_argument(
        "--baseline",
        type=Path,
        required=True,
        metavar="DIR",
        help="directory written by etlmig baseline",
    )
    check.add_argument(
        "--candidate",
        type=Path,
        required=True,
        metavar="DIR",
        help="directory of rebuild output, one TABLE.jsonl per target table",
    )
    check.add_argument(
        "--label", required=True, metavar="NAME", help="name of the rebuild, shown in the report"
    )
    check.add_argument(
        "--mapping",
        action="append",
        default=[],
        metavar="NAME",
        help="mapping to reconcile; repeat for several (default: every mapping with a baseline)",
    )
    check.add_argument(
        "--sample",
        type=int,
        default=10,
        metavar="N",
        help="differences to show per table (default: 10)",
    )
    check.add_argument(
        "--out", type=Path, default=Path("out/reconcile"), metavar="DIR", help="report directory"
    )
    check.set_defaults(run=_reconcile)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.run(args))
    except ToolkitError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
