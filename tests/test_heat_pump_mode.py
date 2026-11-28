"""The heat pump forecast or managed (HOUSE-103, D-67).

Forecast, the default: its own forecast is part of what the plan cannot move. Managed: the plan commands it with
the thermal model of the house, inside the comfort band. A switch is a change in the home for the heat pump only,
and its reference model learns only from the periods it was not managed.
"""

from datetime import timedelta
from types import SimpleNamespace

import numpy as np
import pytest
import synthetic
import yaml
from conftest import EXAMPLE
from test_changes import periods_event
from test_control import Services
from test_optimizer import START, forecast, known
from test_rules import RetainBus
from test_setup import web_settings

from housemind.common.config import ConfigError, load_config
from housemind.common.store import open_store
from housemind.connector.annotations import OPEN_END, add_annotation, managed_periods
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.forecaster.data import exceptional, since_change
from housemind.forecaster.job import on_periods
from housemind.forecaster.schema import MIGRATIONS as FORECASTER
from housemind.planner.device_models import fit_thermal
from housemind.planner.home import STEP, build, plan_home
from housemind.web.server import Web
from housemind.web.setup import touched

HOUR = timedelta(hours=1)


@pytest.fixture(scope="module")
def house():
    return synthetic.device_home(60, seed=5)


@pytest.fixture(scope="module")
def thermal(house):
    found = fit_thermal(
        house["temp"],
        house["t_out"],
        house["sun"],
        house["heat_pump"],
        house["dehumidifier"],
        house["occupied"],
        house["local_hour"],
        max_kw=2.5,
    )
    assert found.ready
    return found.to_dict()


def home_with(mode):
    config = load_config(EXAMPLE)
    devices = [d.model_copy(update={"mode": mode}) if d.kind == "heat_pump" else d for d in config.devices]
    return config.model_copy(update={"devices": devices})


@pytest.mark.requirement("RF-11")
def test_a_managed_heat_pump_keeps_the_house_in_its_comfort_band(house, thermal):
    k = known(home_with("managed"), {"heat_pump": thermal}, house)
    k.series["indoor_temperature"] = {START - n * STEP: 23.0 for n in range(1, 8)}
    plan = plan_home(k)
    assert not plan.fallback, plan.reason
    planned = plan.devices["heat_pump"]
    temp, low, high = (np.array(planned[key]) for key in ("temp", "low", "high"))
    assert (low[0], high[0]) == (22.0, 24.0)  # cooling in summer: the comfort band of the rules
    assert np.mean((temp >= low - 0.25) & (temp <= high + 0.25)) > 0.9
    assert max(planned["hourly_kw"]) <= thermal["params"]["max_kw"] + 1e-6
    running = np.array(planned["running"], dtype=int)
    starts = np.flatnonzero(np.diff(np.r_[0, running]) == 1)
    assert all(running[s : s + 2].sum() == min(2, len(running) - s) for s in starts)  # on at least 2 hours once started


@pytest.mark.requirement("RF-11")
def test_a_forecast_heat_pump_is_part_of_the_load_the_plan_cannot_move(house, thermal):
    k = known(home_with(None), {"heat_pump": thermal}, house)
    plan = plan_home(k)
    assert "heat_pump" not in plan.devices and plan.left_alone["heat_pump"].startswith("prevista")
    without, _ = build(k)
    k.forecasts[("heat_pump", "24h")] = forecast("heat_pump", [1.0] * 24)
    k.series["device:heat_pump"] = {
        START - d * timedelta(days=1) + n * STEP: 0.4 for d in range(1, 8) for n in range(96)
    }
    with_forecast, _ = build(k)
    # its usual share of the consumption (0.4 kW) is replaced by its own forecast (1 kW)
    assert with_forecast.known_load == pytest.approx(without.known_load + 0.6)


