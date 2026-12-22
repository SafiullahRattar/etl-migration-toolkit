"""Compare a rebuild's output with the legacy baseline, table by table.

The comparison works on plain rows, so it is the same whether the candidate rows came from
PySpark, from SQL Server or from a test. Each table gets four independent checks: row
counts, the column set, a profile per column (null count, sum, checksum) and a row by row
diff on the table's key.
"""

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from etlmig.errors import ToolkitError
from etlmig.functions import Value, number
from etlmig.model import Field, Repository, Table
from etlmig.planner import build_plan
from etlmig.tabular import Row, read_rows

Key = tuple[Value, ...]


class ReconcileError(ToolkitError):
    """The reconciliation cannot be carried out as asked."""


@dataclass(frozen=True)
class ColumnProfile:
    nulls: int
    total: Decimal | None
    checksum: str


@dataclass(frozen=True)
class ColumnComparison:
    name: str
    kind: str
    baseline: ColumnProfile
    candidate: ColumnProfile | None
    differing_rows: int

    @property
    def passed(self) -> bool:
        return self.candidate == self.baseline and self.differing_rows == 0


@dataclass(frozen=True)
class Mismatch:
    key: Key
    column: str
    baseline: Value
    candidate: Value


@dataclass(frozen=True)
class TableComparison:
    table: str
    key_columns: tuple[str, ...]
    baseline_rows: int
    candidate_rows: int | None
    columns: tuple[ColumnComparison, ...]
    missing_keys: tuple[Key, ...]
    unexpected_keys: tuple[Key, ...]
    miscounted_keys: tuple[Key, ...]
    mismatches: tuple[Mismatch, ...]
    problems: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class MappingVerdict:
    mapping: str
    tables: tuple[TableComparison, ...]

    @property
    def passed(self) -> bool:
        return all(table.passed for table in self.tables)


@dataclass(frozen=True)
class Reconciliation:
    label: str
    mappings: tuple[MappingVerdict, ...]
    without_baseline: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return all(mapping.passed for mapping in self.mappings)


def canonical(value: Value) -> str:
    """One spelling per value, so 1, 1.0 and 1.00 are equal and NULL is not the text 'null'."""
    if value is None:
        return "null"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return format(Decimal(value).normalize() if value else Decimal(0), "f")


def _profile(rows: Sequence[Row], field: Field) -> ColumnProfile:
    values = [row.get(field.name) for row in rows]
    present = [value for value in values if value is not None]
    numeric = field.kind in ("integer", "decimal")
    lines = sorted(canonical(value) for value in values)
    return ColumnProfile(
        nulls=len(values) - len(present),
        total=sum((Decimal(number(value)) for value in present), Decimal(0)) if numeric else None,
        checksum=hashlib.sha256("\n".join(lines).encode()).hexdigest(),
    )


def _by_key(rows: Sequence[Row], key_columns: Sequence[str]) -> dict[Key, list[Row]]:
    groups: dict[Key, list[Row]] = defaultdict(list)
    for row in rows:
        groups[tuple(row.get(column) for column in key_columns)].append(row)
    return groups


def _sortable(key: Key) -> tuple[tuple[bool, Value], ...]:
    """A sort key that puts NULLs last. A key column holds one type, so the parts compare."""
    return tuple((part is None, 0 if part is None else part) for part in key)


