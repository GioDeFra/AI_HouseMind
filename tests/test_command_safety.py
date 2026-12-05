"""Safety of the commands (HOUSE-119, RNF-07): checked before they go, a change made by hand wins, a device that
does not follow goes back to advice."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from conftest import EXAMPLE
from test_automatic import NOW, HomeAssistant, automatic, command, connector, device, plan_once, plan_with  # noqa: F401

from housemind.common.config import load_config
from housemind.common.events import CommandResult
from housemind.common.rules import default_rules
from housemind.planner.commands import command_for, problems
from housemind.planner.modes import modes


@pytest.mark.requirement("RNF-07")
def test_a_command_beyond_the_limits_or_the_comfort_band_is_refused():
    config = load_config(EXAMPLE)
    rules = default_rules(config.devices)
    battery = device(config, "battery", control="number.battery_power")  # 2.5 kW each way, 5 kWh
    too_much = {**command_for(battery, plan_with(charge=2.0), None), "value": 3.0}  # a value past the inverter
    assert problems(battery, too_much, plan_with(charge=3.0), rules, None) == ["charge of 3.0 kW above the maximum"]
    low = plan_with(discharge=1.0)
    low.soc = [0.3] * 96  # below the 10 % reserve
    assert problems(battery, command_for(battery, low, None), low, rules, None) == [
        "the charge would fall below the reserve"
    ]
    heat_pump = device(config, "heat_pump", control="climate.heat_pump")
    hot = plan_with(
        {
            "heat_pump": {
                "kind": "heat_pump",
                "kw": [1.0] * 96,
                "temp": [25.0],
                "running": [True],
                "low": [20.0],
                "high": [22.0],
            }
        }
    )
    found = command_for(heat_pump, hot, None)
    assert found["value"] == 22.0 and problems(heat_pump, found, hot, rules, None) == []  # kept inside the band
    assert problems(heat_pump, {**found, "value": 25.0}, hot, rules, None)[0].startswith("temperature 25.0 °C outside")
    boiler = config.devices[0].model_copy(update={"id": "boiler", "kind": "water_heater", "control": "water_heater.b"})
    tank = {"kind": "tank", "kw": [0.8] * 96, "heat": [9.0] * 96}  # the command is clipped to the band: it passes
    found = command_for(boiler, plan_with({"boiler": tank}), {"params": {"heat_per_c_kwh": 0.174, "setpoint_c": 55}})
    assert (
        found["data"] == {"temperature": 65.0}
        and problems(boiler, found, None, rules, {"params": {"setpoint_c": 55}}) == []
    )
    assert problems(boiler, {**found, "value": 85.0}, None, rules, {"params": {"setpoint_c": 55}})


def test_a_refused_command_is_logged_and_not_sent(automatic, monkeypatch):  # noqa: F811
    planner, service = automatic
    monkeypatch.setattr("housemind.planner.job.problems", lambda *args: ["charge above the maximum"])
    assert plan_once(planner, service) == []
    row = service.db.execute("SELECT result, detail FROM commands").fetchone()
    assert (row["result"], row["detail"]) == ("refused", "charge above the maximum")


@pytest.mark.requirement("RNF-07")
def test_a_change_made_by_hand_wins_and_pauses_the_device(automatic, tmp_path):  # noqa: F811
    planner, service = automatic
    clock = [NOW]
    ha = HomeAssistant()
    commander, connector_service = connector(tmp_path, ha, lambda: clock[0])
    commander.on_command(connector_service, command())
    clock[0] = NOW + timedelta(minutes=2)
    commander.check(connector_service, clock[0])
    ha.states["number.battery_power"] = {"state": "0.0", "attributes": {}}  # someone sets it by hand
    commander.check(connector_service, clock[0] + timedelta(minutes=5))
    results = [e.result for _, e, _ in connector_service.bus.sent]
    assert results == ["sent", "confirmed", "overridden"]
    service.settings = SimpleNamespace(override_pause_h=6.0)
    with service.db:
        service.db.execute(
            "INSERT INTO commands (id, sent_at, device, reason, origin) VALUES (1, ?, 'battery', 'x', 'plan')",
            (NOW.isoformat(),),
        )
    planner.on_result(service, CommandResult(source="connector", command_id=1, device="battery", result="overridden"))
    row = modes(service.db, service.config, NOW)["battery"]
    assert row["mode"] == "paused" and row["paused_until"] == (NOW + timedelta(hours=6)).isoformat()
    assert plan_once(planner, service) == []  # paused: nothing is sent
    assert modes(service.db, service.config, NOW + timedelta(hours=6, minutes=1))["battery"]["mode"] == "automatic"
    assert service.db.execute("SELECT result FROM commands WHERE id = 1").fetchone()[0] == "overridden"


@pytest.mark.requirement("RNF-07")
def test_the_breaker_brings_a_device_that_does_not_follow_back_to_advice(automatic):  # noqa: F811
    planner, service = automatic
    for k in range(1, 4):
        with service.db:
            service.db.execute(
                "INSERT INTO commands (id, sent_at, device, reason, origin, result) VALUES (?, ?, 'battery', 'x', 'plan', 'sent')",
                (k, NOW.isoformat()),
            )
        planner.on_result(
            service, CommandResult(source="connector", command_id=k, device="battery", result="not_followed")
        )
        mode = modes(service.db, service.config, NOW)["battery"]["mode"]
        assert mode == ("advice" if k == 3 else "automatic")
    (note,) = [e for topic, e, _ in service.bus.sent if topic == "housemind/notifications/send"]
    assert note.title == "HouseMind: automatico sospeso" and "battery" in note.message
