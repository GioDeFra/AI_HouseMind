"""Advice for every device (HOUSE-105, RF-12, RF-16).

The plan becomes one sentence per device; a cycle the family asks to start when convenient, with the time it
must end by, comes from Home Assistant; the plan is made again at once when something changes.
"""

import copy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest
import synthetic
import yaml
from conftest import EXAMPLE
from test_device_models import FakeBus
from test_heat_pump_mode import home_with, thermal  # noqa: F401 - the fixture of the thermal model
from test_optimizer import START, config, known, models  # noqa: F401 - fixtures of the synthetic home
from test_planner import day_profile, forecast_event
from test_presence_and_hot_water import presence_event

from housemind.common.config import ConfigError, load_config
from housemind.common.events import CYCLE_REQUESTED, CycleRequested, SeriesPoint, SeriesUpdated
from housemind.common.store import open_store
from housemind.connector.requests import finish_by, watch_requests
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.planner.advice import advise
from housemind.planner.home import STEP, plan_home
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS as PLANNER
from housemind.planner.tariff import buy_price

ROME = ZoneInfo("Europe/Rome")
HOUR = timedelta(hours=1)


@pytest.fixture(scope="module")
def house():
    return synthetic.device_home(60, seed=5)


def prices(plan, cfg):
    buy = [buy_price(cfg.tariff, t.astimezone(ROME)) for t in plan.times]
    return buy, [cfg.tariff.sell_eur_kwh] * len(plan.times)


@pytest.mark.requirement("RF-12")
def test_every_device_gets_a_concrete_sentence(config, models, house):  # noqa: F811
    request = {"id": 7, "device": "washing_machine", "finish_by": START + 20 * HOUR}
    plan = plan_home(known(config, models, house, [request], humidity=58.0))
    advice = {a.device: a for a in advise(plan, config, ROME, *prices(plan, config))}
    assert set(advice) == {"battery", "washing_machine", "boiler", "dehumidifier"}
    start = f"{(START + plan.devices['washing_machine']['starts'][7] * STEP).astimezone(ROME):%H:%M}"
    text = advice["washing_machine"].text
    assert text.startswith("Start the washing machine ")
    found = [w.rstrip(".") for w in text.split() if ":" in w]
    assert found[0] <= start <= found[-1]  # the planned start, or a span around it that costs about the same
    assert advice["boiler"].text.startswith(("Heat the water (boiler)", "No need to heat"))
    assert advice["dehumidifier"].text.startswith(("Turn on the dehumidifier", "Keep the dehumidifier off"))
    assert advice["battery"].text.startswith(("Charge the battery", "Use the battery"))
    safe = copy.copy(plan)
    safe.fallback = True
    assert advise(safe, config, ROME, *prices(plan, config)) == []  # a safe plan leaves every device alone


def test_the_heat_pump_advice_is_the_thermostat_setpoint(house, thermal):  # noqa: F811
    cfg = home_with("managed")
    k = known(cfg, {"heat_pump": thermal}, house)
    k.series["indoor_temperature"] = {START - n * STEP: 23.0 for n in range(1, 8)}
    plan = plan_home(k)
    (advice,) = [a for a in advise(plan, cfg, ROME, *prices(plan, cfg)) if a.device == "heat_pump"]
    setpoint = f"{plan.devices['heat_pump']['temp'][0]:.1f}"
    assert advice.text.startswith(f"Set the thermostat (heat pump) to {setpoint} °C") and advice.now


def test_a_plan_made_within_the_hour_also_advises_the_heat_pump(house, thermal):  # noqa: F811
    """A cycle loaded at :30 plans again from there: one hour more of the heat pump than of whole hours (HOUSE-128)."""
    cfg = home_with("managed")
    k = known(cfg, {"heat_pump": thermal}, house)
    k.series["indoor_temperature"] = {START - n * STEP: 23.0 for n in range(1, 8)}
    k.start = START + 2 * STEP
    plan = plan_home(k)
    assert len(plan.devices["heat_pump"]["running"]) == 25
    assert [a for a in advise(plan, cfg, ROME, *prices(plan, cfg)) if a.device == "heat_pump"]


def test_the_time_set_in_home_assistant_is_a_request(tmp_path):
    raw = load_config(EXAMPLE)
    devices = [
        d.model_copy(update={"request": "input_datetime.washer_end"}) if d.id == "washing_machine" else d
        for d in raw.devices
    ]
    cfg = raw.model_copy(update={"devices": devices})
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    service = SimpleNamespace(name="connector", db=db, config=cfg, bus=FakeBus())
    now = datetime(2026, 6, 15, 8, tzinfo=UTC)  # 10:00 in Rome

    class States:
        def __init__(self, state):
            self.state = state

        def call(self, kind, **payload):
            assert kind == "get_states"
            return [
                {"entity_id": "input_datetime.washer_end", "state": self.state},
                {"entity_id": "light.x", "state": "on"},
            ]

    assert watch_requests(service, now, States("2026-06-15 18:00:00")) == []  # what was there before is no request
    (sent,) = watch_requests(service, now, States("2026-06-15 19:30:00"))
    assert sent.device == "washing_machine" and sent.finish_by == datetime(2026, 6, 15, 17, 30, tzinfo=UTC)
    assert service.bus.sent[-1][0] == CYCLE_REQUESTED
    assert watch_requests(service, now, States("2026-06-15 19:30:00")) == []  # the same time again: nothing new
    assert watch_requests(service, now, States("2026-06-15 09:00:00")) == []  # a time already past
    assert finish_by("08:00:00", now, ROME) == datetime(2026, 6, 16, 6, tzinfo=UTC)  # a time alone: the next one
    assert finish_by("unavailable", now, ROME) is None


