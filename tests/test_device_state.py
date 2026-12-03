"""The real state of the battery and of the water heater, from their sensors (HOUSE-108).

The setup takes the sensors of the battery's charge and power and of the tank's temperature; the connector reads
them and sends the state; each plan starts from it when it is recent and plausible, and the device models learn the
tank's losses and the battery's capacity and efficiency from them.
"""

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
import synthetic
import yaml
from conftest import EXAMPLE
from test_closed_loop import config as loop_config  # noqa: F401 - fixtures of the closed loop
from test_closed_loop import history, models, world  # noqa: F401
from test_device_models import FakeBus
from test_planner import day_profile, forecast_event
from test_setup import draft

from housemind.common.config import ConfigError, load_config
from housemind.common.events import STATE_UPDATED, DeviceState, StateUpdated
from housemind.common.store import open_store
from housemind.connector.probe import candidates
from housemind.connector.readings import Reading, problem
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.connector.series import battery_charge, tank_temperature
from housemind.connector.live import live
from housemind.connector.state import send_state
from housemind.planner.api import PlannerApi
from housemind.planner.device_models import fit_battery, fit_tank_temperature
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS as PLANNER
from housemind.planner.state import RECENT, start_state, tank_heat
from housemind.simulation import simulate_home
from housemind.web.setup import home_file

NOW = datetime(2026, 3, 4, 23, tzinfo=UTC)
SOC = {"source": "sensor.battery_level", "kind": "state_of_charge", "unit": "%"}
BATTERY_POWER = {"source": "sensor.battery_power", "kind": "power", "unit": "W"}
TANK = [
    {"source": "sensor.boiler_top", "kind": "temperature", "unit": "°C"},
    {"source": "sensor.boiler_bottom", "kind": "temperature", "unit": "°C"},
]


def measured_home(tmp_path):
    """The example home with a water heater, and the state sensors of its battery and tank."""
    raw = load_config(EXAMPLE).model_dump(mode="json", by_alias=True, exclude_none=True)
    raw["sensors"]["states"] = [SOC, BATTERY_POWER, *TANK]
    raw["sensors"]["submeters"].append({"source": "sensor.boiler_power", "kind": "power", "unit": "W"})
    for device in raw["devices"]:
        if device["kind"] == "battery":
            device.update(soc=SOC["source"], power=BATTERY_POWER["source"])
    raw["devices"].append(
        {
            "id": "boiler",
            "kind": "water_heater",
            "power": "sensor.boiler_power",
            "temperature": [t["source"] for t in TANK],
            "tank_litres": 150,
            "setpoint_c": 55,
        }
    )
    path = tmp_path / "home.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True))
    return load_config(path), raw, path


def test_the_home_file_takes_the_state_sensors_and_checks_them(tmp_path):
    config, raw, path = measured_home(tmp_path)
    assert {role for role, _ in config.sensors.all()} >= {"state"}
    assert config.device("battery").soc == "sensor.battery_level"
    raw["devices"][0]["soc"] = "sensor.battery_level"  # the heat pump has no charge
    path.write_text(yaml.safe_dump(raw, allow_unicode=True))
    with pytest.raises(ConfigError, match="only a battery"):
        load_config(path)
    raw["devices"][0].pop("soc")
    raw["sensors"]["states"][0] = {**SOC, "unit": "Ah"}
    path.write_text(yaml.safe_dump(raw, allow_unicode=True))
    with pytest.raises(ConfigError, match="unit"):
        load_config(path)


@pytest.mark.requirement("RF-04")
def test_the_setup_page_maps_the_battery_and_tank_sensors(tmp_path):
    sensors = {
        "sensor.battery_level": {"kind": "state_of_charge", "unit": "%"},
        "sensor.battery_power": {"kind": "power", "unit": "W"},
        "sensor.boiler_top": {"kind": "temperature", "unit": "°C"},
    }
    base = draft()
    page = {
        **base,
        "sensors": {**base["sensors"], **sensors},
        "boxes": {
            **base["boxes"],
            "water_heater": ["sensor.boiler_power"],
            "battery_soc": ["sensor.battery_level"],
            "battery_power": ["sensor.battery_power"],
            "tank_temperature": ["sensor.boiler_top"],
        },
        "devices": [{"id": "battery", "kind": "battery", "capacity_kwh": 5}],
    }
    home = home_file(page)
    states = {s["source"] for s in home["sensors"]["states"]}
    assert states == set(sensors)
    battery = next(d for d in home["devices"] if d["kind"] == "battery")
    heater = next(d for d in home["devices"] if d["kind"] == "water_heater")
    assert battery["soc"] == "sensor.battery_level" and battery["power"] == "sensor.battery_power"
    assert heater["temperature"] == "sensor.boiler_top"
    # the battery's power is not a load: it never enters the sum of the submeters
    assert "sensor.battery_power" not in {s["source"] for s in home["sensors"]["submeters"]}
    path = tmp_path / "home.yaml"
    path.write_text(yaml.safe_dump(home, allow_unicode=True))
    load_config(path)
    found = candidates(
        [
            {
                "entity_id": "sensor.soc",
                "state": "50",
                "attributes": {"device_class": "battery", "unit_of_measurement": "%"},
            }
        ]
    )
    assert found[0].config_kind == "state_of_charge"  # any equivalent entity of Home Assistant maps to the same kind


