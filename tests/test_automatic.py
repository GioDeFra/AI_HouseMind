"""Automatic mode for each device (HOUSE-118, D-36): the plan's first hour as Home Assistant service calls."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import EXAMPLE
from test_device_models import FakeBus
from test_planner import day_profile, forecast_event

from housemind.common.config import load_config
from housemind.common.events import CommandRequest
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.commands import Commander, matches
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.planner.commands import command_for
from housemind.planner.home import STEP, HomePlan, battery_rule
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS as PLANNER

NOW = datetime(2026, 3, 4, 11, tzinfo=UTC)  # noon in Rome


def plan_with(devices=None, charge=0.0, discharge=0.0, grid=0.0):
    times = [NOW + k * STEP for k in range(96)]
    return HomePlan(
        times, [charge] * 96, [discharge] * 96, [2.5] * 96, [grid] * 96, 1.0, 1.2, False, devices=devices or {}
    )


def device(config, device_id, **update):
    return config.device(device_id).model_copy(update=update)


@pytest.mark.requirement("RF-11")
def test_the_battery_keeps_its_own_rule_and_charges_from_the_grid_only_when_planned():
    """D-78, as the notebook's replay: surplus stored, deficit covered, grid charge only when the plan wants it."""
    assert battery_rule(-1.2, 0.0) == (1.2, 0.0) and battery_rule(0.8, 0.0) == (0.0, 0.8)
    assert battery_rule(0.8, 2.0) == (2.0, 0.0)  # a cheap hour: it charges and does not cover the home
    assert battery_rule(-1.2, 0.5) == (1.2, 0.0)  # the surplus is larger than the planned charge
    config = load_config(EXAMPLE)
    select = device(config, "battery", control="select.battery_mode")
    number = device(config, "battery", control="number.battery_power")
    cheap = plan_with(charge=2.0, grid=2.5)  # 0.5 kW of home and 2 kW into the battery, all from the grid
    assert cheap.grid_charge_kw[0] == pytest.approx(2.0)
    assert command_for(select, cheap, None)["data"] == {"option": "charge"}
    assert command_for(number, cheap, None)["data"] == {"value": 2.0}
    covering = plan_with(discharge=1.5)  # the plan expects the battery to cover 1.5 kW: its own rule does that
    assert command_for(select, covering, None)["data"] == {"option": "self_consumption"}
    assert command_for(number, covering, None)["data"] == {"value": -1.5}


def test_each_kind_of_device_gets_its_own_service_call():
    config = load_config(EXAMPLE)
    battery = device(config, "battery", control="number.battery_power")
    found = command_for(battery, plan_with(charge=2.0), None)
    assert (found["domain"], found["service"], found["data"], found["expect"]) == (
        "number", "set_value", {"value": 2.0}, {"state": 2.0}
    )  # fmt: skip
    mode = command_for(device(config, "battery", control="select.battery_mode"), plan_with(discharge=1.5), None)
    assert mode["data"] == {"option": "self_consumption"}
    heat_pump = device(config, "heat_pump", control="climate.heat_pump")
    planned = {
        "heat_pump": {
            "kind": "heat_pump",
            "kw": [1.0] * 96,
            "temp": [21.3],
            "running": [True],
            "low": [20.0],
            "high": [22.0],
        }
    }
    found = command_for(heat_pump, plan_with(planned), None)
    assert found["service"] == "set_temperature" and found["data"] == {"temperature": 21.5}
    boiler = config.devices[0].model_copy(
        update={"id": "boiler", "kind": "water_heater", "control": "water_heater.boiler", "setpoint_c": 55}
    )
    model = {"params": {"heat_per_c_kwh": 0.174}}
    planned = {"boiler": {"kind": "tank", "kw": [0.8] * 96, "heat": [1.0, 1.2, 1.4, 1.74] + [1.0] * 92}}
    assert command_for(boiler, plan_with(planned), model)["data"] == {"temperature": 60.0}  # 50 °C + 1.74 / 0.174
    washer = device(config, "washing_machine", control="switch.washer")
    now = {"washing_machine": {"kind": "cycle", "kw": [0.5] * 96, "starts": {7: 0}}}
    later = {"washing_machine": {"kind": "cycle", "kw": [0.5] * 96, "starts": {7: 12}}}
    assert command_for(washer, plan_with(now), None)["service"] == "turn_on"
    assert command_for(washer, plan_with(later), None) is None  # its start is later
    dryer = device(config, "washing_machine", control="button.washer_start")
    assert command_for(dryer, plan_with(now), None)["service"] == "press"
    assert command_for(device(config, "battery", control="light.x"), plan_with(charge=1.0), None) is None
    assert command_for(device(config, "battery"), plan_with(charge=1.0), None) is None  # no entity: advice only


