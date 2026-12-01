import json
from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from conftest import EXAMPLE
from synthetic import HOUR, START, home

from housemind.common.config import load_config
from housemind.common.events import SeriesPoint, SeriesUpdated, TrainingDecision, WeatherHour, WeatherUpdated
from housemind.common.store import open_store
from housemind.forecaster.baseline import baseline_forecast
from housemind.forecaster.data import Home, build_inputs, store_series, store_weather, weather_from_dict
from housemind.forecaster.features import table
from housemind.forecaster.job import Forecaster
from housemind.forecaster.metrics import coverage, pinball, psi, reference
from housemind.forecaster.model import (
    champion,
    forecast_rows,
    load,
    model_forecast,
    predict_parts,
    promote,
    rollback,
    spec_for,
    train,
)
from housemind.forecaster.monitor import (
    active_source,
    ask_before_training,
    data_drift,
    decide,
    evaluate_day,
    level_change,
    retraining_due,
    suspicious,
)
from housemind.forecaster.schema import MIGRATIONS

TZ = ZoneInfo("Europe/Rome")
SIGNATURE = spec_for("consumption", "24h", Home(TZ).sources()).signature


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)


def receive(db, quantity, series, weather=None):
    """Store data as the connector's events would bring them."""
    points = [SeriesPoint(start=t, kw=v) for t, v in sorted(series.items())]
    store_series(db, SeriesUpdated(source="connector", quantity=quantity, resolution="1h", points=points))
    for valid, forecasts in (weather or {}).items():
        for issued, irradiance, temperature, cloud in forecasts:
            hour = WeatherHour(valid_at=valid, irradiance_w_m2=irradiance, temperature_c=temperature, cloud_cover=cloud)
            store_weather(db, WeatherUpdated(source="connector", issued_at=issued, hours=[hour]))


def test_baseline_uses_the_same_hour_of_the_last_two_weeks():
    obs = {START + h * HOUR: float(h % 24) for h in range(20 * 24)}
    issue = START + 20 * 24 * HOUR
    steps = baseline_forecast(obs, issue, TZ)
    assert len(steps) == 24
    t, p10, p50, p90 = steps[5]
    assert t == issue + 5 * HOUR and p10 == p50 == p90 == 5.0


def test_baseline_needs_some_history():
    obs = {START + h * HOUR: 1.0 for h in range(48)}
    assert baseline_forecast(obs, START + 48 * HOUR, TZ) == []


@pytest.mark.requirement("RF-09")
def test_no_value_from_the_future_enters_a_forecast():
    """Changing anything after the issue time must not change the inputs or the baseline (T3)."""
    load, _, weather = home(30)
    issue = START + 25 * 24 * HOUR
    future = {t: (v if t + HOUR <= issue else v * 10 + 5) for t, v in load.items()}

    def rows(series):
        inputs = build_inputs(
            Home(TZ), {"target": series}, weather_from_dict(weather), START, issue + 25 * HOUR, HOUR, 24
        )
        found = table("consumption", "24h", inputs, np.array([inputs.position(issue)]), training=False)
        return {k: v for k, v in found.items() if k not in ("y", "y_norm")}

    now, later = rows(load), rows(future)
    for name, values in now.items():
        np.testing.assert_array_equal(values, later[name], err_msg=name)
    assert baseline_forecast(load, issue, TZ) == baseline_forecast(future, issue, TZ)


@pytest.mark.requirement("RF-07")
def test_consumption_model_beats_the_baseline_and_is_calibrated(db, tmp_path):
    load_kw, _, weather = home(70, seed=1)
    receive(db, "consumption", load_kw, weather)
    now = START + 70 * 24 * HOUR
    model_id, report = train(db, "consumption", TZ, now, tmp_path / "models")
    row = champion(db, "consumption")
    assert row is not None and row["id"] == model_id, report
    # the versioned model is loaded back from the registry, as in production
    assert row["error"] < 0.85 * row["baseline_error"]
    assert 0.5 <= row["coverage"] <= 0.95  # raw quantiles; the study calibrates the band (HOUSE-93)
    steps = model_forecast(db, "consumption", now - 24 * HOUR, TZ)
    assert [t for t, *_ in steps] == [now - 24 * HOUR + k * HOUR for k in range(24)]
    q = np.array([s[1:] for s in steps])
    assert np.all(q[:, 0] <= q[:, 1]) and np.all(q[:, 1] <= q[:, 2]) and np.all(q >= 0)


