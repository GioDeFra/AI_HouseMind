"""Forecast quality checked in CI (HOUSE-97, D-56): accuracy and P10-P90 coverage of the production models on the
synthetic home (and on NIST when its data are on this machine), no input reading from the future, and our PSI
equal to Evidently's on the same data.
"""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from conftest import ROOT
from synthetic import HOUR, START, home

from housemind.forecaster.data import Home, build_inputs, weather_arrays, weather_from_dict
from housemind.forecaster.features import table
from housemind.forecaster.metrics import psi, reference
from housemind.trainer import study

TZ = ZoneInfo("Europe/Rome")
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data")) / "NIST" / "processed"
# Thresholds: the model must clearly beat the baseline rule, and its calibrated band must hold about 80 %.
BEAT_BASELINE = 0.85
COVERAGE = (0.70, 0.90)
MAX_NMAE = {"consumption": 0.20, "pv": 0.25}


def payload(quantity, series, weather, now, timezone="Europe/Rome", **home_data):
    return {
        "quantity": quantity,
        "timezone": timezone,
        "now": now.isoformat(),
        "observations": [[t.isoformat(), v] for t, v in sorted(series.items())],
        "weather": [
            [valid.isoformat(), issued.isoformat(), irradiance, temperature, cloud, 0]
            for valid, found in weather.items()
            for issued, irradiance, temperature, cloud in found
        ],
        **home_data,
    }


@pytest.fixture(scope="module")
def studies(tmp_path_factory):
    """The study of the PC on the synthetic home, small enough for CI."""
    saved = study.MAX_TREES, study.FOLDS, study.ISSUE_EVERY
    study.MAX_TREES, study.FOLDS, study.ISSUE_EVERY = 300, 3, {"24h": 4 * HOUR, "2h": HOUR}
    try:
        load_kw, pv_kw, weather = home(84, seed=11)
        now = START + timedelta(days=84)
        place = {"latitude": 41.9, "longitude": 12.5, "holidays": "IT"}
        found = {}
        for quantity, series in (("consumption", load_kw), ("pv", pv_kw)):
            data = payload(quantity, series, weather, now, **place)
            found[quantity] = study.run_study(data, tmp_path_factory.mktemp(quantity), minutes=3, trials=2)
        return found
    finally:
        study.MAX_TREES, study.FOLDS, study.ISSUE_EVERY = saved


@pytest.mark.requirement("RF-07")
def test_consumption_accuracy_and_band_on_the_folds(studies):
    report = studies["consumption"]["report"]
    model, baseline = report["cv"]["model"], report["cv"]["baseline"]
    assert model["pinball"] < BEAT_BASELINE * baseline["pinball"]
    assert COVERAGE[0] <= report["coverage"]["calibrated"] <= COVERAGE[1]
    assert model["nmae"] < MAX_NMAE["consumption"]


@pytest.mark.requirement("RF-06")
def test_solar_accuracy_and_band_on_the_folds(studies):
    report = studies["pv"]["report"]
    model, baseline = report["cv"]["model"], report["cv"]["baseline"]
    assert model["pinball"] < BEAT_BASELINE * baseline["pinball"]
    assert COVERAGE[0] <= report["coverage"]["calibrated"] <= COVERAGE[1]
    assert model["nmae"] < MAX_NMAE["pv"]
    assert report["days_with_weather"] == report["days"]


@pytest.mark.requirement("RF-09")
def test_a_forecast_issued_later_is_never_read():
    """A weather forecast issued after the issue time must not enter the inputs, nor change them (T3)."""
    _, pv_kw, weather = home(40, seed=12)
    issue = START + timedelta(days=30, hours=10)
    later = dict(weather)
    for valid in list(later):
        if valid > issue:  # a much sunnier forecast, issued one minute after the issue time
            later[valid] = [*later[valid], (issue + timedelta(minutes=1), 1000.0, 30.0, 0.0)]

    def rows(forecasts):
        inputs = build_inputs(
            Home(TZ), {"target": pv_kw}, weather_from_dict(forecasts), START, issue + 25 * HOUR, HOUR, 24
        )
        return table("pv", "24h", inputs, np.array([inputs.position(issue)]), training=False)

    before, after = rows(weather), rows(later)
    for name, values in before.items():
        np.testing.assert_array_equal(values, after[name], err_msg=name)


