"""2-hour models every 15 minutes and the heat pump forecast (HOUSE-95, D-60)."""

import math
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from conftest import EXAMPLE
from synthetic import HOUR, START, home
from test_forecaster import FakeBus

from housemind.common.config import load_config
from housemind.common.events import ForecastsUpdated, SeriesPoint, SeriesUpdated, WeatherHour, WeatherUpdated
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.job import Connector
from housemind.connector.readings import Reading, ingest
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.connector.series import heat_pump
from housemind.forecaster.data import Home, observations, store_series, store_weather
from housemind.forecaster.job import Forecaster
from housemind.forecaster.model import apply_platt, calibrate, champion, model_forecast, platt, train
from housemind.forecaster.schema import MIGRATIONS
from housemind.planner.job import Planner

TZ = ZoneInfo("Europe/Rome")
QUARTER = timedelta(minutes=15)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)


def heat_pump_home(raw):
    """The example home with a heat pump power sensor and an indoor humidity sensor."""
    raw["sensors"]["submeters"].append({"source": "sensor.heat_pump_power", "kind": "power", "unit": "W"})
    raw["sensors"]["indoor_humidity"] = {"source": "sensor.living_room_humidity", "kind": "humidity", "unit": "%"}
    raw["devices"][0]["power"] = "sensor.heat_pump_power"
    return raw