@pytest.mark.requirement("RF-06")
def test_solar_model_follows_the_weather_forecast(db, tmp_path):
    _, pv_kw, weather = home(70, seed=2)
    receive(db, "pv", pv_kw, weather)
    now = START + 70 * 24 * HOUR
    train(db, "pv", TZ, now, tmp_path / "models")
    row = champion(db, "pv")
    assert row is not None and row["error"] < 0.7 * row["baseline_error"]
    model = load(row["file"])
    _, _, rows = forecast_rows(db, "pv", TZ, now - 24 * HOUR)
    sunny = dict(rows)
    for name in ("sun_target_forecast", "sun_window_forecast", "sun_horizon_mean_forecast"):
        sunny[name] = rows[name] + 0.3
    sunny["physical"] = rows["physical"] + 0.3 * rows["ratio_3d"]
    # metamorphic: more sun forecast never means less production forecast
    assert np.all(predict_parts(model, sunny)[:, 1] >= predict_parts(model, rows)[:, 1] - 0.05)


def test_too_little_data_means_baseline_only(db, tmp_path):
    load_kw, _, _ = home(10)
    receive(db, "consumption", load_kw)
    model_id, report = train(db, "consumption", TZ, START + 10 * 24 * HOUR, tmp_path)
    assert model_id is None and report == "not enough data yet"


def add_model(db, version, status, error=0.1, features=json.dumps(SIGNATURE)):
    with db:
        return db.execute(
            "INSERT INTO models (quantity, horizon, version, trained_at, error, file, status, features)"
            " VALUES ('consumption', '24h', ?, '2026-03-01T00:00:00+00:00', ?, 'f', ?, ?)",
            (version, error, status, features),
        ).lastrowid


def test_a_bad_version_can_be_rolled_back(db):
    add_model(db, 1, "champion")
    promote(db, add_model(db, 2, "challenger"))
    assert champion(db, "consumption")["version"] == 2
    assert rollback(db, "consumption") == 1
    assert champion(db, "consumption")["version"] == 1
    # with nothing older left, a rollback leaves the baseline rule alone
    assert rollback(db, "consumption") is None
    assert champion(db, "consumption") is None


def score(db, day, source, value):
    with db:
        db.execute(
            "INSERT INTO evaluations (day, quantity, source, pinball, mae, coverage, n)"
            " VALUES (?, 'consumption', ?, ?, 0, 0.8, 24)",
            (day.isoformat(), source, value),
        )


@pytest.mark.requirement("RF-09")
def test_model_waits_in_shadow_then_falls_back_when_worse(db):
    add_model(db, 1, "champion")
    days = [START + timedelta(days=d) for d in range(6)]
    for day in days[:2]:
        score(db, day, "baseline", 0.20)
        score(db, day, "model-v1", 0.10)
    assert active_source(db, "consumption") == "baseline"  # two days of shadow are not enough
    score(db, days[2], "baseline", 0.20)
    score(db, days[2], "model-v1", 0.10)
    assert active_source(db, "consumption") == "model-v1"
    for day in days[3:6]:
        score(db, day, "baseline", 0.10)
        score(db, day, "model-v1", 0.15)
    # three days worse than the rule: back to the rule, and a new training is due (concept drift)
    assert active_source(db, "consumption") == "baseline"
    assert "worse than the baseline" in retraining_due(db, "consumption", {}, days[5])


