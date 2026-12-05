"""Rules added by the user to a device (HOUSE-139, D-80): the same checks as the base rules, kept by the planner and
applied to the plan: more quiet hours, a time to finish by, a comfort band and a battery reserve for some hours."""

import numpy as np
import pytest
from test_heat_pump_mode import home_with, thermal  # noqa: F401 - the fixture of the thermal model
from test_optimizer import START, house, known  # noqa: F401 - the fixture of the synthetic home
from test_rules import by_id, config, planning  # noqa: F401 - the fixtures of the example home

from housemind.common.config import load_config
from housemind.common.events import RulesChanged
from housemind.common.rules import MAX_ADDED, check_rules, complete, default_rules
from housemind.planner.home import STEP, build, plan_home
from housemind.planner.job import stored_rules
from housemind.planner.rule_savings import relaxed
from conftest import EXAMPLE


def added(device, kind, n=1, **params):
    return {"id": f"{device}:{kind}:{n}", "type": kind, "device": device, "added": True, "params": params}


def window_rule(**params):
    return added("heat_pump", "temperature_window", **{"from": "02:00", "to": "04:00", **params})


@pytest.mark.requirement("RNF-07")
def test_an_added_rule_passes_the_same_checks(config):  # noqa: F811
    base = default_rules(config.devices)
    good = [
        added("dishwasher", "quiet_hours", **{"from": "12:00", "to": "14:00"}),
        added("washing_machine", "finish_by", at="18:00"),
        window_rule(min_c=21.0, max_c=23.0),
        added("battery", "battery_window", **{"from": "17:00", "to": "21:00", "percent": 50.0}),
    ]
    check_rules(base + good, config.devices)
    for rules, message in (
        ([added("battery", "finish_by", at="18:00")], "device"),  # not a rule of a battery
        ([added("car", "battery_window", **{"from": "17:00", "to": "21:00", "percent": 50.0})], "device"),
        ([{**good[1], "id": "dishwasher:finish_by:1"}], "device"),  # the id must name its device
        ([window_rule(min_c=22.5, max_c=23.0)], "at least 1 °C"),
        ([added("battery", "battery_window", **{"from": "17:00", "to": "21:00", "percent": 120.0})], "between"),
        ([added("washing_machine", "finish_by", at="6 pm")], "a time like"),
        ([added("washing_machine", "finish_by", at="18:00", hours=2)], "expected"),
        ([good[1], good[1]], "twice"),
        ([added("washing_machine", "finish_by", n, at="18:00") for n in range(MAX_ADDED + 1)], "at most"),
    ):
        with pytest.raises(ValueError, match=message):
            check_rules(base + rules, config.devices)


def test_added_rules_follow_their_device_and_not_the_profile(config):  # noqa: F811
    rules = default_rules(config.devices) + [
        window_rule(min_c=21.0, max_c=23.0),
        added("dishwasher", "quiet_hours", **{"from": "12:00", "to": "14:00"}),
    ]
    saving = complete(rules, config.devices, "saving")
    assert by_id(saving)["heat_pump:temperature_window:1"] == {
        "from": "02:00",
        "to": "04:00",
        "min_c": 21.0,
        "max_c": 23.0,
    }
    without = complete(rules, [d for d in config.devices if d.id != "dishwasher"])
    assert "dishwasher:quiet_hours:1" not in by_id(without) and "heat_pump:temperature_window:1" in by_id(without)
    # what each rule costs: an added rule is left out altogether
    assert "heat_pump:temperature_window:1" not in by_id(relaxed(rules, "heat_pump:temperature_window:1"))


def test_the_planner_keeps_the_added_rules(planning, config):  # noqa: F811
    planner, service = planning
    rules = default_rules(config.devices) + [added("washing_machine", "finish_by", at="18:00")]
    planner.on_rules(service, RulesChanged(source="web", profile="balanced", rules=rules, changed_by="Gio"))
    _, stored, _ = stored_rules(service.db, config.devices)
    assert by_id(stored)["washing_machine:finish_by:1"] == {"at": "18:00"}


@pytest.mark.requirement("RF-11")
def test_the_plan_follows_the_added_rules(house, thermal):  # noqa: F811
    # START is midnight in Rome: a comfort band from 02:00 to 04:00 covers the third and fourth hour of the plan
    k = known(home_with("managed"), {"heat_pump": thermal}, house)
    k.series["indoor_temperature"] = {START - n * STEP: 23.0 for n in range(1, 8)}
    k.rules = k.rules + [window_rule(min_c=23.0, max_c=25.0)]
    low = np.array(plan_home(k).devices["heat_pump"]["low"])
    assert list(low[2:4]) == [23.0, 23.0] and low[0] == low[5] != 23.0

    models = {"washing_machine": {"kind": "cycle", "ready": True, "params": {"profile_kw": [0.5, 2.0, 0.3, 0.2]}}}
    request = {"id": 3, "device": "washing_machine", "finish_by": START + 48 * STEP}
    k = known(load_config(EXAMPLE), models, house, [request])
    k.rules = [r for r in k.rules if r["type"] != "quiet_hours"] + [
        added("washing_machine", "quiet_hours", **{"from": "00:00", "to": "02:00"}),
        added("washing_machine", "quiet_hours", 2, **{"from": "02:00", "to": "03:00"}),
        added("washing_machine", "finish_by", at="05:00"),
        added("battery", "battery_window", **{"from": "17:00", "to": "21:00", "percent": 50.0}),
    ]
    problem, _ = build(k)
    options = problem.cycles[0].options
    assert options.min() >= 12 and options.max() + 4 <= 20  # after both quiet spans, finished by 05:00
    floors = problem.battery.floors
    assert np.count_nonzero(floors) == 16 and floors.max() == pytest.approx(0.5 * problem.battery.soc_max)