def test_only_a_cycle_takes_a_request(tmp_path):
    raw = load_config(EXAMPLE).model_dump(mode="json", by_alias=True, exclude_none=True)
    raw["devices"][0]["request"] = "input_datetime.heat_pump_end"
    path = tmp_path / "home.yaml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ConfigError, match="input_datetime of a cycle"):
        load_config(path)


@pytest.fixture
def planning(tmp_path):
    raw = load_config(EXAMPLE)
    db = open_store(tmp_path / "planner.sqlite", PLANNER)
    service = SimpleNamespace(name="planner", db=db, config=raw, bus=FakeBus())
    issued = datetime(2026, 3, 4, 23, tzinfo=UTC)
    planner = Planner(clock=lambda: issued)
    load, pv = day_profile()
    planner.on_forecast(service, forecast_event("consumption", issued, load))
    planner.on_forecast(service, forecast_event("pv", issued, pv))
    return planner, service, issued


@pytest.mark.requirement("RF-12")
def test_a_request_plans_again_at_once_and_ends_when_the_cycle_starts(planning):
    planner, service, issued = planning
    db = service.db
    model = {"kind": "cycle", "ready": True, "reason": "", "params": {"profile_kw": [0.5, 2.0, 0.3, 0.2]}}
    planner.on_devices(service, SimpleNamespace(models={"washing_machine": model}))
    planner.on_request(
        service, CycleRequested(source="connector", device="washing_machine", finish_by=issued + 20 * HOUR)
    )
    reasons = [r["reason"] for r in db.execute("SELECT reason FROM plans ORDER BY id")]
    assert reasons == ["hourly", "cycle"]
    texts = [r["text"] for r in db.execute("SELECT text FROM advice WHERE device = 'washing_machine'")]
    assert len(texts) == 1 and texts[0].startswith("Start the washing machine")
    assert db.execute("SELECT status FROM requests").fetchone()[0] == "planned"
    # the family pressed start: its own power says so, and the next plan no longer places it
    point = SeriesPoint(start=issued + 2 * HOUR, kw=0.5)
    series = SeriesUpdated(
        source="connector", quantity="device", resolution="15min", points=[point], device="washing_machine"
    )
    planner.on_series(service, series)
    planner.plan(service, issued)
    assert db.execute("SELECT status FROM requests").fetchone()[0] == "done"
    assert planner.last_plan.devices == {} and "no cycle" in planner.last_plan.left_alone["washing_machine"]
    # a request for a time already past is not kept
    planner.on_request(service, CycleRequested(source="connector", device="washing_machine", finish_by=issued - HOUR))
    assert db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 1


def test_the_plan_changes_when_the_home_is_left_empty(planning):
    planner, service, _ = planning
    planner.on_presence(service, presence_event())
    planner.on_presence(service, presence_event())  # the same: nothing to plan again
    planner.on_presence(service, presence_event(away=True))
    reasons = [r["reason"] for r in service.db.execute("SELECT reason FROM plans ORDER BY id")]
    assert reasons == ["hourly", "change", "change"]


@pytest.mark.requirement("RF-16")
def test_every_message_worth_sending_goes_out(planning, monkeypatch):
    # no daily cap: only the pause between the same messages and the quiet hours hold them back
    planner, service, issued = planning
    monkeypatch.setattr("housemind.planner.job.NOTIFY_FROM_EUR", -1e9)  # every plan worth a message
    monkeypatch.setattr("housemind.planner.notify.COOLDOWN", timedelta(0))  # and no pause between the same ones
    monkeypatch.setattr("housemind.planner.job.quiet", lambda known, now, tz: False)  # nor quiet hours
    for _ in range(5):
        planner.plan(service, issued, reason="rules")
    sent = [t for t, *_ in service.bus.sent if t == "housemind/notifications/send"]
    assert len(sent) >= 5  # one at least for each plan: none dropped after the third


def test_the_plans_table_keeps_its_steps_when_it_learns_a_new_reason(tmp_path):
    path = tmp_path / "planner.sqlite"
    old = open_store(path, PLANNER[:-1])
    with old:
        old.execute("INSERT INTO plans (id, computed_at, reason) VALUES (1, '2026-03-01T00:00:00+00:00', 'hourly')")
        old.execute("INSERT INTO plan_steps VALUES (1, '2026-03-01T00:00:00+00:00', 'battery', 'idle', 0)")
    old.close()
    db = open_store(path, PLANNER)
    assert db.execute("SELECT COUNT(*) FROM plan_steps").fetchone()[0] == 1
    db.execute("INSERT INTO plans (computed_at, reason) VALUES ('2026-03-01T01:00:00+00:00', 'change')")
    assert np.array(db.execute("PRAGMA foreign_key_check").fetchall()).size == 0
