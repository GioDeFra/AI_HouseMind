"""Closed loop with real commands (HOUSE-121): the planner's commands go through the connector's Commander to a
simulated Home Assistant, which drives the devices of the synthetic home and is read back every hour. On this
machine, the same loop against the NIST test home in a real Home Assistant (deploy/test-home.yaml)."""

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from test_closed_loop import DATA_ROOT, history, models, world  # noqa: F401 - fixtures of the synthetic home
from test_closed_loop import config as base_config  # noqa: F401

from housemind.common.times import floor
from housemind.connector.commands import Commander
from housemind.connector.monitoring import post
from housemind.simulation import HomeAssistantLink, SimulatedHomeAssistant, read_series, simulate_home
from housemind.testhome import devices
from housemind.testhome.replay import HOUR, state_of

HOURS = 12
NOW = datetime(2026, 5, 1, tzinfo=UTC)
CONTROLS = {"battery": "number.battery_power", "boiler": "water_heater.boiler", "dehumidifier": "switch.dehumidifier"}


@pytest.fixture(scope="module")
def config(base_config):  # noqa: F811
    devices = [
        d.model_copy(update={"control": CONTROLS[d.id], **({"setpoint_c": 55.0} if d.id == "boiler" else {})})
        if d.id in CONTROLS
        else d
        for d in base_config.devices
    ]
    return base_config.model_copy(update={"devices": devices})


@pytest.fixture(scope="module")
def advice(config, world, models):  # noqa: F811
    return simulate_home(config, world, models, HOURS)


@pytest.mark.requirement("RNF-07")
def test_commands_are_applied_and_no_limit_is_broken(config, world, models, advice):  # noqa: F811
    ha = SimulatedHomeAssistant(CONTROLS)
    found = simulate_home(config, world, models, HOURS, home_assistant=ha)
    assert found.breaks == [] and found.fallbacks == 0
    results = [c["result"] for c in found.commands]
    assert (
        results
        and set(results) <= {"confirmed", "refused", "replaced"}
        and results.count("confirmed") >= len(results) // 2
    )
    assert {path.split("/")[1] for path, _ in ha.calls} >= {"number", "water_heater", "switch"}
    assert all(c["plan_id"] for c in found.commands)
    # the devices did what the plan said: the bill is close to the simulation that carries out the plan itself; the
    # battery's power entity holds the hour's expected surplus or deficit, where its own rule follows each quarter
    assert found.cost_eur == pytest.approx(advice.cost_eur, abs=max(0.3, 0.3 * abs(advice.cost_eur)))
    assert found.cold_kwh <= advice.cold_kwh + 0.3
    assert set(found.modes.values()) >= {"automatic"}


@pytest.mark.requirement("RNF-07")
def test_a_change_by_hand_is_respected(config, world, models):  # noqa: F811
    ha = SimulatedHomeAssistant(CONTROLS, manual={3: ("number.battery_power", 2.0)})  # charging, by hand
    found = simulate_home(config, world, models, HOURS, home_assistant=ha)
    battery = [c for c in found.commands if c["device"] == "battery"]
    overridden = [c for c in battery if c["result"] == "overridden"]
    assert len(overridden) == 1
    paused_at = datetime.fromisoformat(overridden[0]["confirmed_at"])
    later = [datetime.fromisoformat(c["sent_at"]) for c in battery if c["id"] > overridden[0]["id"]]
    assert all(t >= paused_at + timedelta(hours=4) for t in later)  # nothing during the pause of 4 hours
    assert later, "after the pause the battery is commanded again"
    assert found.breaks == []


@pytest.mark.requirement("RNF-07")
def test_the_breaker_trips_when_the_device_does_not_answer(config, world, models):  # noqa: F811
    ha = SimulatedHomeAssistant(CONTROLS, deaf={"number.battery_power"})
    found = simulate_home(config, world, models, HOURS, home_assistant=ha)
    battery = [c["result"] for c in found.commands if c["device"] == "battery"]
    assert battery[:3] == ["not_followed"] * 3 and len(battery) == 3  # then back to advice: no more commands
    assert found.modes["battery"] == "advice" and found.modes["boiler"] == "automatic"
    assert any("battery" in n.message for n in found.notifications)
    assert found.breaks == []