def test_a_charge_out_of_range_is_refused(tmp_path):
    config, _, _ = measured_home(tmp_path)
    declared = {s.source: s for _, s in config.sensors.all()}
    assert problem(Reading("sensor.battery_level", NOW, "120", "%"), declared) == "range"
    assert problem(Reading("sensor.battery_level", NOW, "55", "%"), declared) is None


@pytest.mark.requirement("RF-01")
def test_the_connector_sends_the_measured_state(tmp_path):
    config, _, _ = measured_home(tmp_path)
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    rows = [
        ("sensor.battery_level", NOW - timedelta(minutes=5), 40.0, "%"),
        ("sensor.battery_power", NOW - timedelta(minutes=5), -1200.0, "W"),
        ("sensor.boiler_top", NOW - timedelta(minutes=5), 56.0, "°C"),
        ("sensor.boiler_bottom", NOW - timedelta(minutes=10), 48.0, "°C"),
    ]
    with db:
        db.executemany(
            "INSERT INTO readings (sensor, ts, value, unit, source) VALUES (?, ?, ?, ?, 'ha_statistics_5min')",
            [(s, t.isoformat(), v, u) for s, t, v, u in rows],
        )
    service = SimpleNamespace(name="connector", db=db, config=config, bus=FakeBus())
    states = {s.quantity: s.value for s in send_state(service, NOW)}
    assert states == pytest.approx({"soc_kwh": 2.0, "battery_kw": -1.2, "tank_c": 52.0})  # 40 % of 5 kWh
    assert service.bus.sent[0][0] == STATE_UPDATED and service.bus.sent[0][2]  # retained
    assert send_state(service, NOW + timedelta(hours=2)) == []  # nothing recent: nothing sent
    assert battery_charge(config.device("battery"))(db, config, "1h", "2026-01-01", "2027-01-01") == []
    assert tank_temperature(config.device("boiler"))(db, config, "1h", "2026-01-01", "2027-01-01") == []


def known_state(config, state, fitted=None):
    return SimpleNamespace(config=config, state=dict(state), models=fitted or {})


@pytest.mark.requirement("RNF-07")
def test_a_plan_starts_from_the_measured_state_when_it_is_recent(tmp_path, caplog):
    config, _, _ = measured_home(tmp_path)
    tank = {"ready": True, "params": {"heat_per_c_kwh": 150 * 4.186 / 3600, "e_max_kwh": 2.6}}
    k = known_state(config, {"soc_kwh": 2.5, "heat:boiler": 0.87}, {"boiler": tank})
    measured = {("battery", "soc_kwh"): (1.2, NOW - timedelta(minutes=5)), ("boiler", "tank_c"): (52.0, NOW)}
    with caplog.at_level(logging.WARNING):
        shown = start_state(k, measured, NOW)
    assert k.state["soc_kwh"] == 1.2 and shown["battery"]["source"] == "measured"
    assert "measured 1.20 kWh, estimated 2.50 kWh" in caplog.text  # the gap is logged, the measured one wins
    assert k.state["heat:boiler"] == pytest.approx((52 - 50) * 150 * 4.186 / 3600)
    stale = {("battery", "soc_kwh"): (1.2, NOW - RECENT - timedelta(minutes=1))}
    k = known_state(config, {"soc_kwh": 2.5})
    assert start_state(k, stale, NOW)["battery"]["source"] == "estimated" and k.state["soc_kwh"] == 2.5
    wrong = {("battery", "soc_kwh"): (9.0, NOW)}  # more than the battery holds
    assert start_state(known_state(config, {"soc_kwh": 2.5}), wrong, NOW)["battery"]["source"] == "estimated"
    assert tank_heat(70, tank["params"], 55) == 2.6 and tank_heat(30, tank["params"], 55) == 0.0
    assert tank_heat(52, tank["params"], None) is None  # no setpoint, learned or declared: no conversion