def test_data_drift_is_measured_against_the_training_data():
    rng = np.random.default_rng(0)
    ref = reference(rng.normal(1.0, 0.2, 5000))
    assert psi(ref, rng.normal(1.0, 0.2, 500)) < 0.1
    assert psi(ref, rng.normal(1.8, 0.2, 500)) > 0.25


def test_nightly_scores_compare_every_source(db):
    obs = {START + h * HOUR: 1.0 for h in range(48)}
    receive(db, "consumption", obs)
    with db:
        for h in range(24):
            valid = (START + h * HOUR).isoformat()
            db.execute(
                "INSERT INTO forecasts VALUES ('2026-03-01T00:00:00+00:00', ?, 'consumption', '24h', 0.8, 1.0, 1.2,"
                " 'consumption:baseline')",
                (valid,),
            )
    result = evaluate_day(db, "consumption", START)
    # P10 and P90 at 0.2 from the truth cost 0.1 * 0.2 each; P50 is exact
    assert result["baseline"]["pinball"] == pytest.approx(0.04 / 3)
    assert result["baseline"]["coverage"] == 1 and result["baseline"]["mae"] == 0


def test_metrics():
    y = np.array([1.0, 2.0, 3.0])
    q = np.array([[0.5, 1.0, 1.5], [1.0, 2.0, 3.0], [1.0, 2.0, 2.5]])
    # row by row: (0.05 + 0 + 0.05) + (0.1 + 0 + 0.1) + (0.2 + 0.5 + 0.45), over 9 quantile values
    assert pinball(y, q) == pytest.approx(1.45 / 9)
    assert coverage(y, q[:, 0], q[:, 2]) == pytest.approx(2 / 3)


class FakeBus:
    def __init__(self):
        self.sent = []

    def publish(self, topic, event, retain=False):
        self.sent.append((topic, event))


def test_forecaster_sends_the_baseline_first(db, tmp_path):
    config = load_config(EXAMPLE)
    load_kw, pv_kw, weather = home(20)
    receive(db, "consumption", load_kw, weather)
    receive(db, "pv", pv_kw)
    service = SimpleNamespace(name="forecaster", db=db, config=config, bus=FakeBus())
    now = START + 20 * 24 * HOUR + timedelta(minutes=7)
    Forecaster(tmp_path / "models", clock=lambda: now)(service)
    forecasts = [event for topic, event in service.bus.sent if topic == "housemind/forecasts/updated"]
    sent = {event.quantity: event for event in forecasts if event.horizon == "24h"}
    assert set(sent) == {"consumption", "pv"}
    assert sent["consumption"].method == "baseline" and len(sent["consumption"].steps) == 24
    stored = db.execute("SELECT COUNT(*) FROM forecasts WHERE source = 'consumption:baseline'").fetchone()[0]
    assert stored == 24


def drifted_home(db, tmp_path, factor):
    """Ten weeks of a home, a model trained on them, then two weeks with consumption multiplied by ``factor``."""
    load_kw, _, weather = home(84, seed=1)
    cut = START + 70 * 24 * HOUR
    receive(db, "consumption", {t: v * factor if t >= cut else v for t, v in load_kw.items()}, weather)
    train(db, "consumption", TZ, cut, tmp_path / "models")
    return START + 84 * 24 * HOUR


def test_a_moderate_change_is_drift_and_triggers_training(db, tmp_path):
    now = drifted_home(db, tmp_path, 1.3)
    drift = data_drift(db, "consumption", TZ, now)
    assert drift["scale"] > 0.25 and drift["yesterday"] < 0.25  # the level moved, the daily shape did not
    assert not suspicious(level_change(db, "consumption", TZ, now))
    assert retraining_due(db, "consumption", drift, now).startswith("data drift")
    stored = db.execute("SELECT COUNT(*) FROM drift WHERE quantity = 'consumption'").fetchone()[0]
    assert stored == len(drift)


