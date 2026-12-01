"""One optimizer for the study and the planner (HOUSE-102, D-68, D-69, D-70).

A synthetic home with every device in CI; on this machine, the NIST replay of the study notebook, which now
imports the same program, against the replay the notebook saved before (licensed data, never in CI).
"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import synthetic
from conftest import EXAMPLE

from housemind.common.config import load_config
from housemind.common.events import ForecastStep, ForecastsUpdated
from housemind.common.rules import default_rules
from housemind.planner import home as home_plan
from housemind.planner import optimizer as opt
from housemind.planner.device_models import fit_cycle, fit_humidity, fit_water_heater, w_from, warm
from housemind.planner.home import STEP, Known, build, plan_home

ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = Path(os.environ.get("DATA_DIR", ROOT / "data"))
RUNS = sorted((DATA_ROOT / "NIST" / "runs").glob("optimizer-[0-9a-f]*"))
START = datetime(2026, 6, 15, 22, tzinfo=UTC)  # midnight in Rome, a Monday in summer


@pytest.fixture(scope="module")
def house():
    return synthetic.device_home(60, seed=5)


@pytest.fixture(scope="module")
def models(house):
    """The models the forecaster would send for this home (HOUSE-101)."""
    humidity = fit_humidity(
        house["temp"],
        house["rh"],
        w_from(house["rh_out"], house["t_out"]),
        warm(house["t_out"], min_periods=12),
        house["dehumidifier"],
        house["heat_pump"],
        house["occupied"],
        house["local_hour"],
    )
    tank = fit_water_heater(house["water_heater"], house["quarter_hour"], synthetic.TANK_LITRES, cop=2.5)
    washer = fit_cycle(house["washer"])
    assert humidity.ready and tank.ready and washer.ready
    return {"boiler": tank.to_dict(), "washing_machine": washer.to_dict(), "dehumidifier": humidity.to_dict()}


@pytest.fixture(scope="module")
def config():
    config = load_config(EXAMPLE)
    devices = [
        *config.devices,
        config.devices[0].model_copy(update={"id": "boiler", "kind": "water_heater", "tank_litres": 150}),
        config.devices[0].model_copy(update={"id": "dehumidifier", "kind": "dehumidifier"}),
    ]
    sensors = config.sensors.model_copy(update={"indoor_humidity": config.sensors.indoor_temperature})
    return config.model_copy(update={"devices": devices, "sensors": sensors})


def forecast(quantity, values, issued=START, horizon="24h"):
    step = timedelta(hours=1) if horizon == "24h" else STEP
    steps = [ForecastStep(valid_at=issued + k * step, p10=v, p50=v, p90=v) for k, v in enumerate(values)]
    return ForecastsUpdated(
        source="forecaster", issued_at=issued, quantity=quantity, horizon=horizon, method="model-v1", steps=steps
    )


def day():
    """Consumption and production of a sunny day, kW per hour from midnight in Rome."""
    load = [0.4] * 7 + [1.2, 1.0] + [0.5] * 9 + [1.8] * 4 + [0.6] * 2
    pv = [0.0] * 7 + [0.5, 1.5, 2.5, 3.2, 3.5, 3.5, 3.2, 2.5, 1.5, 0.5] + [0.0] * 7
    return load, pv


def known(config, models, house, requests=(), level="balanced", start=START, humidity=50.0):
    load, pv = day()
    weather = {
        start + timedelta(hours=h): (26.0 + 4 * np.sin(h / 4), 600.0 * (7 <= h <= 17), 65.0) for h in range(-24, 26)
    }
    series = {
        "indoor_temperature": {start - k * STEP: 25.0 for k in range(1, 4 * 26)},
        "indoor_humidity": {start - k * STEP: humidity for k in range(1, 4 * 26)},
        "device:boiler": {start - k * STEP: float(house["water_heater"][-k]) for k in range(1, 4 * 24 * 8)},
        "device:dehumidifier": {
            start - k * STEP: float(house["dehumidifier"][-1 - k // 4]) for k in range(1, 4 * 24 * 8)
        },
    }
    return Known(
        config,
        start,
        {("consumption", "24h"): forecast("consumption", load), ("pv", "24h"): forecast("pv", pv)},
        models=dict(models),
        rules=default_rules(config.devices),
        comfort_level=level,
        series=series,
        weather=weather,
        requests=list(requests),
        state={"soc_kwh": 2.5},
    )


@pytest.mark.requirement("RF-11")
def test_every_device_with_a_ready_model_is_planned_together(config, models, house):
    request = {"id": 7, "device": "washing_machine", "finish_by": START + timedelta(hours=20)}
    plan = plan_home(known(config, models, house, [request]))
    assert not plan.fallback, plan.reason
    assert set(plan.devices) == {"boiler", "washing_machine", "dehumidifier"}
    assert plan.left_alone["heat_pump"] == "no model yet"
    assert plan.left_alone["dishwasher"] == "no model yet"
    start = plan.devices["washing_machine"]["starts"][7]
    assert start + plan.devices["washing_machine"]["length"] <= 20 * 4  # and ends by the time asked
    # without a battery to store the sun, the washer waits for it
    alone = config.model_copy(update={"devices": [d for d in config.devices if d.kind != "battery"]})
    start = plan_home(known(alone, models, house, [request])).devices["washing_machine"]["starts"][7]
    local_hour = (START + start * STEP).astimezone(home_plan.ZoneInfo("Europe/Rome")).hour
    assert 8 <= local_hour <= 16
    assert plan.cost_eur < plan.cost_without_eur


@pytest.mark.requirement("RNF-07")
def test_limits_and_rules_are_constraints(config, models, house):
    rng = np.random.default_rng(2)
    for _ in range(6):
        k = known(
            config, models, house, [{"id": 1, "device": "washing_machine", "finish_by": START + timedelta(hours=8)}]
        )
        scale = rng.uniform(0.2, 4.0)
        for key in [("consumption", "24h"), ("pv", "24h")]:
            values = [s.p50 * scale * rng.uniform(0.5, 1.5) for s in k.forecasts[key].steps]
            k.forecasts[key] = forecast(key[0], values)
        k.state = {"soc_kwh": rng.uniform(-5, 20), "heat:boiler": rng.uniform(-1, 9)}
        quiet = {
            "id": "washing_machine:quiet_hours:1",
            "type": "quiet_hours",
            "device": "washing_machine",
            "added": True,
        }
        k.rules = [*k.rules, {**quiet, "params": {"from": "23:00", "to": "07:00"}}]  # added by the user (D-80)
        problem, _ = build(k)
        plan = plan_home(k)
        assert not plan.fallback and not home_plan.check(opt.solve(problem), problem)
        battery = config.device("battery")
        assert min(plan.soc) >= 0.1 * battery.capacity_kwh - 1e-6 and max(plan.soc) <= battery.capacity_kwh + 1e-6
        assert max(plan.charge) <= battery.max_charge_kw + 1e-6
        heat = plan.devices["boiler"]["heat"]
        assert min(heat) >= -1e-6 and max(heat) <= models["boiler"]["params"]["e_max_kwh"] + 1e-6
        start = plan.devices["washing_machine"]["starts"][1]
        quiet = [(START + (start + b) * STEP).astimezone(home_plan.ZoneInfo("Europe/Rome")).hour for b in range(4)]
        assert not any(h >= 23 or h < 7 for h in quiet)  # never in its quiet hours


@pytest.mark.requirement("RNF-07")
def test_the_plan_stays_under_the_contracted_power(config, models, house):
    k = known(config, models, house)
    k.forecasts[("consumption", "24h")] = forecast("consumption", [3.0] * 24)
    k.forecasts[("pv", "24h")] = forecast("pv", [0.0] * 24)  # a winter day: the battery would gladly charge at night
    plan = plan_home(k)
    assert not plan.fallback and max(plan.grid) <= config.tariff.contracted_kw + 1e-6


@pytest.mark.requirement("RNF-14")
def test_three_comfort_levels(config, models, house):
    """A higher level weighs comfort more: the dehumidifier runs at least as much and the bill is not lower."""
    plans = {
        level: plan_home(known(config, models, house, level=level, humidity=58.0))
        for level in ("saving", "balanced", "comfort")
    }
    runs = {level: sum(p.devices["dehumidifier"]["on"]) for level, p in plans.items()}
    assert runs["saving"] <= runs["balanced"] <= runs["comfort"]
    assert plans["saving"].cost_eur <= plans["comfort"].cost_eur + 1e-6
    assert opt.Weights().at_level("balanced") == opt.Weights()  # balanced is the study's value


def test_a_device_whose_model_is_not_ready_keeps_its_controller(config, models, house):
    waiting = dict(models, boiler={"kind": "tank", "ready": False, "reason": "fewer than 14 days", "params": {}})
    k = known(config, waiting, house)
    problem, details = build(k)
    assert problem.tank is None and "boiler" not in details["in_plan"]
    assert plan_home(k).left_alone["boiler"] == "fewer than 14 days"


@pytest.mark.requirement("RNF-07")
def test_without_a_plan_in_time_the_devices_keep_their_controllers(config, models, house, monkeypatch):
    k = known(config, models, house)
    monkeypatch.setattr(opt, "solve", lambda problem, attempts=None: opt.Plan(False, "Time limit reached"))
    plan = plan_home(k)
    assert plan.fallback and plan.reason.startswith("no plan within the time limit")
    assert plan.devices == {} and {"boiler", "dehumidifier"} <= set(plan.left_alone)
    battery = config.device("battery")
    assert min(plan.soc) >= 0.1 * battery.capacity_kwh - 1e-6  # the battery-only plan of D-50 still holds its limits


@pytest.mark.requirement("RNF-07")
def test_a_plan_that_breaks_a_limit_is_thrown_away(config, models, house, monkeypatch):
    monkeypatch.setattr(home_plan, "check", lambda plan, problem: ["tank heat"])
    plan = plan_home(known(config, models, house))
    assert plan.fallback and plan.violations == ["tank heat"] and plan.devices == {}


def test_missing_forecasts_give_no_plan(config, models, house):
    k = known(config, models, house)
    del k.forecasts[("pv", "24h")]
    plan = plan_home(k)
    assert plan.fallback and plan.reason == "forecasts missing" and not any(plan.charge)


def test_the_2_hour_forecast_covers_the_first_steps(config, models, house):
    k = known(config, models, house)
    k.forecasts[("consumption", "2h")] = forecast("consumption", [3.0] * 8, horizon="2h")
    values = home_plan.per_step(k, "consumption")
    assert values[:8] == [3.0] * 8 and values[8] == 0.4


def test_quiet_hours_and_deadlines_of_a_cycle():
    options = opt.cycle_options(0, 20, 4, quiet=lambda k: 2 <= k < 6, deadline=14)
    assert list(options) == [6, 7, 8, 9, 10]
    assert list(opt.cycle_options(0, 3, 4, quiet=lambda k: True)) == [0, 1, 2, 3]  # no start left: the rule gives way


@pytest.mark.requirement("RNF-03")
def test_a_whole_home_plan_takes_far_less_than_a_minute(config, models, house):
    plan = plan_home(
        known(config, models, house, [{"id": 1, "device": "washing_machine", "finish_by": START + timedelta(hours=20)}])
    )
    assert plan.solve_s < 10


# --- the NIST replay of the study notebook, when the data and its saved run are on this machine ----------------


@pytest.mark.skipif(not RUNS, reason="NIST data or the notebook's saved run not here")
@pytest.mark.requirement("RF-11")
def test_nist_replay_with_the_shared_optimizer_gives_the_notebooks_bill(monkeypatch):
    """The notebook, now importing the optimizer, replays the first days of its saved year exactly."""
    import pandas as pd

    run = next(r for r in RUNS if json.loads((r / "settings.json").read_text())["rules_source"].startswith("defaults"))
    settings = json.loads((run / "settings.json").read_text())
    for name in ("HOUSE_RULES_FILE", "OPTIMIZER_PERIOD", "OPTIMIZER_SCENARIOS", "OPTIMIZER_RUN_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(DATA_ROOT))
    monkeypatch.chdir(ROOT / "notebooks" / "optimizer")
    cells = json.loads((ROOT / "notebooks/optimizer/01_optimizer.ipynb").read_text())["cells"]
    space = {"__name__": "replay"}
    for cell in cells[:20]:
        if cell["cell_type"] == "code":
            exec("".join(cell["source"]), space)  # noqa: S102 - the study notebook, run as it is
    exec("".join(cells[21]["source"]).split("\n\ndef run_scenario")[0], space)  # noqa: S102 - its scenarios
    start, end = settings["period"][0], "2015-03-08"  # the first week of the saved year
    for scenario, file in (
        ("Optimizer v3", "steps_optimizer_v3.parquet"),
        ("Rules + battery", "steps_rules_+_battery.parquet"),
    ):
        frame = space["replay"](scenario, start, end)
        saved = pd.read_parquet(run / file).loc[frame.index]
        pd.testing.assert_frame_equal(frame, saved, check_freq=False, rtol=1e-6, atol=1e-6)
        steps = space["grid"].get_indexer(frame.index)
        bill = ((frame["import"] * space["PRICE_BUY"][steps] - frame["export"] * space["PRICE_SELL"][steps]).sum()) / 4
        saved_bill = (
            (saved["import"] * space["PRICE_BUY"][steps] - saved["export"] * space["PRICE_SELL"][steps]).sum()
        ) / 4
        assert bill == pytest.approx(saved_bill, abs=0.01)
