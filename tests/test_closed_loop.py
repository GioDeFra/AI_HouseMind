"""Closed-loop check and safety for every device (HOUSE-106, RNF-07, RNF-03, D-70).

A synthetic home with every device in CI: the planner of the service plans each hour, the first hour is carried
out on a house whose physics is known, and the next plan starts from what really happened. On this machine, the
NIST replay of the study notebook, which plans with the same optimizer (licensed data, never in CI).
"""

import json
from dataclasses import replace
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import synthetic
from conftest import EXAMPLE
from test_device_models import FakeBus
from test_planner import day_profile, forecast_event

from housemind.common import metrics
from housemind.common.config import load_config
from housemind.common.store import open_store
from housemind.planner.api import PlannerApi
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS
from housemind.planner import optimizer as opt
from housemind.planner.device_models import fit_cycle, fit_humidity, fit_thermal, fit_water_heater, w_from, warm
from housemind.simulation import World, simulate_home

ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = Path(os.environ.get("DATA_DIR", ROOT / "data"))
RUNS = sorted((DATA_ROOT / "NIST" / "runs").glob("optimizer-[0-9a-f]*"))
DAYS, HOURS = 60, 48


@pytest.fixture(scope="module")
def history():
    return synthetic.device_home(DAYS + 4, seed=11, humid=55.0)


@pytest.fixture(scope="module")
def models(history):
    """What the forecaster fits on the first 60 days (HOUSE-101)."""
    n, q = 24 * DAYS, 96 * DAYS
    h = {k: v[:n] if len(v) == 24 * (DAYS + 4) else v for k, v in history.items() if isinstance(v, np.ndarray)}
    thermal = fit_thermal(h["temp"], h["t_out"], h["sun"], h["heat_pump"], h["dehumidifier"], h["occupied"],
                          h["local_hour"], max_kw=2.0)  # fmt: skip
    humidity = fit_humidity(h["temp"], h["rh"], w_from(h["rh_out"], h["t_out"]), warm(h["t_out"], 12),
                            h["dehumidifier"], h["heat_pump"], h["occupied"], h["local_hour"])  # fmt: skip
    tank = fit_water_heater(history["water_heater"][:q], history["quarter_hour"][:q], synthetic.TANK_LITRES, cop=2.5)
    washer = fit_cycle(history["washer"][:q])
    found = {"heat_pump": thermal, "dehumidifier": humidity, "boiler": tank, "washing_machine": washer}
    assert all(m.ready for m in found.values()), {d: m.reason for d, m in found.items()}
    return {device: m.to_dict() for device, m in found.items()}


@pytest.fixture(scope="module")
def config():
    config = load_config(EXAMPLE)
    devices = [d.model_copy(update={"mode": "managed"}) if d.kind == "heat_pump" else d for d in config.devices]
    devices += [
        config.devices[0].model_copy(update={"id": "boiler", "kind": "water_heater", "tank_litres": 150, "mode": None}),
        config.devices[0].model_copy(update={"id": "dehumidifier", "kind": "dehumidifier", "mode": None}),
    ]
    sensors = config.sensors.model_copy(update={"indoor_humidity": config.sensors.indoor_temperature})
    return config.model_copy(update={"devices": devices, "sensors": sensors})


@pytest.fixture(scope="module")
def world(history, models):
    """The last days of the same house, which the models have not seen."""
    n, q = 24 * DAYS, 96 * DAYS
    load, pv, _ = synthetic.home(4, seed=11, start=history["times"][n])
    hours = sorted(load)
    return World(
        start=history["times"][n],
        load_kw=np.repeat([load[t] for t in hours], 4) * 0.6,
        pv_kw=np.repeat([pv[t] for t in hours], 4),
        t_out=history["t_out"][n:],
        sun=history["sun"][n:],
        rh_out=history["rh_out"][n:],
        occupied=history["occupied"][n:],
        draw_kwh=history["hot_water_heat"][q:],
        tank=models["boiler"]["params"],
        thermal=synthetic.THERMAL,
        humidity=synthetic.HUMIDITY,
        profiles={"washing_machine": np.array(synthetic.WASHER)},
        cycles=[(7, "washing_machine", 12), (31, "washing_machine", 12)],
        temp0=float(history["temp"][n]),
        rh0=float(history["rh"][n]),
    )


@pytest.fixture(scope="module")
def runs(config, world, models):
    return simulate_home(config, world, models, HOURS), simulate_home(config, world, models, HOURS, planned=False)


@pytest.mark.requirement("RNF-07")
def test_no_device_goes_beyond_its_limits_in_closed_loop(runs):
    plan, rules = runs
    assert plan.breaks == [] and rules.breaks == []
    assert plan.fallbacks == 0 and len(plan.solve_s) == HOURS


@pytest.mark.requirement("RNF-14")
def test_comfort_stays_within_its_threshold(runs):
    plan, rules = runs
    days = HOURS / 24
    assert plan.comfort_ch / days <= max(2.0, rules.comfort_ch / days + 1.0)  # °C·h a day outside the band, at home
    assert plan.humid_h <= rules.humid_h + 2
    assert plan.cold_kwh <= rules.cold_kwh + 0.5  # no less hot water than the water heater's own thermostat