@pytest.mark.requirement("RF-09")
def test_a_sudden_change_waits_for_the_administrator(db, tmp_path):
    now = drifted_home(db, tmp_path, 4.0) + timedelta(minutes=5)
    assert suspicious(level_change(db, "consumption", TZ, now))
    config = load_config(EXAMPLE)
    service = SimpleNamespace(name="forecaster", db=db, config=config, bus=FakeBus())
    forecaster = Forecaster(tmp_path / "models", clock=lambda: now)
    versions = db.execute("SELECT COUNT(*) FROM models").fetchone()[0]
    forecaster.daily(service, "consumption", TZ, now, now)
    forecaster.daily(service, "consumption", TZ, now, now)  # asked once, not every night
    notes = [e for topic, e in service.bus.sent if topic == "housemind/notifications/send"]
    assert len(notes) == 1 and "times the usual" in notes[0].message
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == versions  # nothing trained
    forecaster.on_decision(service, TrainingDecision(source="web", quantity="consumption", approve=True))
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == versions + 1
    assert db.execute("SELECT status FROM training_requests").fetchone()["status"] == "done"


def test_a_refused_training_is_not_asked_again_for_a_week(db, tmp_path):
    now = drifted_home(db, tmp_path, 4.0)
    assert ask_before_training(db, "consumption", "level", now)
    assert decide(db, "consumption", False, now)
    assert ask_before_training(db, "consumption", "level", now + timedelta(days=3)) is None
    assert ask_before_training(db, "consumption", "level", now + timedelta(days=8))


def test_a_model_trained_with_other_inputs_is_not_used(db, tmp_path):
    load_kw, _, weather = home(40)
    receive(db, "consumption", load_kw, weather)
    now = START + 40 * 24 * HOUR
    model_id, _ = train(db, "consumption", TZ, now, tmp_path / "models")
    row = champion(db, "consumption")
    assert json.loads(row["features"]) == SIGNATURE
    assert model_forecast(db, "consumption", now, TZ)
    # the code now computes one more input: the stored version must not be fed the new columns
    older = {"version": SIGNATURE["version"], "names": SIGNATURE["names"][:-1]}
    with db:
        db.execute("UPDATE models SET features = ? WHERE id = ?", (json.dumps(older), model_id))
    assert model_forecast(db, "consumption", now, TZ) == []
    reason = retraining_due(db, "consumption", {}, now, Home(TZ).sources())
    assert reason == "the model was trained with other inputs"
    new_id, _ = train(db, "consumption", TZ, now, tmp_path / "models")  # no comparison with the old columns
    assert champion(db, "consumption")["id"] == new_id


def test_the_forecaster_starts_when_the_first_data_arrive(db, tmp_path):
    config = load_config(EXAMPLE)
    service = SimpleNamespace(name="forecaster", db=db, config=config, bus=FakeBus())
    now = START + 40 * 24 * HOUR + timedelta(hours=9, minutes=2)
    forecaster = Forecaster(tmp_path / "models", clock=lambda: now)
    forecaster(service)  # nothing received yet: nothing done, nothing marked as done
    assert service.bus.sent == []
    load_kw, _, weather = home(40)
    first_week = {t: v for t, v in load_kw.items() if t < START + 7 * 24 * HOUR}
    receive(db, "consumption", first_week, weather)  # the history arrives a week at a time, oldest first
    forecaster(service)
    # the device models go out with the first data (HOUSE-101); no forecast yet
    sent = [e for topic, e in service.bus.sent if topic == "housemind/forecasts/updated"]
    assert sent == [] and db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 0
    receive(db, "consumption", load_kw)
    forecaster(service)  # same hour: the forecast goes out as soon as the recent days are there
    sent = [e for topic, e in service.bus.sent if topic == "housemind/forecasts/updated"]
    assert [(e.quantity, e.horizon) for e in sent] == [("consumption", "24h"), ("consumption", "2h")]
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 0  # tried with the first week: next try next hour
    now += HOUR
    forecaster(service)  # the next hour trains, without waiting for tomorrow
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 1
    now += HOUR
    forecaster(service)  # a version exists: no more hourly trainings, the daily rules take over
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 1
