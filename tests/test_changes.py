"""Changes in the home (HOUSE-96, D-61): declared from the setup page, or found by the forecaster and confirmed by
the administrator; a source of data that appears or disappears is handled the same way."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from conftest import EXAMPLE
from synthetic import HOUR, START, home
from test_control import Services
from test_forecaster import FakeBus, receive
from test_rules import RetainBus
from test_setup import ask, draft, web_settings

from housemind.common.config import load_config
from housemind.common.events import Period, PeriodsChanged, TrainingDecision
from housemind.common.settings import Settings
from housemind.common.store import migrate, open_store
from housemind.connector.annotations import add_annotation, periods
from housemind.connector.job import Connector
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.forecaster.data import Home, exceptional, since_change
from housemind.forecaster.job import Forecaster, on_periods
from housemind.forecaster.model import champion, home_inputs, spec_for, train, training_data
from housemind.forecaster.monitor import CHANGE_NIGHTS, undeclared_change
from housemind.forecaster.schema import MIGRATIONS
from housemind.forecaster.studies import due_reason
from housemind.web.server import Web
from housemind.web.setup import home_file, touched

TZ = ZoneInfo("Europe/Rome")
NOW = START + timedelta(days=70)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)


def trained(db, tmp_path, quantities=("consumption",), days=56):
    load_kw, pv_kw, weather = home(days, seed=7)
    receive(db, "consumption", load_kw, weather)
    receive(db, "pv", pv_kw)
    now = START + timedelta(days=days)
    for quantity in quantities:
        train(db, quantity, TZ, now, tmp_path / "models")
        assert champion(db, quantity)
    return now


def periods_event(*items):
    return PeriodsChanged(source="connector", periods=[Period(**item) for item in items])


# --- what a new home file touches -------------------------------------------------------------------------------


def test_a_new_device_touches_consumption_and_a_new_inverter_only_pv():
    before = home_file(draft())
    more = draft(boxes={**draft()["boxes"], "water_heater": ["sensor.boiler_power"]})
    found = touched(before, home_file(more))
    assert [c["quantity"] for c in found] == ["consumption"] and not found[0]["replaced"]
    assert "new device boiler" in found[0]["reasons"]
    swapped = draft(boxes={**draft()["boxes"], "consumption": ["sensor.boiler_power"]})
    found = touched(before, home_file(swapped))
    assert found[0]["quantity"] == "consumption" and found[0]["replaced"]  # one sensor for another
    assert touched(None, before) == [] and touched(before, before) == []


@pytest.mark.requirement("RF-04")
def test_the_setup_page_writes_a_dated_change_for_the_quantity_touched(tmp_path):
    services = Services()
    web = Web(web_settings(tmp_path), clients={"connector": services}, bus=RetainBus())
    server = web.serve(0, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        assert ask(url, "/api/setup/save", user="u1", body=draft(), method="POST")[1]["noted"] == []  # first file
        more = draft(boxes={**draft()["boxes"], "water_heater": ["sensor.boiler_power"]})
        status, checked = ask(url, "/api/setup/check", user="u1", body=more, method="POST")
        assert status == 200 and checked["changes"][0]["quantity"] == "consumption"
        change = {"date": "2026-04-01T00:00:00+02:00", "continues": False}
        status, saved = ask(url, "/api/setup/save", user="u1", body={**more, "change": change}, method="POST")
        assert status == 200 and saved["noted"] == ["consumption"]
        method, path, body = services.sent[-1]
        assert (method, path, body["kind"], body["quantity"]) == ("POST", "/annotations", "change", "consumption")
        assert body["start"] == "2026-04-01T00:00:00+02:00"
        # a sensor only replaced by a new one that continues its series is no change
        new_meter = {"sensor.home_power_2": {"kind": "power", "unit": "W", "mean_last_day": 1.0}}
        swapped = draft(
            boxes={**more["boxes"], "consumption": ["sensor.home_power_2"]}, sensors={**more["sensors"], **new_meter}
        )
        swap = {"date": "2026-05-01T00:00:00+02:00", "continues": True}
        status, saved = ask(url, "/api/setup/save", user="u1", body={**swapped, "change": swap}, method="POST")
        assert status == 200 and saved["noted"] == []
        # HOUSE-149: only a mistake of the setup corrected: the history stays usable, nothing is noted
        fixed = draft(boxes={**swapped["boxes"], "water_heater": []}, sensors=swapped["sensors"])
        correction = {"date": "2026-05-02T00:00:00+02:00", "correction": True}
        status, saved = ask(url, "/api/setup/save", user="u1", body={**fixed, "change": correction}, method="POST")
        assert status == 200 and saved["noted"] == []
    finally:
        server.shutdown()


# --- the connector keeps them and tells the forecaster ----------------------------------------------------------


def test_the_connector_keeps_changes_and_sends_the_periods_once(tmp_path):
    config = load_config(EXAMPLE)
    old = open_store(tmp_path / "old.sqlite", CONNECTOR[:-2])
    with old:  # an annotation written before the change kind existed
        old.execute(
            "INSERT INTO annotations (kind, start, end, note, created_at) VALUES ('away', ?, ?, 'old', ?)",
            (START.isoformat(), (START + HOUR).isoformat(), START.isoformat()),
        )
    old.close()
    db = open_store(tmp_path / "old.sqlite", CONNECTOR)  # the new migration keeps the old annotations
    assert db.execute("SELECT kind FROM annotations").fetchone()[0] == "away"
    with pytest.raises(ValueError, match="quantity"):
        add_annotation(db, config, "change", START, START + HOUR)
    add_annotation(db, config, "change", START, START + HOUR, quantity="pv", note="second inverter")
    add_annotation(db, config, "exceptional", START, START + timedelta(days=2), note="guests")
    assert [p["kind"] for p in periods(db)] == ["change", "exceptional"]
    service = SimpleNamespace(name="connector", db=db, config=config, bus=FakeBus())
    connector = Connector(Settings.from_env(), clock=lambda: NOW)
    connector.periods(service, NOW)
    connector.periods(service, NOW)
    sent = [e for _, e in service.bus.sent]
    assert len(sent) == 1 and sent[0].periods[0].quantity == "pv"


def test_the_migration_still_runs_on_a_fresh_database(tmp_path):
    db = open_store(tmp_path / "c.sqlite", CONNECTOR)
    migrate(db, CONNECTOR)
    assert "quantity" in {r[1] for r in db.execute("PRAGMA table_info(annotations)")}


# --- the forecaster acts on them --------------------------------------------------------------------------------


@pytest.mark.requirement("RF-09")
def test_a_declared_change_puts_only_its_quantity_back_on_the_baseline(db, tmp_path):
    now = trained(db, tmp_path, ("consumption", "pv"))
    service = SimpleNamespace(name="forecaster", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    change = now - timedelta(days=3)
    on_periods(
        service, periods_event({"kind": "change", "quantity": "consumption", "start": change, "end": change + HOUR})
    )
    assert champion(db, "consumption") is None and champion(db, "pv") is not None
    assert since_change(db, "consumption") == change and since_change(db, "non_controllable") == change
    # the same periods again do nothing more
    on_periods(
        service, periods_event({"kind": "change", "quantity": "consumption", "start": change, "end": change + HOUR})
    )
    assert db.execute("SELECT COUNT(*) FROM changes").fetchone()[0] == 1
    # too few days after the change: no model, no study; four weeks later, a study with the new window
    assert training_data(db, "consumption", Home(TZ), now) is None
    assert due_reason(db, "consumption", now, since_change=change) is None
    later = change + timedelta(days=29)
    assert due_reason(db, "consumption", later, since_change=change) in ("first study", "change in the home")


def test_an_exceptional_period_leaves_the_training(db, tmp_path):
    now = trained(db, tmp_path)
    days = (now - timedelta(days=20), now - timedelta(days=18))
    on_periods(SimpleNamespace(db=db), periods_event({"kind": "exceptional", "start": days[0], "end": days[1]}))
    assert exceptional(db) == [days]
    inputs = home_inputs(db, "consumption", Home(TZ), now - timedelta(days=30), now)
    assert inputs.excluded[inputs.position(days[0])] and not inputs.excluded[inputs.position(days[1])]
    _, grid, rows, _ = training_data(db, "consumption", Home(TZ), now)
    first, last = grid.position(days[0]), grid.position(days[1])
    inside = (rows["target"] >= first) & (rows["target"] < last)
    assert rows["target"].size and not inside.any()


def score(db, day, source, value):
    with db:
        db.execute(
            "INSERT OR REPLACE INTO evaluations VALUES (?, 'consumption', ?, ?, 0, 0.8, 24)",
            (day.isoformat(), source, value),
        )


@pytest.mark.requirement("RF-09")
def test_an_undeclared_change_asks_the_administrator_since_when(db, tmp_path):
    now = trained(db, tmp_path)
    row = champion(db, "consumption")
    source = f"model-v{row['version']}"
    for day in range(10):
        when = now - timedelta(days=10 - day)
        high = day >= 4  # the error rose six days ago and stayed high
        score(db, when, source, row["error"] * (2.5 if high else 0.9))
        score(db, when, "baseline", row["error"] * 2.0)
        with db:
            db.execute(
                "INSERT INTO drift VALUES (?, 'consumption', 'scale', ?)", (when.isoformat(), 0.6 if high else 0.05)
            )
    assert undeclared_change(db, "consumption") == now - timedelta(days=6)
    service = SimpleNamespace(name="forecaster", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    forecaster = Forecaster(tmp_path / "models", clock=lambda: now)
    forecaster.ask_about_change(service, "consumption", now - timedelta(days=6), now)
    forecaster.ask_about_change(service, "consumption", now - timedelta(days=6), now)  # asked once
    notes = [e for t, e in service.bus.sent if t == "housemind/notifications/send"]
    assert len(notes) == 1 and "Has something changed in the home" in notes[0].message
    request = db.execute("SELECT * FROM training_requests").fetchone()
    assert request["kind"] == "change" and request["since"] == (now - timedelta(days=6)).isoformat()
    versions = db.execute("SELECT COUNT(*) FROM models").fetchone()[0]
    event = TrainingDecision(source="web", quantity="consumption", approve=True, kind="change")
    forecaster.on_decision(service, event)
    assert db.execute("SELECT status FROM training_requests").fetchone()[0] == "approved"
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == versions  # the dated change resets, not this
    assert CHANGE_NIGHTS == 5


def test_one_strange_day_asks_nothing(db, tmp_path):
    now = trained(db, tmp_path)
    row = champion(db, "consumption")
    for day in range(6):
        when = now - timedelta(days=6 - day)
        score(db, when, f"model-v{row['version']}", row["error"] * (3 if day == 5 else 0.9))
        with db:
            db.execute("INSERT INTO drift VALUES (?, 'consumption', 'scale', 0.6)", (when.isoformat(),))
    assert undeclared_change(db, "consumption") is None


def test_the_administrator_answers_from_the_control_page(tmp_path):
    services, bus = Services(), RetainBus()
    clients = {name: services for name in ("connector", "planner", "forecaster", "assistant")}
    now = datetime(2026, 4, 10, 12, tzinfo=UTC)
    server = Web(web_settings(tmp_path), clients=clients, bus=bus, now=lambda: now).serve(0, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        since = "2026-04-03T00:00:00+00:00"
        yes = {"approve": True, "kind": "change", "since": since}
        assert ask(url, "/api/training/consumption", user="u1", body=yes, method="POST")[0] == 200
        _, path, body = services.sent[-1]
        assert path == "/annotations" and body["kind"] == "change" and body["quantity"] == "consumption"
        no = {"approve": False, "kind": "change", "since": since}
        assert ask(url, "/api/training/heat_pump", user="u1", body=no, method="POST")[0] == 200
        _, _, body = services.sent[-1]
        assert body["kind"] == "exceptional" and body["start"] == since and body["end"] == now.isoformat()
        topic, event, _ = bus.sent[-1]
        assert event.kind == "change" and event.approve is False and event.quantity == "heat_pump"
    finally:
        server.shutdown()


def test_a_source_that_appears_puts_the_model_aside_and_asks_for_a_study(db, tmp_path):
    now = trained(db, tmp_path, ("pv",))
    with db:
        db.execute(
            "INSERT INTO studies (quantity, reason, status, requested_at, finished_at, data_days)"
            " VALUES ('pv', 'first study', 'done', ?, ?, 56)",
            (now.isoformat(), now.isoformat()),
        )
    same = spec_for("pv", "24h", Home(TZ).sources())
    assert due_reason(db, "pv", now + HOUR, expected=same) is None
    with_place = Home(TZ, 41.9, 12.5)  # the position of the home arrives: the sun position becomes an input
    expected = spec_for("pv", "24h", with_place.sources())
    assert "sun_elevation" in expected.features
    assert due_reason(db, "pv", now + HOUR, expected=expected) == "a source of data appeared or disappeared"
    assert json.loads(champion(db, "pv")["features"]) != expected.signature
