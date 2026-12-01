import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import EXAMPLE

from housemind.common.config import load_config
from housemind.common.events import ForecastStep, ForecastsUpdated
from housemind.common.store import open_store
from housemind.planner.battery import RESERVE, check, plan_battery
from housemind.planner.job import NOTIFY_FROM_EUR, Planner, battery_of
from housemind.planner.schema import MIGRATIONS
from housemind.planner.tariff import band, buy_price

HOURS = 24
FLAT = [0.25] * HOURS


@pytest.fixture
def config():
    return load_config(EXAMPLE)


@pytest.fixture
def battery(config):
    return battery_of(config)


def day_profile():
    load = [0.4] * 7 + [1.5, 1.2] + [0.5] * 9 + [2.0] * 4 + [0.6] * 2
    pv = [0.0] * 7 + [0.5, 1.5, 2.5, 3.2, 3.5, 3.5, 3.2, 2.5, 1.5, 0.5] + [0.0] * 7
    return load, pv


def test_time_bands():
    assert band(datetime(2026, 3, 4, 10)) == "F1"  # Wednesday morning
    assert band(datetime(2026, 3, 4, 20)) == "F2"
    assert band(datetime(2026, 3, 7, 10)) == "F2"  # Saturday
    assert band(datetime(2026, 3, 8, 10)) == "F3"  # Sunday
    assert band(datetime(2026, 3, 4, 2)) == "F3"


def test_prices_come_from_the_contract(config):
    assert buy_price(config.tariff, datetime(2026, 3, 4, 10)) == 0.30
    assert buy_price(config.tariff.model_copy(update={"buy_eur_kwh": 0.2}), datetime(2026, 3, 4, 10)) == 0.2


def test_the_battery_stores_the_midday_sun_for_the_evening(battery):
    load, pv = day_profile()
    plan = plan_battery(load, pv, FLAT, 0.10, battery, soc0_kwh=battery.capacity_kwh * RESERVE)
    assert not plan.fallback
    assert sum(plan.charge_kw[9:16]) > 1.0
    assert sum(plan.discharge_kw[18:22]) > 1.0
    assert plan.cost_eur < plan.cost_without_eur


@pytest.mark.requirement("RNF-07")
def test_limits_hold_whatever_the_forecasts(battery):
    """Random and extreme forecasts, prices and starting charge: the plan never leaves the battery's limits."""
    rng = np.random.default_rng(0)
    for _ in range(200):
        load = rng.choice([0.0, 0.3, 2.0, 15.0], HOURS) * rng.uniform(0.5, 1.5, HOURS)
        pv = rng.choice([0.0, 1.0, 6.0, 40.0], HOURS) * rng.uniform(0.5, 1.5, HOURS)
        buy = rng.uniform(-0.05, 0.8, HOURS)
        soc0 = rng.uniform(-5, 20)
        plan = plan_battery(load.tolist(), pv.tolist(), buy.tolist(), 0.1, battery, soc0, contracted_kw=3.0)
        assert not check(plan, battery, RESERVE * battery.capacity_kwh, 3.0)
        assert all(abs(c) < 1e-6 or abs(d) < 1e-6 for c, d in zip(plan.charge_kw, plan.discharge_kw, strict=True))


@pytest.mark.requirement("RNF-07")
def test_missing_forecasts_leave_the_battery_alone(battery):
    load, pv = day_profile()
    load[5] = None
    plan = plan_battery(load, pv, FLAT, 0.10, battery, 2.0)
    assert plan.fallback and plan.reason == "forecasts missing"
    assert not any(plan.charge_kw) and not any(plan.discharge_kw)
    nan_plan = plan_battery([float("nan")] * HOURS, pv, FLAT, 0.10, battery, 2.0)
    assert nan_plan.fallback


@pytest.mark.requirement("RNF-07")
def test_the_battery_never_pushes_the_home_over_the_contracted_power(battery):
    load = [2.8] * HOURS
    prices = [0.05] * 6 + [0.6] * 18  # cheap night: charging from the grid pays off
    plan = plan_battery(load, [0.0] * HOURS, prices, 0.0, battery, battery.capacity_kwh * RESERVE, contracted_kw=3.0)
    assert max(plan.grid_kw) <= 3.0 + 1e-6


@pytest.mark.requirement("RF-11")
def test_a_plan_never_costs_more_than_doing_nothing(battery):
    rng = np.random.default_rng(1)
    for _ in range(50):
        load = rng.uniform(0.2, 3.0, HOURS).tolist()
        pv = np.maximum(rng.normal(1.0, 1.5, HOURS), 0).tolist()
        buy = rng.uniform(0.1, 0.5, HOURS).tolist()
        plan = plan_battery(load, pv, buy, 0.08, battery, 3.0)
        # starting charge left in the battery is not counted, so compare against keeping it there
        assert plan.cost_eur <= plan.cost_without_eur + 1e-6


