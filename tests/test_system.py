"""System-level tests: the whole chain, and the closed loop over weeks of a synthetic home."""

import contextlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from conftest import EXAMPLE
from synthetic import HOUR, START, home

from housemind.common.config import load_config
from housemind.common.events import (
    FORECASTS_UPDATED,
    PLAN_UPDATED,
    SERIES_UPDATED,
    WEATHER_UPDATED,
    ForecastsUpdated,
    PlanUpdated,
    SeriesUpdated,
    WeatherUpdated,
)
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.job import Connector
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.forecaster.job import Forecaster, on_series, on_weather
from housemind.forecaster.schema import MIGRATIONS as FORECASTER
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS as PLANNER
from housemind.simulation import simulate


class Broker:
    """An in-memory MQTT broker: what one service publishes reaches the others' handlers, as JSON."""

    def __init__(self):
        self.routes = {}
        self.log = []

    def bus(self):
        broker = self

        class Bus:
            def publish(self, topic, event, retain=False):
                broker.log.append(topic)
                for service, event_type, handler in broker.routes.get(topic, []):
                    handler(service, event_type.from_json(event.to_json()))

        return Bus()

    def on(self, topic, service, event_type, handler):
        self.routes.setdefault(topic, []).append((service, event_type, handler))


class HomeAssistantWithHistory:
    """Statistics of a synthetic home: consumption as a power mean, production as an energy counter."""

    def __init__(self, load, pv):
        self.load, self.pv = load, pv

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def statistics(self, sensors, start, end, period):
        step = timedelta(minutes=5) if period == "5minute" else timedelta(hours=1)
        power, counter, total = [], [], 0.0
        for t, kw in sorted(self.pv.items()):
            total += kw
            if start <= t and t + HOUR <= end and period == "hour":
                counter.append({"start": t.timestamp() * 1000, "end": (t + HOUR).timestamp() * 1000, "sum": total})
        t = start
        while t + step <= end:
            kw = self.load.get(t - timedelta(minutes=t.minute))
            if kw is not None:
                power.append({"start": t.timestamp() * 1000, "end": (t + step).timestamp() * 1000, "mean": kw * 1000})
            t += step
        return {"sensor.home_power": power, "sensor.inverter_energy": counter}


@pytest.mark.requirement("RF-12")
def test_from_home_assistant_to_advice(tmp_path):
    """Connector -> forecaster -> planner, through the events only, ends in a plan for the battery."""
    config = load_config(EXAMPLE)
    load_kw, pv_kw, _ = home(21)
    now = START + 21 * 24 * HOUR + timedelta(minutes=3)
    broker = Broker()

    def service(name, migrations):
        db = open_store(tmp_path / f"{name}.sqlite", migrations)
        settings = Settings.from_env(
            {"HOUSEMIND_DATA": str(tmp_path), "HA_URL": "http://ha:8123", "HA_TOKEN": "x", "HISTORY_DAYS": "30"}
        )
        return SimpleNamespace(name=name, db=db, config=config, bus=broker.bus(), settings=settings)

    connector, forecaster, planner = (
        service("connector", CONNECTOR),
        service("forecaster", FORECASTER),
        service("planner", PLANNER),
    )
    broker.on(SERIES_UPDATED, forecaster, SeriesUpdated, on_series)
    broker.on(WEATHER_UPDATED, forecaster, WeatherUpdated, on_weather)
    plans = Planner(clock=lambda: now)
    broker.on(FORECASTS_UPDATED, planner, ForecastsUpdated, plans.on_forecast)

    weather = {"hourly": {"time": [int((now + k * HOUR).timestamp()) for k in range(48)]}}
    job = Connector(
        connector.settings,
        home_assistant=lambda: HomeAssistantWithHistory(load_kw, pv_kw),
        weather=lambda lat, lon: weather,
        clock=lambda: now,
        archive=lambda *days: {"hourly": {"time": []}},  # never the real archive in a test
    )
    sensors = {}

    def home_assistant_rest(request, timeout):
        sensors[request.full_url.rsplit("/", 1)[1]] = json.loads(request.data)
        return contextlib.nullcontext(SimpleNamespace(status=200))

    job.monitor.opener = home_assistant_rest
    broker.on(FORECASTS_UPDATED, connector, ForecastsUpdated, job.monitor.on_forecast)
    broker.on(PLAN_UPDATED, connector, PlanUpdated, job.monitor.on_plan)
    job(connector)
    Forecaster(tmp_path / "models", clock=lambda: now)(forecaster)

    assert broker.log.count(SERIES_UPDATED) > 0 and FORECASTS_UPDATED in broker.log
    assert "housemind/plan/updated" in broker.log
    plan = planner.db.execute("SELECT * FROM plans").fetchone()
    assert plan is not None
    steps = planner.db.execute("SELECT COUNT(*) FROM plan_steps WHERE device = 'battery'").fetchone()[0]
    assert steps == 24
    # the forecaster has its own copy of the data, received with the events
    copied = forecaster.db.execute("SELECT COUNT(*) FROM observations WHERE kw IS NOT NULL").fetchone()[0]
    assert copied > 24 * 20
    json.dumps(dict(plan))  # the stored plan is plain data
    # and the family sees it in Home Assistant: the forecast in use and the saving of the plan
    job.monitoring(connector, now)
    assert sensors["sensor.housemind_forecast"]["state"] == "baseline"
    assert isinstance(sensors["sensor.housemind_saving"]["state"], float)


@pytest.mark.requirement("RF-11")
@pytest.mark.requirement("RNF-07")
def test_closed_loop_over_two_weeks():
    """A simulated fortnight: the bill goes down, no limit is ever broken, better forecasts save more."""
    config = load_config(EXAMPLE)
    load_kw, pv_kw, weather = home(56, seed=3)
    end = START + 56 * 24 * HOUR
    start = end - timedelta(days=14)
    results = {m: simulate(config, load_kw, pv_kw, start, end, m, weather) for m in ("baseline", "model", "perfect")}
    for r in results.values():
        assert r.hours == 14 * 24
        assert r.limit_breaks == 0 and r.over_contract_hours == 0
        assert r.cost_eur < r.cost_without_eur  # threshold requirement: never worse than without HouseMind
    assert results["perfect"].cost_eur <= results["baseline"].cost_eur + 0.01
    assert results["model"].forecast_pinball < results["baseline"].forecast_pinball