def quarters(days, seed=0):
    """15-minute consumption, production, heat pump and indoor data, and hourly weather forecasts."""
    rng = np.random.default_rng(seed)
    load, pv, heat, indoor, weather = {}, {}, {}, {}, {}
    for k in range(days * 96):
        t = START + k * QUARTER
        hour = (t.hour + 1) % 24 + t.minute / 60
        sun = max(math.sin(math.pi * (hour - 6) / 13), 0) if 6 <= hour <= 19 else 0.0
        outdoor = 6 + 7 * math.sin(2 * math.pi * (k // 96) / 11) + 6 * sun  # cold and mild spells of a few days
        level = 1 + 0.5 * math.sin(2 * math.pi * k / 96 / 9)  # the home's level moves over the days
        load[t] = level * (0.4 + 1.4 * (18 <= hour < 21)) + rng.normal(0, 0.08)
        pv[t] = max(3.5 * sun * (0.6 + 0.4 * math.sin(k / 400)) + rng.normal(0, 0.03), 0.0)
        running = (outdoor < 5 or hour < 7 or hour >= 17) and outdoor < 12 and rng.random() < 0.9
        heat[t] = max(1.6 - 0.08 * outdoor + rng.normal(0, 0.05), 0.2) if running else 0.04
        indoor[t] = 20.5 + (0.5 if running else -0.3) + rng.normal(0, 0.1)
        if t.minute == 0:
            weather[t] = [(t - timedelta(days=1), 800 * sun, outdoor, 30.0)]
    return load, pv, heat, indoor, weather


def receive(db, quantity, series, resolution):
    points = [SeriesPoint(start=t, kw=v) for t, v in sorted(series.items())]
    store_series(db, SeriesUpdated(source="connector", quantity=quantity, resolution=resolution, points=points))


def hourly(series):
    found = {}
    for t, v in series.items():
        found.setdefault(t.replace(minute=0), []).append(v)
    return {t: sum(v) / len(v) for t, v in found.items() if len(v) == 4}


def receive_all(db, days, seed=0, fine=True):
    load, pv, heat, indoor, weather = quarters(days, seed)
    for quantity, series in (("consumption", load), ("pv", pv), ("heat_pump", heat), ("indoor_humidity", indoor)):
        receive(db, quantity, hourly(series), "1h")
        if fine:
            receive(db, quantity, series, "15min")
    for valid, found in weather.items():
        for issued, irradiance, temperature, cloud in found:
            hour = WeatherHour(valid_at=valid, irradiance_w_m2=irradiance, temperature_c=temperature, cloud_cover=cloud)
            store_weather(db, WeatherUpdated(source="connector", issued_at=issued, hours=[hour]))
    return load, heat


def test_the_connector_sends_15_minute_series_and_the_heat_pump(home_raw, write_config, tmp_path):
    from housemind.common.config import load_config as load

    config = load(write_config(heat_pump_home(home_raw)))
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    start = datetime(2026, 3, 1, 10, tzinfo=UTC)
    readings = [
        Reading(sensor, start + k * timedelta(minutes=5), value, "W")
        for k in range(24)
        for sensor, value in (("sensor.home_power", 1500.0), ("sensor.heat_pump_power", 800.0))
    ]
    ingest(db, readings, config, "ha_statistics_5min")
    from housemind.connector.intervals import build_intervals

    for resolution in ("15min", "1h"):
        build_intervals(db, config, resolution, start, start + 2 * HOUR)
    assert [p.kw for p in heat_pump(db, config, "1h", start.isoformat(), (start + 2 * HOUR).isoformat())] == [0.8, 0.8]
    service = SimpleNamespace(name="connector", db=db, config=config, bus=FakeBus())
    now = start + 2 * HOUR + timedelta(minutes=3)
    Connector(Settings.from_env(), clock=lambda: now).publish_series(service, start, start + 2 * HOUR)
    sent = {(e.quantity, e.resolution): len(e.points) for _, e in service.bus.sent}
    assert sent[("consumption", "15min")] == 8 and sent[("heat_pump", "15min")] == 8
    assert sent[("heat_pump", "1h")] == 2


def test_the_2_hour_forecast_comes_from_the_24_hour_one_until_there_is_enough_15_minute_history(db, tmp_path):
    config = load_config(EXAMPLE)
    load_kw, _, weather = home(20)
    from test_forecaster import receive as receive_hourly

    receive_hourly(db, "consumption", load_kw, weather)
    service = SimpleNamespace(name="forecaster", db=db, config=config, bus=FakeBus())
    now = START + 20 * 24 * HOUR + timedelta(minutes=17)
    Forecaster(tmp_path / "models", clock=lambda: now)(service)
    events = [e for _, e in service.bus.sent if isinstance(e, ForecastsUpdated) and e.quantity == "consumption"]
    two_hours = [e for e in events if e.horizon == "2h"]
    assert two_hours and two_hours[0].method == "24h" and two_hours[0].issued_at == START + 20 * 24 * HOUR + QUARTER
    assert [s.valid_at for s in two_hours[0].steps] == [START + 20 * 24 * HOUR + k * HOUR for k in range(3)]


@pytest.mark.requirement("RF-07")
def test_the_2_hour_models_forecast_every_15_minutes(db, tmp_path, home_raw, write_config):
    receive_all(db, 40, seed=1)
    config = load_config(write_config(heat_pump_home(home_raw)))
    place = Home.of(config)
    now = START + timedelta(days=40)
    model_id, report = train(db, "consumption", place, now, tmp_path / "models", horizon="2h")
    assert champion(db, "consumption", "2h")["id"] == model_id, report
    issue = now - 3 * HOUR + QUARTER  # a quarter past: the hourly targets start there
    steps = model_forecast(db, "consumption", issue, place, "2h")
    assert [t for t, *_ in steps] == [issue, issue + HOUR]
    pv_id, report = train(db, "pv", place, now, tmp_path / "models", horizon="2h")
    assert pv_id is not None and champion(db, "pv", "2h") is not None, report
    steps = model_forecast(db, "pv", issue, place, "2h")
    assert [t for t, *_ in steps] == [issue + k * QUARTER for k in range(8)]
    # the forecaster then sends the 2-hour model, every quarter of an hour
    service = SimpleNamespace(name="forecaster", db=db, config=config, bus=FakeBus())
    forecaster = Forecaster(tmp_path / "models", clock=lambda: issue + timedelta(minutes=2))
    assert forecaster.forecast_2h(service, "consumption", place, issue)
    event = service.bus.sent[-1][1]
    assert event.horizon == "2h" and event.method.startswith("model-v") and len(event.steps) == 2


@pytest.mark.requirement("RF-07")
def test_the_heat_pump_is_forecast_in_two_stages_with_its_nearly_off_hours(db, tmp_path, home_raw, write_config):
    _, heat = receive_all(db, 60, seed=2, fine=False)
    config = load_config(write_config(heat_pump_home(home_raw)))
    assert Forecaster(tmp_path).quantities(config) == ["non_controllable", "consumption", "pv", "heat_pump"]
    place = Home.of(config)
    assert "indoor_humidity" in place.sources() and "indoor_temperature" in place.sources()
    now = START + timedelta(days=60)
    model_id, report = train(db, "heat_pump", place, now, tmp_path / "models")
    row = champion(db, "heat_pump")
    assert row is not None and row["id"] == model_id, report
    assert row["error"] < 0.85 * row["baseline_error"]
    steps = model_forecast(db, "heat_pump", now - 24 * HOUR, place)
    q = np.array([s[1:] for s in steps])
    actual = np.array([observations(db, "heat_pump").get(t) for t, *_ in steps])
    off = actual < 0.1
    assert len(steps) == 24 and np.all(q[:, 0] <= q[:, 1]) and np.all(q[:, 1] <= q[:, 2])
    assert np.abs(q[off, 1] - actual[off]).mean() < 0.3  # nearly-off hours forecast near the off level
    found = calibrate(db, "heat_pump", place, now)
    assert isinstance(found, dict)
    stored = db.execute("SELECT COUNT(*) FROM calibrations WHERE model_id = ?", (model_id,)).fetchone()[0]
    assert stored == 1 and model_forecast(db, "heat_pump", now - 24 * HOUR, place)


def test_platt_moves_a_probability_that_runs_too_high():
    rng = np.random.default_rng(0)
    truth = rng.uniform(0.05, 0.6, 5000)
    outcome = (rng.random(5000) < truth).astype(float)
    reported = np.clip(truth + 0.3, 0, 0.99)  # learned on colder months: too sure the heat pump runs
    beta = platt(reported, outcome)
    calibrated = apply_platt(reported, beta)
    assert abs(calibrated.mean() - outcome.mean()) < abs(reported.mean() - outcome.mean()) / 3


def test_the_planner_plans_on_the_24_hour_forecasts_and_reads_the_2_hour_ones():
    planner = Planner(clock=lambda: START)
    service = SimpleNamespace(name="planner", config=load_config(EXAMPLE), bus=FakeBus())
    event = ForecastsUpdated(
        source="forecaster", issued_at=START, quantity="consumption", horizon="2h", method="24h", steps=[]
    )
    planner.on_forecast(service, event)
    assert service.bus.sent == []  # no plan from a 2-hour forecast: the next hourly plan reads it (HOUSE-102)
    assert planner.forecasts == {("consumption", "2h"): event}