@pytest.mark.requirement("RF-14")
def test_the_planner_keeps_the_state_and_shows_where_it_came_from(tmp_path):
    config, _, _ = measured_home(tmp_path)
    db = open_store(tmp_path / "planner.sqlite", PLANNER)
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    planner = Planner(clock=lambda: NOW)
    planner.on_state(service, StateUpdated(source="connector", states=[
        DeviceState(device="battery", quantity="soc_kwh", value=4.0, measured_at=NOW - timedelta(minutes=3))
    ]))  # fmt: skip
    load, pv = day_profile()
    planner.on_forecast(service, forecast_event("consumption", NOW, load))
    planner.on_forecast(service, forecast_event("pv", NOW, pv))
    assert planner.last_start["soc_kwh"] == 4.0
    shown = PlannerApi(SimpleNamespace(), config, planner, clock=lambda: NOW).plans(db, NOW)["state"]
    assert shown["battery"] == {"source": "measured", "age_s": 180.0, "gap_kwh": 0.0}  # nothing estimated yet
    assert shown["boiler"]["source"] == "estimated" and shown["boiler"]["age_s"] is None


def test_the_tank_model_learns_its_losses_from_the_temperature():
    house = synthetic.device_home(30, seed=2)
    heat_per_c = synthetic.TANK_LITRES * 4.186 / 3600
    temp = 50.0 + house["tank_heat"] / heat_per_c  # the setpoint at 5 °C above the bottom of the band
    found = fit_tank_temperature(temp, house["water_heater"], house["quarter_hour"], synthetic.TANK_LITRES)
    assert found.ready, found.reason
    assert found.params["standing_loss_kwh_per_day"] == pytest.approx(synthetic.TANK_LOSS_KWH_DAY, rel=0.05)
    assert found.params["cop"] == pytest.approx(synthetic.TANK_COP, rel=0.1)
    assert 54 < found.params["setpoint_c"] < 57
    assert not fit_tank_temperature(temp[:96], house["water_heater"][:96], house["quarter_hour"][:96], 150).ready


def test_the_battery_model_checks_capacity_and_efficiency():
    rng = np.random.default_rng(4)
    steps, true_capacity, eta, declared = 96 * 20, 9.0, 0.94, 10.0
    soc, read, power = 4.5, [], []
    for k in range(steps):
        if k % 4 == 0:  # an hour at a time: charge when low, discharge when high, else either or rest
            p = 2.0 if soc < 2.5 else -2.0 if soc > 6.5 else float(rng.choice([-2.0, 0.0, 2.0]))
        read.append(soc / true_capacity * declared)  # a share read with the declared capacity, kWh
        power.append(p)
        soc += (eta * max(p, 0) - max(-p, 0) / eta) * 0.25
    power = np.array(power)
    found = fit_battery(np.array(read) + rng.normal(0, 0.01, steps), power, declared)
    assert found.ready, found.reason
    assert found.params["efficiency"] == pytest.approx(eta, abs=0.03)
    assert found.params["capacity_kwh"] == pytest.approx(true_capacity, rel=0.08)
    assert not found.params["capacity_as_declared"]


@pytest.mark.requirement("RNF-07")
def test_closed_loop_with_measured_state_noise_and_stale_readings(loop_config, world, models):  # noqa: F811
    cfg = loop_config.model_copy(
        update={
            "devices": [
                d.model_copy(update={"temperature": "sensor.living_room_temperature", "setpoint_c": 55.0})
                if d.kind == "water_heater"
                else d
                for d in loop_config.devices
            ]
        }
    )
    measured = simulate_home(cfg, world.__class__(**{**world.__dict__, "measured": True, "stale_every": 4}), models, 12)
    estimated = simulate_home(cfg, world, models, 12)
    assert measured.breaks == [] and measured.fallbacks == 0
    assert 6 <= measured.measured < 12  # the stale readings fall back to the estimate
    assert measured.soc_error_kwh <= max(estimated.soc_error_kwh, 0.2)


def test_the_power_now_of_the_home_and_of_each_device(tmp_path):
    """HOUSE-150: the scene and the map show what the home and each device use now, from their power sensors; a
    sensor that has not read in the last minutes, or an energy counter, gives nothing rather than a guess."""
    config = load_config(EXAMPLE)
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    rows = [
        ("sensor.home_power", NOW - timedelta(minutes=5), 2300.0, "W"),
        ("sensor.washing_machine_power", NOW - timedelta(minutes=5), 450.0, "W"),
        ("sensor.dishwasher_power", NOW - timedelta(minutes=40), 1800.0, "W"),  # too old to be "now"
        ("sensor.inverter_energy", NOW - timedelta(minutes=5), 1234.0, "kWh"),  # a counter, not a power
    ]
    with db:
        db.executemany(
            "INSERT INTO readings (sensor, ts, value, unit, source) VALUES (?, ?, ?, ?, 'ha_statistics_5min')",
            [(s, t.isoformat(), v, u) for s, t, v, u in rows],
        )
    found = live(db, config, NOW)
    assert found["consumption"] == pytest.approx(2.3)
    assert found["pv"] is None
    assert found["devices"] == {"washing_machine": pytest.approx(0.45)}
    assert found["at"] == (NOW - timedelta(minutes=5)).isoformat()
    assert live(db, config, NOW + timedelta(hours=1)) == {"devices": {}, "pv": None, "consumption": None, "at": None}
