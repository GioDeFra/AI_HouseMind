"""Home empty, night and hot water (HOUSE-104, D-41).

The sources the people chose reach the planner (a wider comfort band with the home empty, quiet at night) and the
forecaster (the alarm features of the notebooks) in real time; the hot water drawn is forecast for the tank.
"""

import copy
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest
import synthetic
from conftest import EXAMPLE
from test_heat_pump_mode import home_with, thermal  # noqa: F401 - the fixture of the thermal model
from test_optimizer import START, known
from test_rules import STATES
from test_device_models import FakeBus

from housemind.common.config import load_config
from housemind.common.events import PRESENCE_UPDATED, PresenceUpdated, Span
from housemind.common.presence import discover
from housemind.common.store import open_store
from housemind.connector.annotations import OPEN_END
from housemind.connector.presence import Presence, empty_periods, keep_choice
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.forecaster.data import Home, build_inputs, presence_declared, presence_periods, weather_from_dict
from housemind.forecaster.devices import occupied_hours
from housemind.forecaster.features import table
from housemind.forecaster.job import on_presence
from housemind.forecaster.model import spec_for
from housemind.forecaster.schema import MIGRATIONS as FORECASTER
from housemind.planner.home import STEP, build, hot_water, plan_home
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS as PLANNER

HOUR = timedelta(hours=1)


@pytest.fixture(scope="module")
def house():
    return synthetic.device_home(60, seed=5)


class StatesOnly:
    """Home Assistant that answers only with states, and remembers what it was asked."""

    def __init__(self, states):
        self.states, self.asked = states, []

    def call(self, kind, **payload):
        self.asked.append(kind)
        return copy.deepcopy(self.states)


def choice():
    found = discover(STATES)
    found["away"]["sources"] = [s for s in found["away"]["sources"] if s["kind"] == "alarm"]
    return found


def as_known(event):
    """The presence as the planner keeps it for a plan."""
    found = event.model_dump()
    found["empty"] = [(p["start"], p["end"]) for p in found["empty"]]
    return found


def presence_event(away=False, night=False, empty=(), declared=True, schedule=None):
    return PresenceUpdated(
        source="connector",
        at=START,
        declared=declared,
        away=away,
        night=night,
        empty=[Span(start=a, end=b) for a, b in empty],
        schedule=schedule,
    )