def test_the_link_to_a_real_home_assistant_sets_reads_and_drops_what_a_deaf_device_gets():
    behind = SimulatedHomeAssistant(())  # stands for Home Assistant's REST API
    ha = HomeAssistantLink("http://127.0.0.1:8123", "t" * 20, {"battery"}, deaf={"number.dead"}, opener=behind,
                           manual={2: ("climate.heat_pump", 20.5)})  # fmt: skip
    ha.set("input_number.battery_power", 1.5)
    ha.set("input_boolean.dehumidifier", True)
    ha.by_hand(1)
    ha.by_hand(2)
    assert ha.state("input_number.battery_power") == "1.5" and ha.state("input_boolean.dehumidifier") == "on"
    assert ha.attribute("climate.heat_pump", "temperature") == 20.5
    assert ha.state("switch.missing") is None
    commander = Commander(ha, lambda: NOW, opener=ha)
    commander.call("services/number/set_value", {"entity_id": "number.dead", "value": 2.0})
    assert ha.calls[-1][0] == "services/number/set_value" and ha.state("number.dead") is None  # never reached it


# The NIST test home in Home Assistant (deploy/test-home.yaml), on this machine only: its consumption and PV from
# data/test-home.csv, every device in automatic mode on the entities of deploy/homeassistant/configuration.yaml.
TEST_HOME_URL = os.environ.get("TEST_HOME_URL")  # such as http://127.0.0.1:8123
TOKEN_FILE = Path(os.environ.get("TEST_HOME_TOKEN_FILE", "/run/housemind/testhome/homeassistant"))
TEST_HOME_HOURS = 24
TEST_HOME_CONTROLS = {
    "battery": devices.BATTERY,
    "boiler": devices.WATER_HEATER,
    "heat_pump": devices.HEAT_PUMP,
    "dehumidifier": devices.DEHUMIDIFIER,
    **devices.CYCLES,
}
needs_test_home = pytest.mark.skipif(
    not (TEST_HOME_URL and TOKEN_FILE.exists() and (DATA_ROOT / "test-home.csv").exists()),
    reason="the NIST test home in Home Assistant runs on the development PC only (TEST_HOME_URL)",
)


