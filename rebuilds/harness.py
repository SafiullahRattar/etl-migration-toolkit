"""What the PySpark and SQL Server runners share: which mappings are rebuilt, the rows they
read and the files they write.

A rebuild reads the same inputs the legacy mapping read. Source tables come from the seed
files. Tables loaded by a legacy mapping that has not been rebuilt come from the baseline.
Tables loaded by a rebuilt mapping are produced by the rebuild itself, in plan order, so a
defect in one rebuild also shows in the rebuilds that read its output.
"""

import argparse
from pathlib import Path

from etlmig.model import Repository
from etlmig.planner import build_plan
from etlmig.tabular import Row, read_rows, read_seed

REBUILT_MAPPINGS = ("m_DIM_CUSTOMER", "m_FACT_CLAIM", "m_AGG_CLAIM_MONTHLY")


def arguments(description: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--exports", type=Path, required=True, help="PowerCenter XML exports")
    parser.add_argument("--data", type=Path, required=True, help="directory of seed CSV files")
    parser.add_argument("--baseline", type=Path, required=True, help="etlmig baseline output")
    parser.add_argument("--out", type=Path, required=True, help="directory for the extracts")
    return parser.parse_args()


def rebuilt_targets(repository: Repository) -> list[str]:
    """The target tables of the rebuilt mappings, in the order they are loaded."""
    order = [name for name in build_plan(repository).sequence if name in REBUILT_MAPPINGS]
    return [table for name in order for table in repository.mappings[name].target_tables]


def load_inputs(repository: Repository, seed_dir: Path, baseline_dir: Path) -> dict[str, list[Row]]:
    """The rows of every table the rebuilt mappings read but do not load themselves."""
    produced = set(rebuilt_targets(repository))
    seeded = set(build_plan(repository).external_tables)
    needed = {
        table
        for name in REBUILT_MAPPINGS
        for table in (
            *repository.mappings[name].source_tables,
            *repository.mappings[name].lookup_tables,
        )
    }
    inputs = {}
    for name in sorted(needed - produced):
        table = repository.table(name)
        if name in seeded:
            inputs[name] = read_seed(seed_dir / f"{name}.csv", table)
        else:
            inputs[name] = read_rows(baseline_dir / f"{name}.jsonl", table)
    return inputs
