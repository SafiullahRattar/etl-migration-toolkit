"""Run every executable mapping in plan order and write the legacy baseline outputs."""

from dataclasses import dataclass
from pathlib import Path

from etlmig.interpreter import TableStore, run_mapping
from etlmig.inventory import build_inventory
from etlmig.model import Repository
from etlmig.planner import build_plan
from etlmig.tabular import write_rows


@dataclass(frozen=True)
class BaselineResult:
    mapping: str
    wave: int
    rows: dict[str, int]
    skipped: str | None

    @property
    def status(self) -> str:
        if self.skipped:
            return f"skipped: {self.skipped}"
        return "executed: " + ", ".join(
            f"{table} {count} rows" for table, count in self.rows.items()
        )


def run_baseline(repository: Repository, seed_dir: Path, out_dir: Path) -> list[BaselineResult]:
    """Execute the mappings wave by wave, feeding each one the outputs of the mappings before
    it, and write one JSON Lines file per target table.

    Mappings with manual attention items are skipped, and so is anything that reads their
    targets.
    """
    plan = build_plan(repository)
    inventory = build_inventory(repository)
    tables = TableStore(repository, seed_dir)
    skipped: set[str] = set()
    results = []

    for wave, mappings in enumerate(plan.waves, start=1):
        for name in mappings:
            manual = len(inventory.mapping(name).manual_items)
            blocked = sorted(
                d.upstream
                for d in plan.dependencies
                if d.downstream == name and d.kind != "workflow" and d.upstream in skipped
            )
            if manual or blocked:
                reason = (
                    f"{manual} manual attention item(s)"
                    if manual
                    else f"reads the output of {blocked[0]}, which was skipped"
                )
                skipped.add(name)
                results.append(BaselineResult(name, wave, {}, reason))
                continue

            outputs = run_mapping(repository, repository.mappings[name], tables)
            for table, rows in outputs.items():
                tables.put(table, rows)
                write_rows(out_dir / f"{table}.jsonl", rows)
            counts = {table: len(rows) for table, rows in outputs.items()}
            results.append(BaselineResult(name, wave, counts, None))
    return results