@pytest.mark.requirement("RNF-01")
def test_the_connector_reads_only_the_chosen_states_and_sends_them(tmp_path):
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    service = SimpleNamespace(name="connector", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    keep_choice(db, choice())
    presence = Presence()
    ha = StatesOnly(STATES)
    found = presence(service, START, ha)
    assert ha.asked == ["get_states"] and found["away"] is False
    topic, event = service.bus.sent[0][:2]
    assert topic == PRESENCE_UPDATED and event.declared and event.empty == []
    assert presence(service, START + timedelta(minutes=5), ha) and len(service.bus.sent) == 1  # nothing new: silent
    armed = [dict(s, state="armed_away") if s["entity_id"].startswith("alarm") else s for s in STATES]
    left = START + timedelta(minutes=10)
    presence(service, left, StatesOnly(armed))  # the family leaves: sent at once
    event = service.bus.sent[-1][1]
    assert event.away and event.away_by == "Allarme" and [(p.start, p.end) for p in event.empty] == [(left, OPEN_END)]
    back = left + timedelta(hours=5)
    presence(service, back, StatesOnly(STATES))
    assert empty_periods(db) == [(left, back)]


@pytest.mark.requirement("RF-07")
def test_the_alarm_features_reach_the_forecaster_in_real_time(tmp_path):
    db = open_store(tmp_path / "forecaster.sqlite", FORECASTER)
    away = (START + timedelta(days=2, hours=9), START + timedelta(days=2, hours=13))
    on_presence(SimpleNamespace(db=db), presence_event(empty=[away]))
    assert presence_declared(db) and presence_periods(db) == [away]
    home = Home.of(load_config(EXAMPLE), presence=presence_declared(db))
    assert "presence" in home.sources()
    spec = spec_for("consumption", "24h", home.sources())
    assert {"armed_now", "since_change"} <= set(spec.features)
    assert not {"armed_now"} & set(spec_for("consumption", "24h", Home.of(load_config(EXAMPLE)).sources()).features)
    load, _, weather = synthetic.home(5)
    inputs = build_inputs(
        home, {"target": load}, weather_from_dict(weather), START, START + 5 * 24 * HOUR, HOUR, 24, None, [away]
    )
    issues = np.array([inputs.position(away[0] + HOUR), inputs.position(away[1] + HOUR)])
    rows = table("consumption", "24h", inputs, issues, training=False)
    assert rows["armed_now"][0] == 1.0 and rows["armed_now"][-1] == 0.0  # armed while away, not after
    hours = [START + k * HOUR for k in range(5 * 24)]
    occupied = occupied_hours(db, hours)
    assert occupied.sum() == len(hours) - 4  # the device models read who is at home too


@pytest.mark.requirement("RF-11")
def test_the_home_empty_widens_the_comfort_band_and_the_night_is_quiet(house, thermal):  # noqa: F811
    k = known(home_with("managed"), {"heat_pump": thermal}, house)
    k.series["indoor_temperature"] = {START - n * STEP: 23.0 for n in range(1, 8)}
    at_home = plan_home(k).devices["heat_pump"]
    k.presence = as_known(presence_event(away=True))
    away = plan_home(k).devices["heat_pump"]
    assert away["low"][0] == at_home["low"][0] - 1.5 and away["high"][0] == at_home["high"][0] + 1.5
    assert away["low"][1] == at_home["low"][1]  # a week ago the home was not empty at this time
    # the night of the home keeps the cycles quiet
    models = {"washing_machine": {"kind": "cycle", "ready": True, "params": {"profile_kw": [0.5, 2.0, 0.3, 0.2]}}}
    k = known(
        load_config(EXAMPLE), models, house, [{"id": 3, "device": "washing_machine", "finish_by": START + 12 * HOUR}]
    )
    k.rules = [r for r in k.rules if r["type"] != "quiet_hours"]
    late = {"sleep": "22:00", "wake": "09:00"}
    k.presence = as_known(presence_event(night=True, schedule={"weekday": late, "weekend": late}))
    problem, _ = build(k)
    first = problem.cycles[0].options[0]
    assert (START + first * STEP).astimezone(ZoneInfo("Europe/Rome")).hour >= 9  # not before the family wakes up


def test_the_planner_keeps_the_presence_it_receives(tmp_path):
    db = open_store(tmp_path / "planner.sqlite", PLANNER)
    service = SimpleNamespace(name="planner", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    planner = Planner(clock=lambda: START)
    away = (START - timedelta(days=7), START - timedelta(days=7) + 3 * HOUR)
    planner.on_presence(service, presence_event(away=True, empty=[away]))
    k = planner.known(service, START)
    assert k.presence["away"] and k.presence["empty"] == [away]


def test_the_hot_water_forecast_follows_the_last_week(house):
    times = [START + k * STEP for k in range(96)]
    power = {START - k * STEP: float(house["water_heater"][-k]) for k in range(1, 96 * 8)}
    draw = hot_water(power, times, 2.5, 2.0 / 96, 5.0 / 96)
    assert draw.sum() == pytest.approx(house["hot_water_heat"][-96 * 7 :].sum() / 7, rel=0.25)
    morning = [k for k, t in enumerate(times) if 6 <= (t.hour + 2) % 24 <= 9]  # Rome in summer
    assert draw[morning].sum() > draw.sum() / 4  # the morning showers are there
    assert hot_water({}, times, 2.5, 0.02, 0.05) == pytest.approx(np.full(96, 0.05))  # without its power: flat


def test_the_study_on_the_pc_reads_the_same_presence():
    from housemind.trainer.study import data_hash, unpack

    hours = [START + k * HOUR for k in range(48)]
    payload = {
        "quantity": "consumption",
        "timezone": "Europe/Rome",
        "now": hours[-1].isoformat(),
        "observations": [[t.isoformat(), 0.5] for t in hours],
        "weather": [],
    }
    without = data_hash(payload)
    inputs, home, _, _ = unpack(payload)
    assert not home.presence and inputs.presence is None
    away = [[hours[3].isoformat(), hours[6].isoformat()]]
    inputs, home, _, _ = unpack({**payload, "presence": away})
    assert home.presence and inputs.presence.shape == (1, 2)
    assert data_hash({**payload, "presence": None}) == without != data_hash({**payload, "presence": away})


def test_the_night_button_comes_first_and_lasts_to_the_wake_up(tmp_path):
    # HOUSE-148: pressed on the dashboard, everyone is in bed until the next wake-up of the sleep schedule
    from housemind.common.presence import NIGHT_BUTTON_NAME, decide, next_wake
    from housemind.connector.presence import night_button, press_night

    rome = ZoneInfo("Europe/Rome")
    noon = START + timedelta(hours=12)  # noon in Rome, a Tuesday: no night by the schedule
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    service = SimpleNamespace(name="connector", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    keep_choice(db, choice())
    presence = Presence()
    assert presence(service, noon, StatesOnly(STATES))["night"] is False
    pressed = press_night(db, True, noon, rome, by="Gio")
    assert pressed["on"] and pressed["by"] == "Gio"
    assert datetime.fromisoformat(pressed["until"]).astimezone(rome).strftime("%a %H:%M") == "Wed 07:00"
    found = presence(service, noon + timedelta(minutes=5), StatesOnly(STATES))
    assert found["night"] is True and found["night_by"] == NIGHT_BUTTON_NAME  # before every other source
    assert not night_button(db, datetime.fromisoformat(pressed["until"]))["on"]  # off by itself at the wake-up
    assert press_night(db, False, noon, rome) == {"on": False, "until": None, "by": None}  # or pressed again
    assert presence(service, noon + timedelta(minutes=10), StatesOnly(STATES))["night"] is False
    # pressed just before the wake-up it lasts to the next one, not ten minutes
    early = datetime(2026, 6, 16, 6, 50, tzinfo=rome)
    assert next_wake(choice()["night"]["schedule"], early).strftime("%d %H:%M") == "17 07:00"
    assert decide(choice(), {}, noon.astimezone(rome))["night_by"] == "Sleep schedule"


def test_the_home_empty_switch_holds_until_the_alarm_changes_and_counts_as_a_source(tmp_path):
    # HOUSE-156: pressed by hand it wins over the alarm until the alarm changes; without any source it stays as set
    from housemind.common.presence import AWAY_SWITCH_NAME
    from housemind.connector.presence import away_view, press_away

    noon = START + timedelta(hours=12)
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    service = SimpleNamespace(name="connector", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    keep_choice(db, choice())
    presence = Presence()
    assert presence(service, noon, StatesOnly(STATES))["away"] is False  # the alarm is disarmed
    assert press_away(db, True, noon, by="Gio") == {"away": True, "by": "Gio", "manual": True, "has_source": True}
    found = presence(service, noon + timedelta(minutes=5), StatesOnly(STATES))
    assert found["away"] is True and found["away_by"] == AWAY_SWITCH_NAME
    assert presence(service, noon + timedelta(minutes=10), StatesOnly(STATES))["away"] is True  # it holds
    armed = [{**s, "state": "armed_away"} if s["entity_id"].startswith("alarm") else s for s in STATES]
    disarmed_again = presence(service, noon + timedelta(minutes=15), StatesOnly(armed))
    assert disarmed_again["away"] is True and disarmed_again["away_by"] != AWAY_SWITCH_NAME  # the alarm leads again
    assert not away_view(db)["manual"]

    # a home with no source at all: the switch alone, and the forecasts are told the home has one
    alone = open_store(tmp_path / "alone.sqlite", CONNECTOR)
    service = SimpleNamespace(name="connector", db=alone, config=load_config(EXAMPLE), bus=FakeBus())
    assert Presence()(service, noon, StatesOnly(STATES)) is None
    press_away(alone, True, noon)
    presence = Presence()
    assert presence(service, noon + timedelta(minutes=5), StatesOnly(STATES))["away"] is True
    assert presence(service, noon + timedelta(hours=9), StatesOnly(STATES))["away"] is True  # until pressed again
    sent = [event for topic, event, _ in service.bus.sent if topic == PRESENCE_UPDATED]
    assert sent[-1].declared and sent[-1].empty[-1].start == noon + timedelta(minutes=5)
    press_away(alone, False, noon + timedelta(hours=10))
    assert presence(service, noon + timedelta(hours=10, minutes=5), StatesOnly(STATES))["away"] is False


def test_any_switch_of_home_assistant_can_be_a_night_source():
    # HOUSE-148: not only the buttons found by their name; never something that is not on or off
    from housemind.common.presence import check_presence

    found = discover(STATES)
    assert {b["entity"] for b in found["buttons"]} == {
        "input_boolean.siamo_via",
        "input_boolean.buonanotte",
        "binary_sensor.pixel_focus",
    }
    chosen = copy.deepcopy(found)
    chosen["night"]["sources"].append(
        {"kind": "button", "entities": ["switch.bedroom"], "name": "Bedroom", "personal": False, "enabled": True}
    )
    check_presence(chosen)
    chosen["night"]["sources"][-1]["entities"] = ["light.kitchen"]
    with pytest.raises(ValueError, match="on or off"):
        check_presence(chosen)
