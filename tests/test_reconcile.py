from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import pytest

from etlmig.baseline import run_baseline
from etlmig.cli import main
from etlmig.model import Field, Repository
from etlmig.reconcile import (
    MappingVerdict,
    ReconcileError,
    Reconciliation,
    canonical,
    compare_table,
    reconcile,
)
from etlmig.reconcile_report import render_html, render_markdown
from etlmig.tabular import Row, read_rows, write_rows
from tests.builders import field, table
from tests.conftest import EXPORTS, SEED_DATA

PAYMENTS = table(
    "PAYMENTS",
    "target",
    Field("ID", "int", 10, 0, nullable=False, primary_key=True),
    field("PAYEE", "varchar", 20),
    field("AMOUNT", "decimal", 10, 2),
)


def payments() -> list[Row]:
    return [
        {"ID": 1, "PAYEE": "north", "AMOUNT": Decimal("10.00")},
        {"ID": 2, "PAYEE": "south", "AMOUNT": Decimal("20.50")},
        {"ID": 3, "PAYEE": None, "AMOUNT": None},
    ]


@pytest.fixture(scope="module")
def baseline_dir(repo: Repository, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("baseline")
    run_baseline(repo, SEED_DATA, out)
    return out


def test_identical_rows_pass_whatever_their_order_or_decimal_spelling() -> None:
    candidate = [
        {"ID": 3, "PAYEE": None, "AMOUNT": None},
        {"ID": 2, "PAYEE": "south", "AMOUNT": Decimal("20.5")},
        {"ID": 1, "PAYEE": "north", "AMOUNT": 10},
    ]
    result = compare_table(PAYMENTS, payments(), candidate)
    assert result.passed
    assert result.problems == ()
    assert [column.passed for column in result.columns] == [True, True, True]
    amount = result.columns[2]
    assert (amount.baseline.nulls, amount.baseline.total) == (1, Decimal("30.50"))
    assert amount.candidate == amount.baseline


def test_a_changed_value_is_reported_with_its_key_and_both_values() -> None:
    candidate = payments()
    candidate[1]["AMOUNT"] = Decimal("20.49")
    result = compare_table(PAYMENTS, payments(), candidate)
    assert not result.passed
    assert result.problems == ("1 value(s) differ in 1 row(s)", "column checks failed: AMOUNT")
    (mismatch,) = result.mismatches
    assert (mismatch.key, mismatch.column) == ((2,), "AMOUNT")
    assert (mismatch.baseline, mismatch.candidate) == (Decimal("20.50"), Decimal("20.49"))
    assert [column.differing_rows for column in result.columns] == [0, 0, 1]


def test_null_and_the_empty_string_are_different_values() -> None:
    candidate = payments()
    candidate[2]["PAYEE"] = ""
    result = compare_table(PAYMENTS, payments(), candidate)
    assert result.problems == ("1 value(s) differ in 1 row(s)", "column checks failed: PAYEE")
    payee = result.columns[1]
    assert payee.candidate is not None
    assert (payee.baseline.nulls, payee.candidate.nulls) == (1, 0)
    assert canonical(None) != canonical("null")


def test_values_swapped_between_rows_keep_the_checksum_but_fail_the_row_diff() -> None:
    candidate = payments()
    candidate[0]["PAYEE"], candidate[1]["PAYEE"] = "south", "north"
    result = compare_table(PAYMENTS, payments(), candidate)
    payee = result.columns[1]
    assert payee.candidate == payee.baseline
    assert payee.differing_rows == 2
    assert not payee.passed
    assert result.problems == ("2 value(s) differ in 2 row(s)", "column checks failed: PAYEE")


def test_missing_unexpected_and_duplicated_rows_are_each_reported() -> None:
    candidate = [*payments()[:2], payments()[1], {"ID": 9, "PAYEE": "east", "AMOUNT": Decimal(1)}]
    result = compare_table(PAYMENTS, payments(), candidate)
    assert (result.baseline_rows, result.candidate_rows) == (3, 4)
    assert result.missing_keys == ((3,),)
    assert result.unexpected_keys == ((9,),)
    assert result.miscounted_keys == ((2,),)
    assert result.problems[:4] == (
        "row count is 4, the baseline has 3",
        "1 baseline key(s) missing from the rebuild",
        "1 key(s) in the rebuild that the baseline does not have",
        "1 key(s) with a different number of rows",
    )


def test_missing_and_extra_columns_fail_the_table() -> None:
    candidate = [{"ID": row["ID"], "PAYEE": row["PAYEE"], "LOADED_BY": "job"} for row in payments()]
    result = compare_table(PAYMENTS, payments(), candidate)
    assert result.problems == (
        "columns missing from the rebuild: AMOUNT",
        "columns not in the target definition: LOADED_BY",
    )
    assert result.columns[2].candidate is None


def test_no_candidate_output_fails_the_table() -> None:
    result = compare_table(PAYMENTS, payments(), None)
    assert not result.passed
    assert result.candidate_rows is None
    assert result.problems == ("the rebuild produced no output for this table",)


def test_sample_is_capped_but_the_counts_are_not() -> None:
    baseline: list[Row] = [{"ID": i, "PAYEE": "a", "AMOUNT": Decimal(i)} for i in range(50)]
    candidate: list[Row] = [{"ID": i, "PAYEE": "b", "AMOUNT": Decimal(i)} for i in range(50)]
    result = compare_table(PAYMENTS, baseline, candidate, sample_size=5)
    assert [mismatch.key for mismatch in result.mismatches] == [(0,), (1,), (2,), (3,), (4,)]
    assert result.columns[1].differing_rows == 50
    assert result.problems[0] == "50 value(s) differ in 50 row(s)"


def test_table_without_a_key_is_compared_as_a_bag_of_rows() -> None:
    log = table("LOG", "target", field("CODE", "varchar"), field("N"))
    rows: list[Row] = [{"CODE": "a", "N": 1}, {"CODE": "a", "N": 1}, {"CODE": "b", "N": 2}]
    assert compare_table(log, rows, list(reversed(rows))).passed
    result = compare_table(log, rows, [rows[0], rows[2], {"CODE": "b", "N": 3}])
    assert result.miscounted_keys == (("a", 1),)
    assert result.unexpected_keys == (("b", 3),)


def test_baseline_with_a_repeated_key_cannot_be_reconciled() -> None:
    doubled = [*payments(), payments()[0]]
    with pytest.raises(ReconcileError, match="baseline PAYMENTS has more than one row for key"):
        compare_table(PAYMENTS, doubled, payments())


def test_baseline_reconciles_with_itself(repo: Repository, baseline_dir: Path) -> None:
    result = reconcile(repo, baseline_dir, baseline_dir, "self")
    assert result.passed
    assert len(result.mappings) == 6
    assert result.without_baseline == ("m_DIM_DEALER",)


def test_mapping_without_a_baseline_cannot_be_named(repo: Repository, baseline_dir: Path) -> None:
    with pytest.raises(ReconcileError, match="m_DIM_DEALER has no baseline output"):
        reconcile(repo, baseline_dir, baseline_dir, "self", ["m_DIM_DEALER"])
    with pytest.raises(ReconcileError, match="unknown mapping m_NOPE"):
        reconcile(repo, baseline_dir, baseline_dir, "self", ["m_NOPE"])


def wrong_fact_rebuild(repo: Repository, baseline_dir: Path, out: Path) -> None:
    """A fact rebuild with one realistic defect: the payable amount is rounded half to even
    (what Python's round and Spark's bround do) instead of half away from zero."""
    table_definition = repo.targets["FACT_CLAIM"]
    rows = read_rows(baseline_dir / "FACT_CLAIM.jsonl", table_definition)
    for row in rows:
        if row["PAYABLE_AMOUNT"]:
            exact = Decimal(str(row["CLAIM_AMOUNT"])) * Decimal("0.85")
            row["PAYABLE_AMOUNT"] = exact.quantize(Decimal("0.01"), ROUND_HALF_EVEN)
    write_rows(out / "FACT_CLAIM.jsonl", rows)


def test_a_deliberately_wrong_rebuild_is_caught(
    repo: Repository, baseline_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    candidate = tmp_path / "candidate"
    wrong_fact_rebuild(repo, baseline_dir, candidate)
    arguments = ["reconcile", str(EXPORTS), "--baseline", str(baseline_dir)]
    arguments += ["--candidate", str(candidate), "--label", "wrong rounding"]
    arguments += ["--mapping", "m_FACT_CLAIM", "--out", str(tmp_path / "report")]

    assert main(arguments) == 1

    output = capsys.readouterr().out
    assert "m_FACT_CLAIM  FACT_CLAIM  20             20            FAIL" in output
    assert "FACT_CLAIM: 4 value(s) differ in 4 row(s)" in output
    assert "FAIL: 0 of 1 mapping(s) match the baseline" in output
    report = (tmp_path / "report" / "reconciliation.md").read_text(encoding="utf-8")
    # Same row count, same null counts: only the sum, the checksum and the row diff see it.
    assert "| PAYABLE_AMOUNT | decimal | 0 | 0 | 2244.23 | 2244.19 |" in report
    assert "| 5001 | PAYABLE_AMOUNT | 350.63 | 350.62 |" in report
    assert "| 5002 | PAYABLE_AMOUNT | 86.11 | 86.10 |" in report
    assert "| 5003 | PAYABLE_AMOUNT | 8.59 | 8.58 |" in report
    assert "| 5009 | PAYABLE_AMOUNT | 126.57 | 126.56 |" in report
    page = (tmp_path / "report" / "reconciliation.html").read_text(encoding="utf-8")
    assert '<td class="fail">FAIL</td>' in page


def test_reconcile_command_passes_and_writes_both_reports(
    baseline_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = ["reconcile", str(EXPORTS), "--baseline", str(baseline_dir)]
    arguments += ["--candidate", str(baseline_dir), "--label", "copy", "--out", str(tmp_path)]
    assert main(arguments) == 0
    assert "PASS: 6 of 6 mapping(s) match the baseline" in capsys.readouterr().out
    assert (
        (tmp_path / "reconciliation.md")
        .read_text(encoding="utf-8")
        .startswith("# Reconciliation report: copy\n\nVerdict: PASS.")
    )
    page = (tmp_path / "reconciliation.html").read_text(encoding="utf-8")
    assert page.startswith("<!DOCTYPE html>")
    assert "prefers-color-scheme" not in page


def test_missing_rebuild_output_fails_the_mapping(
    repo: Repository, baseline_dir: Path, tmp_path: Path
) -> None:
    result = reconcile(repo, baseline_dir, tmp_path, "empty", ["m_STG_CLAIMS"])
    assert not result.passed
    assert [table.candidate_rows for table in result.mappings[0].tables] == [None, None]
    assert "no output" in render_markdown(result)


def test_reports_escape_text_from_the_data() -> None:
    candidate = payments()
    candidate[0]["PAYEE"] = "a|b <script>"
    comparison = compare_table(PAYMENTS, payments(), candidate)
    result = Reconciliation("x", (MappingVerdict("m_PAY", (comparison,)),), ())
    assert '"a\\|b <script>"' in render_markdown(result)
    assert "&lt;script&gt;" in render_html(result)
    assert "<script>" not in render_html(result)