def compare_table(
    table: Table,
    baseline: Sequence[Row],
    candidate: Sequence[Row] | None,
    sample_size: int = 10,
) -> TableComparison:
    """Compare the candidate rows of one table with the baseline rows.

    Rows are paired on the table's primary key. A table without one is compared as a bag of
    whole rows. Pass None as the candidate when the rebuild produced no output at all.
    """
    names = [field.name for field in table.fields]
    key_columns = table.key_columns or tuple(names)
    if candidate is None:
        return TableComparison(
            table.name,
            key_columns,
            len(baseline),
            None,
            (),
            (),
            (),
            (),
            (),
            ("the rebuild produced no output for this table",),
        )

    found = {name for row in candidate for name in row}
    missing_columns = [name for name in names if candidate and name not in found]
    unexpected_columns = sorted(found - set(names))
    shared = [field for field in table.fields if field.name not in missing_columns]

    baseline_keys = _by_key(baseline, key_columns)
    candidate_keys = _by_key(candidate, key_columns)
    if table.key_columns:
        repeated = [key for key, rows in baseline_keys.items() if len(rows) > 1]
        if repeated:
            raise ReconcileError(
                f"baseline {table.name} has more than one row for key {repeated[0]}"
            )
    missing = sorted((k for k in baseline_keys if k not in candidate_keys), key=_sortable)
    unexpected = sorted((k for k in candidate_keys if k not in baseline_keys), key=_sortable)
    paired = sorted((k for k in baseline_keys if k in candidate_keys), key=_sortable)
    miscounted = [k for k in paired if len(baseline_keys[k]) != len(candidate_keys[k])]

    mismatches: list[Mismatch] = []
    differing: Counter[str] = Counter()
    differing_keys: set[Key] = set()
    for key in paired:
        if len(candidate_keys[key]) != 1 or len(baseline_keys[key]) != 1:
            continue
        expected, actual = baseline_keys[key][0], candidate_keys[key][0]
        for field in shared:
            if canonical(expected[field.name]) != canonical(actual.get(field.name)):
                mismatches.append(
                    Mismatch(key, field.name, expected[field.name], actual.get(field.name))
                )
                differing[field.name] += 1
                differing_keys.add(key)

    columns = tuple(
        ColumnComparison(
            field.name,
            field.kind,
            _profile(baseline, field),
            _profile(candidate, field) if field in shared else None,
            differing[field.name],
        )
        for field in table.fields
    )

    problems = []
    if len(candidate) != len(baseline):
        problems.append(f"row count is {len(candidate)}, the baseline has {len(baseline)}")
    if missing_columns:
        problems.append("columns missing from the rebuild: " + ", ".join(missing_columns))
    if unexpected_columns:
        problems.append("columns not in the target definition: " + ", ".join(unexpected_columns))
    if missing:
        problems.append(f"{len(missing)} baseline key(s) missing from the rebuild")
    if unexpected:
        problems.append(f"{len(unexpected)} key(s) in the rebuild that the baseline does not have")
    if miscounted:
        problems.append(f"{len(miscounted)} key(s) with a different number of rows")
    if mismatches:
        problems.append(f"{len(mismatches)} value(s) differ in {len(differing_keys)} row(s)")
    failed = [column.name for column in columns if not column.passed and column.candidate]
    if failed:
        problems.append("column checks failed: " + ", ".join(failed))

    return TableComparison(
        table.name,
        key_columns,
        len(baseline),
        len(candidate),
        columns,
        tuple(missing[:sample_size]),
        tuple(unexpected[:sample_size]),
        tuple(miscounted[:sample_size]),
        tuple(mismatches[:sample_size]),
        tuple(problems),
    )


def reconcile(
    repository: Repository,
    baseline_dir: Path,
    candidate_dir: Path,
    label: str,
    mappings: Sequence[str] = (),
    sample_size: int = 10,
) -> Reconciliation:
    """Compare the candidate output of each mapping with its baseline output.

    With no mappings named, every mapping that has baseline output is reconciled and the
    ones without are listed. A named mapping without baseline output is an error.
    """
    unknown = [name for name in mappings if name not in repository.mappings]
    if unknown:
        raise ReconcileError(f"unknown mapping {unknown[0]}")

    verdicts = []
    without_baseline = []
    for name in mappings or build_plan(repository).sequence:
        targets = repository.mappings[name].target_tables
        absent = [t for t in targets if not (baseline_dir / f"{t}.jsonl").is_file()]
        if absent and mappings:
            raise ReconcileError(
                f"mapping {name} has no baseline output for {absent[0]} in {baseline_dir}"
            )
        if absent:
            without_baseline.append(name)
            continue
        comparisons = []
        for target in targets:
            table = repository.targets[target]
            candidate_file = candidate_dir / f"{target}.jsonl"
            comparisons.append(
                compare_table(
                    table,
                    read_rows(baseline_dir / f"{target}.jsonl", table),
                    read_rows(candidate_file, table) if candidate_file.is_file() else None,
                    sample_size,
                )
            )
        verdicts.append(MappingVerdict(name, tuple(comparisons)))

    if not verdicts:
        raise ReconcileError(f"no baseline output in {baseline_dir}; run etlmig baseline first")
    return Reconciliation(label, tuple(verdicts), tuple(without_baseline))
