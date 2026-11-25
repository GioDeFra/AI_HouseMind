"""The same closed loop on the NIST home, when its data are on this machine (never in CI: DATA_DIR, D-08).

The hourly series come from the study (notebooks/target and notebooks/pv). Run with:
    DATA_DIR=./data pytest tests/test_real_data.py
"""

import os
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import HOUSES, ROOT

from housemind.common.config import load_config
from housemind.simulation import read_nist, simulate

DATA = Path(os.environ.get("DATA_DIR", ROOT / "data")) / "NIST" / "processed"
pytestmark = pytest.mark.skipif(not (DATA / "PV-hour.parquet").exists(), reason="NIST data not on this machine")


@pytest.mark.requirement("RF-07")
def test_nist_last_fortnight():
    pytest.importorskip("pandas")
    load, pv = read_nist(DATA.parents[1])
    end = max(load) + timedelta(hours=1)
    start = end - timedelta(days=14)
    config = load_config(HOUSES / "nist.yaml")
    baseline = simulate(config, load, pv, start, end, "baseline")
    model = simulate(config, load, pv, start, end, "model")
    assert baseline.limit_breaks == model.limit_breaks == 0
    assert model.forecast_pinball < baseline.forecast_pinball
    assert model.cost_eur <= model.cost_without_eur
