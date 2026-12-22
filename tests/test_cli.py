import json
from pathlib import Path

import pytest

from etlmig.cli import main
from tests.conftest import EXPORTS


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