def test_metamorphic_a_dearer_hour_never_gets_more_grid_energy(battery):
    load, pv = day_profile()
    base = plan_battery(load, pv, FLAT, 0.10, battery, 2.0)
    for hour in (8, 19, 20):
        dearer = FLAT.copy()
        dearer[hour] = 0.6
        changed = plan_battery(load, pv, dearer, 0.10, battery, 2.0)
        assert max(changed.grid_kw[hour], 0) <= max(base.grid_kw[hour], 0) + 1e-6


def test_metamorphic_more_sun_never_costs_more(battery):
    load, pv = day_profile()
    base = plan_battery(load, pv, FLAT, 0.10, battery, 2.0)
    sunnier = plan_battery(load, [p * 1.3 for p in pv], FLAT, 0.10, battery, 2.0)
    assert sunnier.cost_eur <= base.cost_eur + 1e-6


@pytest.mark.requirement("RNF-03")
def test_a_plan_takes_far_less_than_a_minute(battery):
    load, pv = day_profile()
    began = time.perf_counter()
    for _ in range(20):
        plan_battery(load, pv, FLAT, 0.10, battery, 2.0, contracted_kw=4.5)
    assert (time.perf_counter() - began) / 20 < 1.0


class FakeBus:
    def __init__(self):
        self.sent = []

    def publish(self, topic, event, retain=False):
        self.sent.append((topic, event))


def forecast_event(quantity, issued_at, values):
    steps = [
        ForecastStep(valid_at=issued_at + timedelta(hours=k), p10=v * 0.8, p50=v, p90=v * 1.2)
        for k, v in enumerate(values)
    ]
    return ForecastsUpdated(source="forecaster", issued_at=issued_at, quantity=quantity, method="baseline", steps=steps)


def test_planner_plans_when_both_forecasts_arrive(config, tmp_path):
    db = open_store(tmp_path / "planner.sqlite", MIGRATIONS)
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    issued = datetime(2026, 3, 4, 23, tzinfo=UTC)  # midnight in Rome
    load, pv = day_profile()
    planner = Planner(clock=lambda: issued)
    planner.on_forecast(service, forecast_event("consumption", issued, load))
    assert service.bus.sent == []  # waits for the solar forecast of the same hour
    planner.on_forecast(service, forecast_event("pv", issued, pv))
    topics = [topic for topic, _ in service.bus.sent]
    assert topics[0] == "housemind/plan/updated"
    plan_event = service.bus.sent[0][1]
    assert not plan_event.fallback and plan_event.estimated_saving_eur > 0
    steps = db.execute("SELECT COUNT(*) FROM plan_steps WHERE device = 'battery'").fetchone()[0]
    assert steps == 96  # every 15 minutes of the next 24 hours
    assert "batteria" in db.execute("SELECT text FROM advice").fetchone()["text"]
    assert plan_event.estimated_saving_eur >= NOTIFY_FROM_EUR
    assert len(topics) == 1  # midnight is in the quiet hours: the advice waits on the pages (D-72)


@pytest.mark.requirement("RF-16")
def test_small_savings_stay_silent(config, tmp_path):
    db = open_store(tmp_path / "planner.sqlite", MIGRATIONS)
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    issued = datetime(2026, 3, 4, 23, tzinfo=UTC)
    planner = Planner(clock=lambda: issued)
    planner.on_forecast(service, forecast_event("consumption", issued, [0.3] * 24))
    planner.on_forecast(service, forecast_event("pv", issued, [0.0] * 24))
    assert [topic for topic, _ in service.bus.sent] == ["housemind/plan/updated"]
    # the advice is kept for the pages, but nobody is notified
    assert db.execute("SELECT COUNT(*) FROM advice WHERE notified_to IS NOT NULL").fetchone()[0] == 0


@pytest.mark.requirement("RF-11")
def test_the_plan_starts_from_the_consumption_without_the_measured_devices(config, tmp_path):
    """D-42: with the forecast of the consumption without the devices, each measured device is added back with its
    own usual power, and the forecast of the whole consumption is not read."""
    from housemind.common.devices import plans_measured_devices
    from housemind.common.events import SeriesPoint, SeriesUpdated
    from housemind.forecaster.job import Forecaster

    assert plans_measured_devices(config) and Forecaster(tmp_path).quantities(config)[0] == "non_controllable"
    db = open_store(tmp_path / "planner.sqlite", MIGRATIONS)
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    issued = datetime(2026, 3, 4, 23, tzinfo=UTC)
    planner = Planner(clock=lambda: issued)
    week = [issued - timedelta(days=7) + k * timedelta(minutes=15) for k in range(7 * 96)]
    points = [SeriesPoint(start=t, kw=0.3) for t in week]  # the washing machine uses 0.3 kW on average
    planner.on_series(
        service, SeriesUpdated(source="connector", quantity="device", resolution="15min", points=points,
                               device="washing_machine")
    )  # fmt: skip
    _, pv = day_profile()
    planner.on_forecast(service, forecast_event("consumption", issued, [9.0] * 24))  # never read
    planner.on_forecast(service, forecast_event("non_controllable", issued, [0.5] * 24))
    planner.on_forecast(service, forecast_event("pv", issued, pv))
    plan = planner.last_plan
    assert not plan.fallback
    assert plan.without_kw[0] == pytest.approx(0.5 + 0.3 - pv[0])