@pytest.mark.requirement("RF-11")
def test_the_plan_saves_against_every_device_on_its_own_controller(runs):
    plan, rules = runs
    assert plan.cost_eur < rules.cost_eur
    assert len(plan.starts) == len(rules.starts) == 2  # every cycle asked was run


@pytest.mark.requirement("RNF-03")
def test_plans_take_far_less_than_the_time_limit(runs):
    plan, _ = runs
    assert max(plan.solve_s) < 10.0  # D-70: above 10 s on the home server, coarser steps after 6 hours


@pytest.mark.requirement("RNF-07")
def test_when_the_solver_finds_nothing_every_device_keeps_its_controller(config, world, models, monkeypatch):
    calls = []
    real = opt.solve

    def every_other(problem, attempts=opt.ATTEMPTS):
        calls.append(1)
        return opt.Plan(False, "Time limit reached") if len(calls) % 2 else real(problem, attempts)

    monkeypatch.setattr(opt, "solve", every_other)
    found = simulate_home(config, world, models, 12)
    assert found.fallbacks >= 5 and found.breaks == []
    assert found.cold_kwh <= 0.5 and len(found.starts) == 1


# --- the NIST replay of the study notebook, when the data and its saved run are on this machine ----------------


@pytest.mark.skipif(not RUNS, reason="NIST data or the notebook's saved run not here")
@pytest.mark.requirement("RNF-07")
def test_nist_week_in_closed_loop_with_every_device(monkeypatch):
    """A week of summer on the NIST house, every device planned: limits, comfort and the saving against the rules
    with the same battery."""
    monkeypatch.setenv("DATA_DIR", str(DATA_ROOT))
    for name in ("HOUSE_RULES_FILE", "OPTIMIZER_PERIOD", "OPTIMIZER_SCENARIOS", "OPTIMIZER_RUN_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(ROOT / "notebooks" / "optimizer")
    cells = json.loads((ROOT / "notebooks/optimizer/01_optimizer.ipynb").read_text())["cells"]
    space = {"__name__": "replay"}
    for cell in cells[:20]:
        if cell["cell_type"] == "code":
            exec("".join(cell["source"]), space)  # noqa: S102 - the study notebook, run as it is
    exec("".join(cells[21]["source"]).split("\n\ndef run_scenario")[0], space)  # noqa: S102 - its scenarios
    exec("".join(cells[23]["source"]).split("\n\n\ndef measured_frame")[0], space)  # noqa: S102 - its scores
    start, end = space["QUICK_PERIOD"]
    plan = space["replay"]("Optimizer v3", start, end)
    rules = space["replay"]("Rules + battery", start, end)
    battery, tank = space["battery"], space
    assert plan["soc"].min() >= battery["soc_min"] * battery["capacity_kwh"] - 1e-6
    assert plan["soc"].max() <= battery["soc_max"] * battery["capacity_kwh"] + 1e-6
    assert plan["heat"].min() >= 0 and plan["heat"].max() <= tank["E_MAX"] + 1e-6
    assert plan["hp"].max() <= space["HP_MAX_KW"] + 1e-6
    scored, baseline = space["summary"](plan), space["summary"](rules)
    assert scored["cost €"] < baseline["cost €"]
    assert scored["°C·h outside comfort, occupied"] / 7 <= 3.0  # a few °C·h a day, as in the study's year
    assert scored["hot water heat missing kWh"] <= baseline["hot water heat missing kWh"] + 1.0
    solves = plan.attrs["solve_seconds"]
    print(f"NIST week: {len(solves)} plans, median {np.median(solves):.2f} s, worst {max(solves):.1f} s")
    assert max(solves) < opt.TIME_LIMIT_S


@pytest.mark.requirement("RF-14")
def test_the_solve_time_is_on_the_control_page_and_in_prometheus(tmp_path):
    cfg = load_config(EXAMPLE)
    db = open_store(tmp_path / "planner.sqlite", MIGRATIONS)
    issued = datetime(2026, 3, 4, 23, tzinfo=UTC)
    planner = Planner(clock=lambda: issued)
    service = SimpleNamespace(name="planner", db=db, config=cfg, bus=FakeBus())
    load, pv = day_profile()
    planner.on_forecast(service, forecast_event("consumption", issued, load))
    planner.on_forecast(service, forecast_event("pv", issued, pv))
    shown = PlannerApi(SimpleNamespace(), cfg, planner, clock=lambda: issued).plans(db, issued)
    assert shown["count"] == 1 and shown["worst_s"] == shown["last_s"] == planner.last_plan.solve_s
    assert shown["in_plan"] == [] and "heat_pump" in shown["left_alone"]  # only the battery, nothing learned yet
    assert metrics.PLAN_LAST_SECONDS._value.get() == planner.last_plan.solve_s


def test_a_hybrid_water_heater_warms_with_its_resistance_when_the_tank_runs_out(config, world, models):
    """The NIST heater's own backup (HOUSE-128): heat = electricity, only when the tank is nearly empty."""
    thirsty = replace(world, draw_kwh=world.draw_kwh * 4)
    hybrid = replace(thirsty, tank={**world.tank, "resistance_kw": 3.6})
    alone, backed = simulate_home(config, thirsty, models, 12), simulate_home(config, hybrid, models, 12)
    assert backed.cold_kwh < alone.cold_kwh and backed.cost_eur > alone.cost_eur
