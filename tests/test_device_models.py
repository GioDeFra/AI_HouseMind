"""Device models learned on each home (HOUSE-101, D-69).

On a synthetic house whose physics is known in CI, and against the notebooks' own fits on the NIST tables when
they are on this machine (licensed, never in CI).
"""

import json
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import synthetic
from conftest import EXAMPLE

from housemind.common.config import load_config
from housemind.common.events import DEVICES_UPDATED, SeriesPoint, SeriesUpdated, WeatherHour, WeatherUpdated
from housemind.common.store import open_store
from housemind.forecaster.data import store_series, store_weather
from housemind.forecaster.devices import fit_devices, refresh, stored
from housemind.forecaster.schema import MIGRATIONS
from housemind.planner.device_models import (
    fit_cycle,
    fit_humidity,
    fit_tank,
    fit_thermal,
    fit_water_heater,
    rh_from,
    w_from,
    warm,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data")) / "NIST" / "processed"
nist = pytest.mark.skipif(not (DATA / "Dehumidifier-inputs-hour.parquet").exists(), reason="NIST data not here")


@pytest.fixture(scope="module")
def house():
    return synthetic.device_home(60, seed=3)


def test_humidity_ratio_and_relative_humidity_invert_each_other():
    for t in (5.0, 20.0, 30.0):
        assert rh_from(w_from(55.0, t), t) == pytest.approx(55.0)


@pytest.mark.requirement("RF-11")
def test_the_thermal_model_finds_the_house_back(house):
    found = fit_thermal(
        house["temp"],
        house["t_out"],
        house["sun"],
        house["heat_pump"],
        house["dehumidifier"],
        house["occupied"],
        house["local_hour"],
    )
    assert found.ready, found.reason
    coef = np.array(found.params["coefficients"])
    assert coef[0] == pytest.approx(synthetic.THERMAL[0], abs=0.01)
    assert coef[2] == pytest.approx(synthetic.THERMAL[2], abs=0.03)
    assert coef[3] == pytest.approx(synthetic.THERMAL[3], abs=0.03)
    assert set(found.params["seasons"]) == {"cool", "heat"}
    assert found.params["standby_kw"] < found.params["min_kw"] < found.params["compressor_kw"] <= found.params["max_kw"]


@pytest.mark.requirement("RNF-07")
def test_without_enough_data_a_device_stays_out_of_the_plan(house):
    short = {k: v[: 10 * 24] if isinstance(v, np.ndarray) else v for k, v in house.items()}
    found = fit_thermal(
        short["temp"], short["t_out"], short["sun"], short["heat_pump"], short["dehumidifier"], short["occupied"],
        short["local_hour"],
    )  # fmt: skip
    assert not found.ready and "14 giorni" in found.reason
    flat = fit_thermal(
        house["temp"], house["t_out"], house["sun"], np.zeros(len(house["temp"])), house["dehumidifier"],
        house["occupied"], house["local_hour"],
    )  # fmt: skip
    assert not flat.ready  # a heat pump that never ran says nothing about the house
    assert not fit_cycle(np.zeros(96 * 30)).ready
    assert not fit_water_heater(house["water_heater"][: 96 * 5], house["quarter_hour"][: 96 * 5], 150).ready
    assert fit_water_heater(house["water_heater"], house["quarter_hour"], None).reason.startswith("capacità")


@pytest.mark.requirement("RNF-07")
def test_a_dehumidifier_only_on_standby_has_no_effect_on_the_temperature(house):
    standby = np.where(np.arange(len(house["temp"])) % 2, 0.0040, 0.0045)  # as NIST until June: two values
    found = fit_thermal(
        house["temp"], house["t_out"], house["sun"], house["heat_pump"], standby, house["occupied"],
        house["local_hour"],
    )  # fmt: skip
    assert found.ready, found.reason
    coef = np.array(found.params["coefficients"])
    assert coef[4] == 0.0 and found.params["terms_fixed_at_zero"] == ["dehumidifier kW"]
    assert coef[0] == pytest.approx(synthetic.THERMAL[0], abs=0.01)
    assert coef[3] == pytest.approx(synthetic.THERMAL[3], abs=0.03)


@pytest.mark.requirement("RNF-07")
def test_a_heat_pump_that_warms_while_cooling_keeps_the_model_out_of_the_plan():
    rng = np.random.default_rng(5)
    hours = 30 * 24
    t_out = 26 + 4 * np.sin(2 * np.pi * np.arange(hours) / 24)
    hp = np.where(rng.random(hours) < 0.4, 1.2, 0.02)
    temp = np.empty(hours)
    temp[0] = 24.0
    for h in range(hours - 1):  # the "cooling" pushes the house up: a meter on the wrong device, say
        temp[h + 1] = temp[h] + 0.05 * (t_out[h] - temp[h]) + 0.1 * hp[h] + rng.normal(0, 0.05)
    found = fit_thermal(temp, t_out, np.zeros(hours), hp, np.zeros(hours), np.ones(hours), np.arange(hours) % 24)
    assert not found.ready and "segno sbagliato" in found.reason


def test_the_humidity_model_finds_the_dehumidifier_back(house):
    found = fit_humidity(
        house["temp"],
        house["rh"],
        w_from(house["rh_out"], house["t_out"]),
        warm(house["t_out"], min_periods=12),
        house["dehumidifier"],
        house["heat_pump"],
        house["occupied"],
        house["local_hour"],
    )
    assert found.ready, found.reason
    coef = found.params["coefficients"]
    assert coef[0] == pytest.approx(synthetic.HUMIDITY[0], abs=0.02)
    assert coef[1] == pytest.approx(synthetic.HUMIDITY[1], abs=0.1)
    assert found.params["on_kw"] == pytest.approx(0.3)


def test_the_tank_model_from_the_water_heater_power(house):
    with_heat = fit_tank(
        house["hot_water_heat"].reshape(-1, 96).sum(1) + synthetic.TANK_LOSS_KWH_DAY,
        house["water_heater"].reshape(-1, 96).sum(1) * 0.25,
    )
    # heat put back = heat drawn + losses: with both known the regression gives the COP and no losses left
    assert with_heat[0] == pytest.approx(synthetic.TANK_COP, rel=0.1)
    found = fit_water_heater(house["water_heater"], house["quarter_hour"], synthetic.TANK_LITRES, cop=2.5)
    assert found.ready
    assert found.params["heat_pump_kw"] == pytest.approx(synthetic.TANK_KW)
    assert found.params["standing_loss_kwh_per_day"] == pytest.approx(synthetic.TANK_LOSS_KWH_DAY, rel=0.5)
    assert found.params["drawn_kwh_per_day"] == pytest.approx(house["hot_water_heat"].sum() / 60, rel=0.15)
    assert found.params["e_max_kwh"] == pytest.approx(15 * synthetic.TANK_LITRES * 4.186 / 3600)


def test_the_cycle_profile(house):
    found = fit_cycle(house["washer"])
    assert found.ready
    assert found.params["profile_kw"] == pytest.approx(synthetic.WASHER, rel=0.06)
    assert found.params["energy_kwh"] == pytest.approx(sum(synthetic.WASHER) * 0.25, rel=0.06)


def series_event(quantity, times, values, resolution="1h", device=None):
    points = [SeriesPoint(start=t, kw=float(v)) for t, v in zip(times, values, strict=True)]
    return SeriesUpdated(source="connector", quantity=quantity, resolution=resolution, points=points, device=device)


class FakeBus:
    def __init__(self):
        self.sent = []

    def publish(self, topic, event, retain=False):
        self.sent.append((topic, event, retain))


@pytest.fixture
def device_config():
    config = load_config(EXAMPLE)
    devices = [
        config.device("heat_pump").model_copy(update={"power": "sensor.home_power"}),
        config.device("washing_machine"),
        config.device("battery"),
        config.devices[0].model_copy(
            update={"id": "boiler", "kind": "water_heater", "power": "sensor.dishwasher_power", "tank_litres": 150}
        ),
    ]
    sensors = config.sensors.model_copy(update={"indoor_humidity": config.sensors.indoor_temperature})
    return config.model_copy(update={"devices": devices, "sensors": sensors})


def fill_forecaster(db, house, hours=None):
    times = house["times"][:hours] if hours else house["times"]
    n = len(times)
    store_series(db, series_event("indoor_temperature", times, house["temp"][:n]))
    store_series(db, series_event("indoor_humidity", times, house["rh"][:n]))
    store_series(db, series_event("heat_pump", times, house["heat_pump"][:n]))
    quarters = house["quarters"][: 4 * n]
    store_series(db, series_event("device", quarters, house["washer"][: 4 * n], "15min", "washing_machine"))
    store_series(db, series_event("device", quarters, house["water_heater"][: 4 * n], "15min", "boiler"))
    hours_weather = [
        WeatherHour(
            valid_at=t,
            issued_at=t - timedelta(hours=12),
            irradiance_w_m2=1000 * s,
            temperature_c=float(o),
            humidity=float(r),
        )
        for t, s, o, r in zip(times, house["sun"], house["t_out"], house["rh_out"], strict=False)
    ]
    store_weather(db, WeatherUpdated(source="connector", issued_at=times[0], hours=hours_weather, archive=True))


@pytest.mark.requirement("RF-11")
def test_the_forecaster_fits_the_devices_and_sends_them_to_the_planner(tmp_path, house, device_config):
    db = open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)
    fill_forecaster(db, house)
    now = house["times"][-1] + timedelta(hours=1)
    found = fit_devices(db, device_config, now)
    assert found["heat_pump"].ready, found["heat_pump"].reason
    assert found["washing_machine"].ready and found["boiler"].ready
    assert "battery" not in found  # nameplate values, nothing to learn
    service = SimpleNamespace(name="forecaster", db=db, config=device_config, bus=FakeBus())
    sent = refresh(service, now)
    topic, event, retain = service.bus.sent[0]
    assert topic == DEVICES_UPDATED and retain
    assert event.models == sent == stored(db)
    assert refresh(service, now + timedelta(days=1)) is None  # every model is ready: once a week
    assert refresh(service, now + timedelta(days=7)) is not None