@pytest.mark.requirement("RF-09")
def test_the_archive_lead_follows_the_issue_time():
    """An archive forecast issued a day before reaches a forecast; its own-hour run reaches only the past hours."""
    valid = datetime(2025, 3, 2, 12, tzinfo=UTC)
    stored = weather_arrays([(valid - timedelta(days=1), valid, 500.0, 10.0), (valid, valid, 800.0, 12.0)])
    start = valid - timedelta(days=2)
    inputs = build_inputs(Home(TZ), {"target": {}}, stored, start, valid + 2 * HOUR, HOUR, 24)
    issue = inputs.position(valid - timedelta(hours=5))
    assert inputs.forecast["irradiance"][issue, 5] == 0.5  # the run of the day before, in kW/m²
    assert inputs.series["irradiance"][inputs.position(valid)] == 0.8  # the hour's own run, once the hour is there


def evidently_psi(reference_values, current_values):
    """PSI of Evidently on two samples, or skip when Evidently cannot run here."""
    try:
        import pandas as pd
        from evidently import Dataset, DataDefinition, Report
        from evidently.metrics import ValueDrift
    except Exception:  # noqa: BLE001 - not installed, or not working with this pandas
        pytest.skip("Evidently is not available here")
    definition = DataDefinition(numerical_columns=["x"])
    current = Dataset.from_pandas(pd.DataFrame({"x": current_values}), data_definition=definition)
    past = Dataset.from_pandas(pd.DataFrame({"x": reference_values}), data_definition=definition)
    result = Report([ValueDrift(column="x", method="psi")]).run(current, past)
    return float(result.dict()["metrics"][0]["value"])


@pytest.mark.requirement("RF-09")
@pytest.mark.parametrize("shift", [0.0, 0.3, 1.5])
def test_our_psi_equals_evidently(shift):
    rng = np.random.default_rng(int(shift * 10))
    past = rng.normal(1.0, 0.3, 4000)
    recent = rng.normal(1.0 + shift, 0.3, 700)
    expected = evidently_psi(past, recent)
    # Evidently bins both samples together (Sturges); the same bins give the same index with our code
    edges = np.histogram_bin_edges(np.concatenate([past, recent]), bins="sturges")
    ours = psi(reference(past, edges=edges), recent)
    assert ours == pytest.approx(expected, rel=1e-9)


nist = pytest.mark.skipif(not (DATA / "PV-hour.parquet").exists(), reason="NIST data not on this machine")


@nist
@pytest.mark.requirement("RF-07")
def test_nist_consumption_study_beats_the_rule_with_a_calibrated_band(tmp_path):
    pytest.importorskip("pandas")
    from housemind.simulation import read_nist

    load, _ = read_nist(DATA.parents[1])
    end = max(load) + HOUR
    data = payload(
        "consumption",
        {t: v for t, v in load.items() if t >= end - timedelta(days=200)},
        {},
        end,
        timezone="America/New_York",
        holidays="US",
    )
    saved = study.FOLDS, study.ISSUE_EVERY
    study.FOLDS, study.ISSUE_EVERY = 3, {"24h": 3 * HOUR, "2h": HOUR}
    try:
        result = study.run_study(data, tmp_path, minutes=5, trials=1)
    finally:
        study.FOLDS, study.ISSUE_EVERY = saved
    report = result["report"]
    assert report["cv"]["model"]["pinball"] < BEAT_BASELINE * report["cv"]["baseline"]["pinball"]
    assert COVERAGE[0] <= report["coverage"]["calibrated"] <= COVERAGE[1]
