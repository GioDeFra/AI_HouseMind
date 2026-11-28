"""Rules with ready profiles, presence and night (HOUSE-88, D-37, D-41)."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import EXAMPLE
from test_planner import FakeBus, day_profile, forecast_event
from test_setup import FakeConnector, ask, web_settings

from housemind.common.api import Client
from housemind.common.config import load_config
from housemind.common.events import RulesChanged
from housemind.common.presence import asleep, check_presence, decide, discover
from housemind.common.rules import base_rules, check_rules, complete, default_rules, with_profile
from housemind.common.store import open_store
from housemind.connector.setup import state_history
from housemind.planner.api import PlannerApi
from housemind.planner.job import Planner, stored_comfort_level, stored_rules
from housemind.planner.schema import MIGRATIONS
from housemind.web import setup
from housemind.web.server import Web

ROME = datetime(2026, 3, 4, 23, tzinfo=UTC)  # midnight in Rome


@pytest.fixture
def config():
    return load_config(EXAMPLE)


def by_id(rules):
    return {r["id"]: r["params"] for r in rules}


def test_only_the_rules_of_the_devices_present(config):
    rules = by_id(base_rules(config.devices))
    assert rules["battery:battery_reserve"] == {"percent": 10}
    assert rules["heat_pump:comfort_heat"] == {"min_c": 20.0, "max_c": 22.0}
    assert rules["washing_machine:max_delay"] == {"hours": 4.0}
    assert rules["dishwasher:max_delay"] == {"hours": 18.0}  # a dishwasher waits longer
    assert not any("humidity" in r or "ev_" in r for r in rules)  # no dehumidifier, no car in this home


def test_a_profile_moves_every_value_at_once(config):
    base = by_id(base_rules(config.devices))
    saving = by_id(default_rules(config.devices, "saving"))
    comfort = by_id(default_rules(config.devices, "comfort"))
    assert by_id(default_rules(config.devices)) == base
    assert saving["battery:battery_reserve"]["percent"] < base["battery:battery_reserve"]["percent"]
    assert comfort["battery:battery_reserve"]["percent"] > base["battery:battery_reserve"]["percent"]
    assert saving["heat_pump:comfort_heat"]["min_c"] < base["heat_pump:comfort_heat"]["min_c"]
    assert comfort["heat_pump:away_widen"]["degrees"] < base["heat_pump:away_widen"]["degrees"]
    assert saving["dishwasher:max_delay"]["hours"] > comfort["dishwasher:max_delay"]["hours"]
    for profile in ("saving", "comfort"):
        check_rules(default_rules(config.devices, profile), config.devices)  # every profile passes its own checks
    with pytest.raises(ValueError):
        with_profile(base_rules(config.devices), "luxury")


@pytest.mark.requirement("RNF-07")
def test_a_rule_never_asks_for_something_unsafe(config):
    def changed(rule_id, **params):
        rules = default_rules(config.devices)
        for r in rules:
            if r["id"] == rule_id:
                r["params"].update(params)
        return rules

    check_rules(default_rules(config.devices), config.devices)
    for rules, message in (
        (changed("battery:battery_reserve", percent=150), "between 0 and 100"),
        (changed("heat_pump:comfort_heat", min_c=21.5, max_c=22.0), "at least 1 °C"),
        (changed("dishwasher:quiet_hours", **{"from": "25:00"}), "a time like"),
        (changed("battery:battery_reserve", percent=True), "between"),
        (
            [*default_rules(config.devices), {"id": "car:ev_min_charge", "type": "ev_min_charge", "device": "car"}],
            "device",
        ),
    ):
        with pytest.raises(ValueError, match=message):
            check_rules(rules, config.devices)


def test_rules_follow_the_devices_of_the_home(config):
    kept = default_rules(config.devices, "comfort")
    fewer = [d for d in config.devices if d.id != "dishwasher"]
    more = [*fewer, SimpleNamespace(id="car", kind="ev_charger")]
    completed = by_id(complete(kept, more))
    assert "dishwasher:max_delay" not in completed
    assert completed["battery:battery_reserve"]["percent"] == 20  # kept as the user left it
    assert completed["car:ev_ready_by"]["mode"] == "ready_by"  # a new device starts from its base rules


@pytest.fixture
def planning(config, tmp_path):
    db = open_store(tmp_path / "planner.sqlite", MIGRATIONS)
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    planner = Planner(clock=lambda: ROME)
    planner.load_rules(service)
    return planner, service


@pytest.mark.requirement("RF-11")
def test_new_rules_replan_at_once(planning, config):
    planner, service = planning
    load, pv = day_profile()
    rules = default_rules(config.devices, "comfort")
    planner.on_rules(service, RulesChanged(source="web", profile="comfort", rules=rules, changed_by="Gio"))
    assert service.bus.sent == []  # no forecast yet: nothing to plan again
    planner.on_forecast(service, forecast_event("consumption", ROME, load))
    planner.on_forecast(service, forecast_event("pv", ROME, pv))
    soc = [r["value"] for r in service.db.execute("SELECT value FROM plan_steps WHERE device = 'battery_soc'")]
    assert min(soc) >= 0.2 * config.device("battery").capacity_kwh - 1e-6  # the comfort profile keeps 20 %

    saving = default_rules(config.devices, "saving")
    planner.on_rules(service, RulesChanged(source="web", profile="saving", rules=saving, changed_by="Gio"))
    reasons = [r["reason"] for r in service.db.execute("SELECT reason FROM plans ORDER BY id")]
    assert reasons == ["hourly", "rules"]
    profile, stored, _ = stored_rules(service.db, config.devices)
    assert profile == "saving" and by_id(stored) == by_id(saving)
    assert stored_comfort_level(service.db) == "balanced"
    planner.on_rules(
        service, RulesChanged(source="web", profile="saving", rules=saving, comfort_level="comfort", changed_by="Gio")
    )
    assert stored_comfort_level(service.db) == planner.comfort_level == "comfort"  # D-68, kept with the rules


def test_rules_that_do_not_pass_the_checks_are_ignored(planning, config):
    planner, service = planning
    bad = default_rules(config.devices)
    bad[0]["params"] = {"percent": -5}
    planner.on_rules(service, RulesChanged(source="web", profile="balanced", rules=bad))
    assert service.db.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0
    # rules kept for a device later removed from the home file are dropped, the rest is kept
    old = [*default_rules(config.devices), {"id": "dehumidifier:humidity_max", "type": "humidity_max"}]
    planner.on_rules(service, RulesChanged(source="web", profile="balanced", rules=old))
    assert len(planner.rules) == len(base_rules(config.devices))


def test_the_planner_tells_the_pages_its_rules(planning, config, tmp_path):
    planner, service = planning
    settings = SimpleNamespace(database=lambda name: tmp_path / f"{name}.sqlite")
    server = PlannerApi(settings, config).build("k" * 32).serve(0, host="127.0.0.1")
    try:
        shown = Client(f"http://127.0.0.1:{server.server_port}", "k" * 32).get("/rules")
    finally:
        server.shutdown()
    assert shown["profile"] == "balanced" and len(shown["rules"]) == len(base_rules(config.devices))
    assert shown["profiles"]["saving"] == "Risparmio"


# --- presence and night ----------------------------------------------------------------------------------------

STATES = [
    {"entity_id": "alarm_control_panel.casa", "state": "disarmed", "attributes": {"friendly_name": "Allarme"}},
    {"entity_id": "person.anna", "state": "home", "attributes": {}},
    {"entity_id": "person.luca", "state": "not_home", "attributes": {}},
    {"entity_id": "input_boolean.siamo_via", "state": "off", "attributes": {"friendly_name": "Siamo via"}},
    {"entity_id": "input_boolean.buonanotte", "state": "off", "attributes": {"friendly_name": "Buonanotte"}},
    {"entity_id": "binary_sensor.pixel_focus", "state": "off", "attributes": {}},
    {"entity_id": "light.kitchen", "state": "on", "attributes": {}},
]


def test_sources_are_found_and_personal_ones_start_off():
    found = discover(STATES)
    away = {s["kind"]: s for s in found["away"]["sources"]}
    night = {s["kind"]: s for s in found["night"]["sources"]}
    assert set(away) == {"alarm", "button", "people"} and set(night) == {"alarm", "button", "phone"}
    assert away["people"]["entities"] == ["person.anna", "person.luca"]
    assert away["people"]["enabled"] is False and night["phone"]["enabled"] is False
    assert away["alarm"]["enabled"] and night["button"]["entities"] == ["input_boolean.buonanotte"]
    check_presence(found)


def test_the_first_source_that_answers_decides():
    choice = discover(STATES)
    states = {s["entity_id"]: s["state"] for s in STATES}
    late = datetime(2026, 3, 4, 23, 30)  # a Wednesday
    result = decide(choice, states, late)
    assert result["away"] is False and result["away_by"] == "Allarme"
    assert result["night"] is False and result["night_by"] == "Allarme"  # the alarm answers first, disarmed
    states["alarm_control_panel.casa"] = "unavailable"  # it does not answer: the next source decides
    assert decide(choice, states, late)["night_by"] == "Buonanotte"
    states["input_boolean.buonanotte"] = "unknown"
    assert decide(choice, states, late) == {
        **decide(choice, states, late),
        "night": True,
        "night_by": "Orario di sonno",
    }
    # people only with consent, and "anyone out" or "everyone out" as the user chose
    people = next(s for s in choice["away"]["sources"] if s["kind"] == "people")
    choice["away"]["sources"] = [people]
    people["enabled"] = True
    with pytest.raises(ValueError, match="consent"):
        check_presence(choice)
    assert decide(choice, states, late)["away_by"] is None  # without consent it is not used
    people["consent"] = True
    assert decide(choice, states, late)["away"] is False
    choice["away"]["people"] = "any"
    assert decide(choice, states, late)["away"] is True


def test_the_sleep_schedule_crosses_midnight_and_changes_at_the_weekend():
    schedule = {"weekday": {"sleep": "23:00", "wake": "07:00"}, "weekend": {"sleep": "00:30", "wake": "09:00"}}
    assert asleep(schedule, datetime(2026, 3, 4, 23, 30)) and asleep(schedule, datetime(2026, 3, 5, 6, 0))
    assert not asleep(schedule, datetime(2026, 3, 5, 7, 0))
    assert asleep(schedule, datetime(2026, 3, 7, 8, 0)) and not asleep(schedule, datetime(2026, 3, 7, 0, 10))


class HistoryHomeAssistant:
    def __init__(self):
        self.sent = []

    def call(self, kind, **payload):
        self.sent.append((kind, payload))
        return {e: [{"s": "armed_night", "lu": ROME.timestamp()}] for e in payload["entity_ids"]}


@pytest.mark.requirement("RNF-01")
def test_only_states_of_presence_sources_are_read():
    ha = HistoryHomeAssistant()
    history = state_history(ha, ["alarm_control_panel.casa", "light.kitchen", "device_tracker.phone"], ROME, ROME)
    kind, payload = ha.sent[0]
    assert kind == "history/history_during_period"
    assert payload["entity_ids"] == ["alarm_control_panel.casa"]  # no tracker, no position
    assert payload["no_attributes"] is True
    assert history == {"alarm_control_panel.casa": [[ROME.isoformat(), "armed_night"]]}
    assert state_history(ha, ["light.kitchen"], ROME, ROME) == {}


class PresenceConnector(FakeConnector):
    def get(self, path):
        if path.startswith("/presence/history"):
            self.calls.append(path)
            return {"history": {"alarm_control_panel.casa": [["2026-03-04T21:00:00+00:00", "armed_night"]]}}
        return super().get(path)


class RetainBus(FakeBus):
    def publish(self, topic, event, retain=False):
        self.sent.append((topic, event, retain))


def test_the_page_publishes_the_rules_and_previews_last_night(tmp_path, config):
    path = tmp_path / "home.yaml"
    setup.write_home(path, config.model_dump(mode="json", by_alias=True, exclude_none=True))
    bus, connector = RetainBus(), PresenceConnector()
    settings = web_settings(tmp_path, WEB_DEV_ADMIN="1")
    now = lambda: datetime(2026, 3, 5, 10, tzinfo=UTC)  # noqa: E731
    server = Web(settings, clients={"connector": connector}, bus=bus, now=now).serve(0, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}"
    choice = discover(STATES)
    try:
        status, shown = ask(url, "/api/rules")
        assert status == 200 and shown["profile"] == "balanced"  # the planner is not there: base rules
        assert shown["comfort_level"] == "balanced" and set(shown["comfort_levels"]) == {
            "saving",
            "balanced",
            "comfort",
        }
        rules = default_rules(config.devices, "saving")
        body = {"profile": "saving", "rules": rules, "presence": choice, "comfort_level": "comfort"}
        assert ask(url, "/api/rules", body=body, method="PUT") == (200, {"published": True})
        topic, event, retain = bus.sent[0]
        assert topic == "housemind/rules/changed" and retain and event.changed_by == "Sviluppo"
        assert event.comfort_level == "comfort"  # D-68
        assert ask(url, "/api/rules", body={**body, "comfort_level": "luxury"}, method="PUT")[0] == 400
        bad = {**body, "rules": [{**rules[0], "params": {"percent": 500}}]}
        assert ask(url, "/api/rules", body=bad, method="PUT")[0] == 400
        status, defaults = ask(
            url, "/api/rules/defaults", body={"profile": "comfort", "devices": [{"id": "b", "kind": "battery"}]}
        )
        assert defaults["rules"] == [
            {"id": "b:battery_reserve", "type": "battery_reserve", "device": "b", "params": {"percent": 20.0}}
        ]
        status, preview = ask(url, "/api/presence/preview", body={"presence": choice})
    finally:
        server.shutdown()
    assert status == 200 and preview["hours"][0]["at"] == "18:00" and len(preview["hours"]) == 16
    assert preview["hours"][4]["night"] is True and preview["hours"][4]["night_by"] == "Allarme"  # armed at 22:00
    assert preview["hours"][0]["night"] is False  # before the alarm is armed, the sleep schedule says no