@pytest.fixture(scope="module")
def test_home(base_config, world):  # noqa: F811
    """The same home and devices, with the NIST home's consumption and PV at the same local hours."""
    load, pv = read_series(DATA_ROOT / "test-home.csv", "time", "consumption_kw", "pv_kw")
    start = datetime(2015, 5, 1, 6, tzinfo=UTC)  # a Friday at 2:00 in New York, as the synthetic home in Rome
    hours = [start + k * timedelta(hours=1) for k in range(len(world.load_kw) // 4)]
    nist = world.__class__(**{
        **vars(world),
        "load_kw": np.repeat([load.get(t) or 0.0 for t in hours], 4) * 0.6,  # without what the plan moves
        "pv_kw": np.repeat([pv.get(t) or 0.0 for t in hours], 4),
    })  # fmt: skip
    config = base_config.model_copy(update={"devices": [
        d.model_copy(update={"control": TEST_HOME_CONTROLS.get(d.id), **({"setpoint_c": 55.0} if d.id == "boiler" else {})})
        for d in base_config.devices
    ]})  # fmt: skip
    return config, nist


def link(battery_kw=0.0, **kwargs):
    ha = HomeAssistantLink(TEST_HOME_URL, TOKEN_FILE.read_text().strip(), TEST_HOME_CONTROLS, **kwargs)
    for entity, value in (
        (devices.BATTERY, battery_kw), (devices.WATER_HEATER, 55), (devices.HEAT_PUMP, 21.0),
        (devices.DEHUMIDIFIER, False),
    ):  # fmt: skip
        ha.set(entity, value)  # every run starts from the same entities
    return ha


@needs_test_home
@pytest.mark.requirement("RNF-07")
def test_the_replay_adds_the_power_of_the_commanded_devices():
    ha = link()
    home, t0 = devices.TestDevices(water_c=55.0), datetime.now(UTC)
    base, _ = home.step(ha.read, t0)
    ha.set(devices.BATTERY, 2.0)
    charging, _ = home.step(ha.read, t0 + timedelta(minutes=5))
    assert charging == pytest.approx(base + 2.0)  # 2 kW more from the grid
    sensor = SimpleNamespace(source="sensor.test_home_consumption", unit="W")
    assert float(state_of(sensor, {floor(t0, HOUR): 1.0}, timedelta(0), t0, charging)["state"]) == pytest.approx(
        1000 * (1.0 + charging)
    )
    home.water_c = 45.0  # the tank is cold: its thermostat switches the heating on
    _, sensors = home.step(ha.read, t0 + timedelta(minutes=10))
    post(TEST_HOME_URL, ha.ha_token, f"states/{devices.WATER_TEMPERATURE}", sensors[devices.WATER_TEMPERATURE])
    for _ in range(20):
        if ha.state(devices.WATER_HEATING) == "on":
            break
        time.sleep(0.5)
    heating, _ = home.step(ha.read, t0 + timedelta(minutes=15))
    assert heating == pytest.approx(charging + devices.WATER_KW)
    ha.set(devices.BATTERY, 0.0)


@pytest.fixture(scope="module")
def test_home_advice(test_home, models):  # noqa: F811
    config, nist = test_home
    return simulate_home(config, nist, models, TEST_HOME_HOURS)


@needs_test_home
@pytest.mark.requirement("RNF-07")
def test_the_nist_test_home_follows_the_commands(test_home, models, test_home_advice):  # noqa: F811
    config, nist = test_home
    ha = link()
    found = simulate_home(config, nist, models, TEST_HOME_HOURS, home_assistant=ha)
    results = [c["result"] for c in found.commands]
    print("test home:", {r: results.count(r) for r in set(results)}, f"{found.cost_eur:.2f} €",
          f"against {test_home_advice.cost_eur:.2f} €", {p.split("/")[1] for p, _ in ha.calls})  # fmt: skip
    assert found.breaks == [] and found.fallbacks == 0
    assert results and set(results) <= {"confirmed", "refused", "replaced"}
    assert {path.split("/")[1] for path, _ in ha.calls} >= {"input_number", "climate", "input_boolean"}
    last = [c for c in found.commands if c["device"] == "battery" and c["result"] == "confirmed"][-1]
    assert float(ha.state(devices.BATTERY)) == pytest.approx(last["value"])  # what Home Assistant holds now
    assert found.cost_eur == pytest.approx(
        test_home_advice.cost_eur, abs=max(0.3, 0.1 * abs(test_home_advice.cost_eur))
    )
    assert found.cold_kwh <= test_home_advice.cold_kwh + 0.3
    assert found.comfort_ch <= 3.0  # its thermostat follows the setpoints: a few °C·h a day, as in the study
    assert "input_button" in {path.split("/")[1] for path, _ in ha.calls}  # the washing machine was started


@needs_test_home
@pytest.mark.requirement("RNF-07")
def test_the_nist_test_home_respects_a_change_by_hand_and_trips_the_breaker(test_home, models):  # noqa: F811
    config, nist = test_home
    found = simulate_home(config, nist, models, HOURS, home_assistant=link(manual={3: (devices.BATTERY, 2.0)}))
    battery = [c for c in found.commands if c["device"] == "battery"]
    (overridden,) = [c for c in battery if c["result"] == "overridden"]
    paused_at = datetime.fromisoformat(overridden["confirmed_at"])
    later = [datetime.fromisoformat(c["sent_at"]) for c in battery if c["id"] > overridden["id"]]
    assert later and all(t >= paused_at + timedelta(hours=4) for t in later)
    found = simulate_home(
        config, nist, models, HOURS, home_assistant=link(4.2, deaf={devices.BATTERY})
    )  # stuck at 4.2 kW
    assert [c["result"] for c in found.commands if c["device"] == "battery"] == ["not_followed"] * 3
    assert found.modes["battery"] == "advice" and any("battery" in n.message for n in found.notifications)
    assert found.breaks == []
