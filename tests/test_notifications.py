"""Proactive notifications decided by fixed rules (HOUSE-113, D-72, RF-16), tested without any LLM."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from conftest import EXAMPLE
from test_device_models import FakeBus
from test_monitoring import monitor
from test_optimizer import forecast

from housemind.common.api import ApiError
from housemind.common.config import load_config
from housemind.common.events import Notification
from housemind.common.store import open_store
from housemind.planner import notify
from housemind.planner.advice import Advice
from housemind.planner.home import STEP, HomePlan, Known
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS as PLANNER

ROME = ZoneInfo("Europe/Rome")
MORNING = datetime(2026, 6, 15, 8, tzinfo=UTC)  # 10:00 in Rome


def known_at(start, load, pv, short=None):
    forecasts = {("consumption", "24h"): forecast("consumption", load, start), ("pv", "24h"): forecast("pv", pv, start)}
    if short is not None:
        forecasts[("consumption", "2h")] = forecast("consumption", short, start, "2h")
    return Known(load_config(EXAMPLE), start, forecasts)


def plan_at(start, saving=0.5, devices=None, fallback=False):
    times = [start + k * STEP for k in range(96)]
    zero = [0.0] * 96
    return HomePlan(times, zero, zero, zero, zero, 1.0, 1.0 + saving, fallback, devices=devices or {})


def test_a_solar_surplus_coming_is_worth_a_message():
    k = known_at(MORNING, [0.5] * 24, [0.0, 2.5, 3.0, 3.0] + [0.0] * 20)
    (found,) = [t for t in notify.triggers(k, plan_at(MORNING, 0.0), [], ROME) if t.kind == "surplus"]
    assert found.template.startswith(
        "Between 11:00 and 14:00 the solar panels will make more than the home uses (up to 2.5 kW)"
    )
    flat = known_at(MORNING, [0.5] * 24, [0.8] * 24)
    assert [t for t in notify.triggers(flat, plan_at(MORNING, 0.0), [], ROME) if t.kind == "surplus"] == []


def test_an_action_only_when_the_saving_is_above_the_threshold():
    k = known_at(MORNING, [0.5] * 24, [0.0] * 24)
    advice = [Advice("washing_machine", "Start the washing machine between 10:00 and 10:30.", MORNING, now=True)]
    (found,) = notify.triggers(k, plan_at(MORNING, 0.25), advice, ROME)
    assert found.kind == "action" and found.template.endswith("Estimated saving €0.25.")
    assert notify.triggers(k, plan_at(MORNING, 0.15), advice, ROME) == []  # below 0.20 €: silence
    later = [Advice("washing_machine", "Start the washing machine at 18:00.", MORNING + timedelta(hours=8))]
    assert notify.triggers(k, plan_at(MORNING, 0.25), later, ROME) == []  # not something to do now
    assert notify.triggers(k, plan_at(MORNING, 0.25, fallback=True), advice, ROME) == []


def test_comfort_hot_water_and_a_far_off_forecast():
    k = known_at(MORNING, [0.5] * 24, [0.0] * 24, short=[2.0] * 8)
    devices = {
        "heat_pump": {"kind": "heat_pump", "temp": [24.9] * 25, "low": [22.0] * 25, "high": [24.0] * 25},
        "boiler": {"kind": "tank", "heat": [0.4] * 10 + [0.0] * 86},
    }
    kinds = {t.kind for t in notify.triggers(k, plan_at(MORNING, 0.0, devices), [], ROME)}
    assert kinds == {"comfort", "hot_water", "forecast"}


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "planner.sqlite", PLANNER)


def test_a_pause_and_quiet_hours_but_no_daily_limit(db):
    trigger = notify.Trigger("surplus:2026-06-15", "surplus", "The sun is coming.")
    assert notify.to_send(db, [trigger], MORNING, False) == [trigger]
    assert notify.to_send(db, [trigger], MORNING + timedelta(hours=1), False) == []  # the same one, too soon
    assert notify.to_send(db, [trigger], MORNING + timedelta(hours=5), False) == [trigger]  # after the pause
    assert notify.to_send(db, [notify.Trigger("x", "action", "y")], MORNING, True) == []  # quiet hours
    many = [notify.Trigger(f"k{i}", "action", "t") for i in range(5)]
    assert len(notify.to_send(db, many, MORNING + timedelta(hours=6), False)) == 5  # no cap on a busy day
    k = known_at(MORNING, [0.5] * 24, [0.0] * 24)
    assert notify.quiet(k, datetime(2026, 6, 15, 22, tzinfo=UTC), ROME)  # midnight in Rome
    assert not notify.quiet(k, MORNING, ROME)


@pytest.mark.requirement("RF-16")
def test_the_planner_notifies_after_a_plan_through_home_assistant(db):
    service = SimpleNamespace(name="planner", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    planner = Planner(clock=lambda: MORNING)
    planner.on_forecast(service, forecast("consumption", [0.4] * 24, MORNING))
    planner.on_forecast(service, forecast("pv", [0.0, 3.0, 3.5, 3.5, 3.0] + [0.0] * 19, MORNING))
    sent = [e for topic, e, _ in service.bus.sent if topic == "housemind/notifications/send"]
    assert [e.kind for e in sent if e.kind == "surplus"] == ["surplus"] and sent[0].facts
    planner.plan(service, MORNING, reason="rules")  # the same plan again: the same message waits for the pause
    assert len([e for topic, e, _ in service.bus.sent if topic == "housemind/notifications/send"]) == len(sent)


class Assistant:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    def post(self, path, body):
        self.calls.append((path, body))
        if self.fail:
            raise ApiError(503, "assistant down")
        return {"text": "The sun comes at 11: start the washing machine.", "source": "llm"}


def test_the_assistant_only_rewords_and_the_template_goes_out_without_it():
    m, ha = monitor()
    m.assistant = Assistant()
    event = Notification(
        source="planner", title="HouseMind", message="The sun is coming.", kind="surplus", facts={"kw": 2}
    )
    m.on_notification(None, event)
    assert ha.calls[-1][2]["message"] == "The sun comes at 11: start the washing machine."
    assert m.assistant.calls[0] == ("/write", {"template": "The sun is coming.", "facts": {"kw": 2}})
    m.assistant = Assistant(fail=True)
    m.on_notification(None, event)
    assert ha.calls[-1][2]["message"] == "The sun is coming."  # the rules' own text
    assert ha.calls[-1][0].endswith("/services/notify/notify")  # delivered by Home Assistant's notify
    plain = Notification(source="connector", title="HouseMind: problem", message="Planner does not answer.")
    m.on_notification(None, plain)  # not a rule's message: never reworded
    assert ha.calls[-1][2]["message"] == "Planner does not answer." and len(m.assistant.calls) == 1