def test_a_device_without_data_is_fitted_again_the_next_day(tmp_path, house, device_config):
    db = open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)
    fill_forecaster(db, house, hours=24 * 5)
    now = house["times"][24 * 5]
    service = SimpleNamespace(name="forecaster", db=db, config=device_config, bus=FakeBus())
    sent = refresh(service, now)
    assert not sent["heat_pump"]["ready"] and not sent["boiler"]["ready"]
    assert refresh(service, now + timedelta(hours=6)) is None
    assert refresh(service, now + timedelta(days=1)) is not None


# --- the NIST tables, when they are on this machine -------------------------------------------------------------


@nist
@pytest.mark.requirement("RF-11")
def test_nist_thermal_model_equals_the_notebook():
    from nist_reference import optimizer_thermal

    coef, slopes, limits, a = optimizer_thermal(DATA)
    found = fit_thermal(
        a["temp"], a["t_out"], a["sun"], a["hp_kw"], a["dehum_kw"], a["occupied"], a["local_hour"], 2.2, a["excluded"]
    )
    assert found.ready
    assert np.allclose(found.params["coefficients"], coef, rtol=1e-9, atol=1e-12)
    assert np.allclose(found.params["slopes"], slopes, atol=1e-12)
    for name, value in limits.items():
        assert found.params[name] == pytest.approx(value)


