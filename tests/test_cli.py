import json
from pathlib import Path

import pytest

from etlmig.cli import main
from tests.conftest import EXPORTS, SEED_DATA


def test_version_flag_prints_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.startswith("etlmig ")


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([])
    assert exit_info.value.code == 2


def test_missing_exports_exit_with_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["assess", str(tmp_path), "--out", str(tmp_path / "out")]) == 2
    assert capsys.readouterr().err.startswith("error: no .xml export files")


def test_assess_prints_a_summary_and_writes_both_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["assess", str(EXPORTS), "--out", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "Parsed 7 mappings, 2 workflows, 9 sources and 8 targets." in output
    assert "Manual attention: 5 item(s)" in output
    assert (tmp_path / "inventory.md").read_text(encoding="utf-8").startswith("# Assessment")
    inventory = json.loads((tmp_path / "inventory.json").read_text(encoding="utf-8"))
    assert [m["name"] for m in inventory["mappings"] if m["band"] == "High"] == ["m_DIM_DEALER"]


def test_plan_prints_the_waves_and_writes_both_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["plan", str(EXPORTS), "--out", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "Wave 3: m_FACT_CLAIM" in output
    assert "```mermaid" in (tmp_path / "plan.md").read_text(encoding="utf-8")
    plan = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))
    assert [wave["mappings"] for wave in plan["waves"]][-1] == ["m_AGG_CLAIM_MONTHLY"]


def test_baseline_writes_one_file_per_loaded_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["baseline", str(EXPORTS), "--data", str(SEED_DATA), "--out", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "m_DIM_DEALER         skipped: 4 manual attention item(s)" in output
    assert "m_FACT_CLAIM         executed: FACT_CLAIM 20 rows" in output
    assert sorted(file.name for file in tmp_path.iterdir()) == [
        "AGG_CLAIM_MONTHLY.jsonl",
        "DIM_CUSTOMER.jsonl",
        "DIM_PRODUCT.jsonl",
        "FACT_CLAIM.jsonl",
        "STG_CLAIMS.jsonl",
        "STG_CLAIMS_REJECT.jsonl",
        "STG_CUSTOMERS.jsonl",
    ]


def test_baseline_without_seed_data_exits_with_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["baseline", str(EXPORTS), "--data", str(tmp_path), "--out", str(tmp_path)]) == 2
    assert "error: no data for table" in capsys.readouterr().err
