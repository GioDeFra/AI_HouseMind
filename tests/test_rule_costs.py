"""What each rule of the home costs (HOUSE-114, D-37): the plans of the last weeks made again without it."""

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import EXAMPLE
from test_device_models import FakeBus
from test_planner import day_profile, forecast_event

from housemind.common.config import load_config
from housemind.common.rules import default_rules
from housemind.common.store import open_store
from housemind.planner.api import PlannerApi
from housemind.planner.job import Planner
from housemind.planner.rule_savings import relaxed, rule_costs, sampled, stored_known
from housemind.planner.schema import MIGRATIONS

START = datetime(2026, 3, 1, 23, tzinfo=UTC)  # midnight in Rome


def test_each_rule_is_relaxed_its_own_way():
    config = load_config(EXAMPLE)
    rules = default_rules(config.devices)
    by_id = {r["id"]: r for r in rules}
    reserve = {r["id"]: r for r in relaxed(rules, "battery:battery_reserve")}
    assert reserve["battery:battery_reserve"]["params"]["percent"] == 0.0
    wider = {r["id"]: r for r in relaxed(rules, "heat_pump:comfort_heat")}["heat_pump:comfort_heat"]["params"]
    assert (wider["min_c"], wider["max_c"]) == (by_id["heat_pump:comfort_heat"]["params"]["min_c"] - 1, 23.0)
    quiet = relaxed(rules, "dishwasher:quiet_hours")
    assert "dishwasher:quiet_hours" not in {r["id"] for r in quiet} and len(quiet) == len(rules) - 1
    assert relaxed(rules, "dishwasher:max_delay") is None  # the requests carry their own end: nothing to relax
    assert by_id["battery:battery_reserve"]["params"]["percent"] == 10  # the rules themselves never change


@pytest.fixture
def planned(tmp_path):
    """A week of hourly plans, kept with their inputs."""
    config = load_config(EXAMPLE)
    db = open_store(tmp_path / "planner.sqlite", MIGRATIONS)
    clock = [START]
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    planner = Planner(clock=lambda: clock[0])
    planner.load_rules(service)
    load, pv = day_profile()
    for day in range(7):
        for hour in (0, 12):
            clock[0] = START + timedelta(days=day, hours=hour)
            shift = hour
            planner.on_forecast(service, forecast_event("consumption", clock[0], load[shift:] + load[:shift]))
            planner.on_forecast(service, forecast_event("pv", clock[0], pv[shift:] + pv[:shift]))
    return planner, service, clock[0], tmp_path


def test_the_plans_keep_their_inputs_and_come_back_the_same(planned):
    planner, service, now, _ = planned
    rows = sampled(service.db, now)
    assert len(rows) == 7  # one a day
    known = stored_known(rows[0], service.config, {}, planner.rules, {})
    assert known.start == START and ("consumption", "24h") in known.forecasts
    assert known.forecasts[("pv", "24h")].steps[12].p50 == day_profile()[1][12]


@pytest.mark.requirement("RNF-14")
def test_what_each_rule_costs_over_a_month(planned):
    planner, service, now, _ = planned
    result = rule_costs(service.db, service.config, {}, planner.rules, {}, now)
    assert result["plans"] == 7 and result["days"] == 7
    costs = {r["id"]: r for r in result["rules"]}
    reserve = costs["battery:battery_reserve"]
    assert reserve["cost_eur_month"] >= -1e-6 and reserve["relaxed"] == "riserva della batteria a zero"
    assert costs["washing_machine:quiet_hours"]["cost_eur_month"] == pytest.approx(0.0, abs=1e-6)  # nothing to start


def test_the_rules_page_asks_and_reads_the_estimate(planned):
    planner, service, now, tmp_path = planned
    settings = SimpleNamespace(database=lambda name: tmp_path / "planner.sqlite")
    api = PlannerApi(settings, service.config, planner, clock=lambda: now)
    assert api.rule_costs(None) == {"result": None, "running": False}
    assert api.compute_rule_costs(None)["started"]
    for _ in range(600):
        if not api.computing.is_set():
            break
        time.sleep(0.1)
    found = api.rule_costs(None)
    assert not found["running"] and found["result"]["plans"] == 7
