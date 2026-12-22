from pathlib import Path

import pytest

from etlmig.baseline import run_baseline
from etlmig.model import Repository
from etlmig.tabular import DataError
from rebuilds import harness
from tests.conftest import SEED_DATA


def test_rebuilt_targets_follow_the_plan(repo: Repository) -> None:
    assert harness.rebuilt_targets(repo) == ["DIM_CUSTOMER", "FACT_CLAIM", "AGG_CLAIM_MONTHLY"]


def test_inputs_are_seed_tables_and_baseline_tables_but_never_rebuilt_ones(
    repo: Repository, tmp_path: Path
) -> None:
    run_baseline(repo, SEED_DATA, tmp_path)
    inputs = harness.load_inputs(repo, SEED_DATA, tmp_path)
    assert {name: len(rows) for name, rows in inputs.items()} == {
        "DIM_PRODUCT": 8,  # loaded by m_DIM_PRODUCT, which is not rebuilt: from the baseline
        "REF_REGION": 6,  # loaded by no mapping: from the seed files
        "STG_CLAIMS": 20,
        "STG_CUSTOMERS": 9,
    }


def test_inputs_need_the_baseline(repo: Repository, tmp_path: Path) -> None:
    with pytest.raises(DataError, match="no data for table DIM_PRODUCT"):
        harness.load_inputs(repo, SEED_DATA, tmp_path)