@nist
def test_nist_humidity_and_tank_equal_the_notebook():
    import pandas as pd

    devices = json.loads((DATA / "Flexible-devices.json").read_text())
    from nist_reference import flexible_humidity

    coef, on_kw, a = flexible_humidity(DATA)
    found = fit_humidity(
        a["temp"], a["rh"], a["w_out"], a["warm"], a["dehum_kw"], a["hp_kw"], a["occupied"], a["local_hour"]
    )
    assert found.ready
    assert np.allclose(found.params["coefficients"], coef, rtol=1e-9, atol=1e-12)
    assert np.allclose(coef, devices["dehumidifier"]["coefficients"], atol=1e-6)  # as saved by the notebook
    assert found.params["on_kw"] == pytest.approx(on_kw)
    demand = pd.read_parquet(DATA / "Hot-water-demand-15min.parquet")
    daily = demand.groupby(demand.index.tz_convert("America/New_York").date).sum()
    cop, loss = fit_tank(daily["hpwh_heat_kwh"], daily["hpwh_kwh_measured"], daily["hot_water_l"] > 50)
    assert cop == pytest.approx(devices["water_heater"]["cop"], abs=0.01)
    assert loss == pytest.approx(devices["water_heater"]["standing_loss_kwh_per_day"], abs=0.01)


@nist
def test_nist_cycles_on_15_minutes_match_the_notebook_profiles():
    import pandas as pd

    devices = json.loads((DATA / "Flexible-devices.json").read_text())
    sub = pd.read_parquet(DATA / "All-Subsystems-15min.parquet")
    for name, column in (("dryer", "Load_DryerPowerTotal"), ("dishwasher", "Elec_PowerDishwasher")):
        found = fit_cycle(sub[column].fillna(0).to_numpy() / 1000, threshold_kw=0.03)
        assert found.ready
        assert found.params["energy_kwh"] == pytest.approx(devices[name]["energy_kwh"], rel=0.2)