@pytest.fixture
def automatic(tmp_path):
    raw = load_config(EXAMPLE)
    devices = [
        d.model_copy(update={"control": "number.battery_power"}) if d.kind == "battery" else d for d in raw.devices
    ]
    config = raw.model_copy(update={"devices": devices})
    db = open_store(tmp_path / "planner.sqlite", PLANNER)
    with db:
        db.execute("INSERT INTO device_modes (device, mode) VALUES ('battery', 'automatic')")
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    return Planner(clock=lambda: NOW), service


def plan_once(planner, service, at=NOW):
    load, pv = day_profile()
    planner.on_forecast(service, forecast_event("consumption", at, load[11:] + load[:11]))
    planner.on_forecast(service, forecast_event("pv", at, pv[11:] + pv[:11]))
    return [e for topic, e, _ in service.bus.sent if topic == "housemind/commands/request"]


@pytest.mark.requirement("RF-11")
def test_only_devices_in_automatic_get_commands_once(automatic):
    planner, service = automatic
    (command,) = plan_once(planner, service)
    assert command.device == "battery" and command.entity == "number.battery_power" and command.service == "set_value"
    row = service.db.execute("SELECT * FROM commands").fetchone()
    assert row["plan_id"] == 1 and row["result"] == "pending" and json.loads(row["call"])["domain"] == "number"
    planner.plan(service, NOW, reason="rules")  # the same plan again: the same call is not sent twice
    assert len([t for t, *_ in service.bus.sent if t == "housemind/commands/request"]) == 1
    with service.db:
        service.db.execute("UPDATE device_modes SET mode = 'advice'")
    planner.plan(service, NOW + timedelta(hours=3), reason="rules")
    assert len([t for t, *_ in service.bus.sent if t == "housemind/commands/request"]) == 1  # advice: nothing sent


class HomeAssistant:
    """Records the service calls and answers the states of the entities."""

    def __init__(self, states=None, fail=False):
        self.calls, self.states, self.fail = [], states or {}, fail

    def __call__(self, request, timeout):
        if self.fail:
            raise OSError("connection refused")
        path = request.full_url.split("/api/", 1)[1]
        if request.get_method() == "POST":
            body = json.loads(request.data)
            self.calls.append((path, body))
            if path == "services/number/set_value":
                self.states[body["entity_id"]] = {"state": str(body["value"]), "attributes": {}}
            payload = b"[]"
        else:
            payload = json.dumps(self.states.get(path.split("/", 1)[1])).encode()
        return Response(payload)


class Response:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def connector(tmp_path, ha, clock):
    config = load_config(EXAMPLE)
    config = config.model_copy(
        update={
            "devices": [
                d.model_copy(update={"control": "number.battery_power"}) if d.kind == "battery" else d
                for d in config.devices
            ]
        }
    )
    settings = Settings.from_env({"HA_URL": "http://supervisor/core", "HA_TOKEN": "t" * 20})
    service = SimpleNamespace(
        name="connector", db=open_store(tmp_path / "c.sqlite", CONNECTOR), config=config, bus=FakeBus()
    )
    return Commander(settings, clock, opener=ha), service


def command(value=2.0, entity="number.battery_power"):
    return CommandRequest(
        source="planner", command_id=1, device="battery", entity=entity, domain="number", service="set_value",
        data={"value": value}, expect={"state": value},
    )  # fmt: skip


@pytest.mark.requirement("RF-01")
def test_the_connector_calls_home_assistant_and_reads_back(tmp_path):
    clock = [NOW]
    ha = HomeAssistant()
    commander, service = connector(tmp_path, ha, lambda: clock[0])
    commander.on_command(service, command())
    assert ha.calls == [("services/number/set_value", {"entity_id": "number.battery_power", "value": 2.0})]
    clock[0] = NOW + timedelta(minutes=2)
    commander.check(service, clock[0])
    assert [e.result for _, e, _ in service.bus.sent] == ["sent", "confirmed"]
    commander.on_command(service, command(entity="switch.oven"))  # only the entity the setup chose for the device
    assert service.bus.sent[-1][1].result == "failed" and len(ha.calls) == 1
    offline, offline_service = connector(tmp_path / "x", HomeAssistant(fail=True), lambda: NOW)
    offline.on_command(offline_service, command())
    assert offline_service.bus.sent[-1][1].result == "failed"


def test_what_is_read_back_matches_what_was_asked():
    assert matches({"state": 2.0}, {"state": "2.0"}) and matches({"state": "on"}, {"state": "on"})
    assert matches({"attribute": "temperature", "value": 21.5}, {"state": "heat", "attributes": {"temperature": 21.5}})
    assert not matches({"state": "on"}, {"state": "off"}) and not matches({"state": 1}, None)
    assert matches({}, None)  # a button has nothing to read back
