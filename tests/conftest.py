from pathlib import Path

import pytest

from etlmig.model import Repository
from etlmig.parser import load_repository

SAMPLES = Path(__file__).parent.parent / "samples"
EXPORTS = SAMPLES / "powercenter"
SEED_DATA = SAMPLES / "data"


@pytest.fixture(scope="session")
def repo() -> Repository:
    return load_repository(EXPORTS)