def test_only_a_heat_pump_is_forecast_or_managed(tmp_path):
    raw = load_config(EXAMPLE).model_dump(mode="json", by_alias=True, exclude_none=True)
    raw["devices"][1]["mode"] = "managed"  # the washing machine
    path = tmp_path / "home.yaml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ConfigError, match="only a heat pump"):
        load_config(path)
    assert home_with(None).device("heat_pump").managed is False and home_with("managed").device("heat_pump").managed


@pytest.mark.requirement("RF-04")
def test_a_switch_of_mode_is_a_change_of_the_heat_pump_only(tmp_path):
    old = {"devices": [{"id": "hp", "kind": "heat_pump", "power": "sensor.hp"}], "sensors": {}}
    new = {"devices": [{"id": "hp", "kind": "heat_pump", "power": "sensor.hp", "mode": "managed"}], "sensors": {}}
    changes = touched(old, new)
    assert [(c["quantity"], c["mode"]) for c in changes] == [("heat_pump", "managed")]
    assert touched(old, old) == [] and touched(new, old)[0]["mode"] == "forecast"
    services = Services()
    web = Web(web_settings(tmp_path), clients={"connector": services}, bus=RetainBus())
    when = "2026-04-01T00:00:00+02:00"
    assert web.note_changes(changes, {"date": when}) == ["heat_pump"]
    sent = [(body["kind"], body["quantity"], body.get("note")) for _, _, body in services.sent[-2:]]
    assert sent[0][:2] == ("change", "heat_pump") and sent[1] == ("mode", "heat_pump", "managed")


def test_the_connector_turns_the_switches_into_managed_periods(tmp_path):
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    config = load_config(EXAMPLE)
    on, off, again = START, START + timedelta(days=10), START + timedelta(days=20)
    for when, mode in ((on, "managed"), (off, "forecast"), (again, "managed")):
        add_annotation(db, config, "mode", when, when + HOUR, note=mode, quantity="heat_pump")
    with pytest.raises(ValueError, match="heat pump"):
        add_annotation(db, config, "mode", on, on + HOUR, note="sometimes", quantity="heat_pump")
    found = [(p["start"], p["end"]) for p in managed_periods(db)]
    text = [t.isoformat(timespec="seconds") for t in (on, off, again, OPEN_END)]
    assert found == [(text[0], text[1]), (text[2], text[3])]


@pytest.mark.requirement("RF-09")
def test_the_reference_model_learns_only_unmanaged_periods(tmp_path):
    db = open_store(tmp_path / "forecaster.sqlite", FORECASTER)
    service = SimpleNamespace(name="forecaster", db=db, config=load_config(EXAMPLE))
    switch = START + timedelta(days=30)
    change = {"kind": "change", "quantity": "heat_pump", "start": switch, "end": switch + HOUR}
    managed = {"kind": "managed", "quantity": "heat_pump", "start": switch, "end": OPEN_END}
    on_periods(service, periods_event(change, managed))
    assert db.execute("SELECT quantity FROM changes").fetchall()[0][0] == "heat_pump"  # back on the baseline rule
    assert since_change(db, "heat_pump") is None  # the unmanaged days before the switch still train it
    assert exceptional(db, "heat_pump") == [(switch, OPEN_END)] and exceptional(db, "consumption") == []


def test_a_season_the_thermal_model_has_not_seen_leaves_the_heat_pump_on_its_thermostat(house, thermal):
    winter_only = {**thermal, "params": {**thermal["params"], "seasons": ["heat"]}}
    k = known(home_with("managed"), {"heat_pump": winter_only}, house)  # a summer day
    k.series["indoor_temperature"] = {START - n * STEP: 23.0 for n in range(1, 8)}
    k.forecasts[("heat_pump", "24h")] = forecast("heat_pump", [1.0] * 24)
    problem, details = build(k)
    assert problem.heat_pump is None and "stagione" in details["left_alone"]["heat_pump"]
    assert problem.known_load == pytest.approx(build(known(home_with(None), {}, house))[0].known_load + 1.0)
