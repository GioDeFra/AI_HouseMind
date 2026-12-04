"""Security tests: who may use which topic, secrets never shown, hostile input refused (Confluence page 11)."""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import EXAMPLE, ROOT
from paho.mqtt.client import topic_matches_sub

from housemind.common import events
from housemind.common.config import load_config
from housemind.common.service import MAX_MESSAGE_BYTES, Redact, Service
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.annotations import add_annotation
from housemind.connector.csv_import import MAX_FILE_BYTES, CsvMapping, display_name, import_csv
from housemind.connector.privacy import apply_retention, delete_everything, export_data, safe
from housemind.connector.readings import Reading, ingest
from housemind.connector.schema import MIGRATIONS

ACL = ROOT / "deploy" / "mosquitto" / "acl"

# What each service publishes and listens to in the code; the broker must allow exactly this.
PUBLISHES = {
    "connector": [
        events.READINGS_READY,
        events.SERIES_UPDATED,
        events.WEATHER_UPDATED,
        events.PRESENCE_UPDATED,
        events.CYCLE_REQUESTED,
        events.STATE_UPDATED,
    ],
    "forecaster": [events.FORECASTS_UPDATED, events.NOTIFICATIONS_SEND, events.DEVICES_UPDATED],
    "planner": [events.PLAN_UPDATED, events.NOTIFICATIONS_SEND, events.COMMANDS_REQUEST],
}
LISTENS = {
    "connector": [
        events.NOTIFICATIONS_SEND,
        events.FORECASTS_UPDATED,
        events.PLAN_UPDATED,
        events.RULES_CHANGED,
        events.health_topic("planner"),
    ],
    "forecaster": [events.SERIES_UPDATED, events.WEATHER_UPDATED, events.TRAINING_DECISION, events.PRESENCE_UPDATED],
    "planner": [
        events.FORECASTS_UPDATED,
        events.DEVICES_UPDATED,
        events.SERIES_UPDATED,
        events.WEATHER_UPDATED,
        events.PRESENCE_UPDATED,
        events.CYCLE_REQUESTED,
        events.STATE_UPDATED,
        events.RULES_CHANGED,
    ],
}
SERVICES = ["connector", "forecaster", "planner", "assistant", "web"]


def acl():
    rules, user = {}, None
    for line in ACL.read_text().splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        if words[0] == "user":
            user = words[1]
            rules[user] = {"read": set(), "write": set()}
        elif words[0] == "topic":
            rules[user][words[1]].add(words[2])
    return rules


def allowed(patterns, topic):
    return any(topic_matches_sub(p, topic) for p in patterns)


def test_every_service_has_a_user():
    assert set(acl()) == set(SERVICES)


@pytest.mark.parametrize("service", SERVICES)
def test_each_service_reports_only_its_own_health(service):
    writes = acl()[service]["write"]
    assert events.health_topic(service) in writes
    assert not any(t.startswith("housemind/health/") and t != events.health_topic(service) for t in writes)


def test_the_broker_allows_what_the_code_does():
    rules = acl()
    for service, topics in PUBLISHES.items():
        for topic in topics:
            assert allowed(rules[service]["write"], topic), f"{service} cannot publish {topic}"
    for service, topics in LISTENS.items():
        for topic in topics:
            assert allowed(rules[service]["read"], topic), f"{service} cannot read {topic}"


def test_the_broker_allows_every_topic_the_code_names():
    # HOUSE-158: the lists above are kept by hand, and a new topic was missed (the import progress never reached
    # the PC, the rules never reached the replay): here every publish and subscription is read from the code
    import re

    calls = re.compile(r"(?:publish|\.on)\(\s*([A-Z_]+)\s*,")
    for service in ("connector", "forecaster", "planner", "assistant", "web"):
        for path in (ROOT / "src" / "housemind" / service).glob("*.py"):
            text = path.read_text()
            for name in calls.findall(text):
                topic = getattr(events, name, None)
                if not isinstance(topic, str):
                    continue
                if re.search(rf"\.on\(\s*{name}\s*,", text):
                    assert allowed(acl()[service]["read"], topic), f"{service} cannot read {topic} ({path.name})"
                if re.search(rf"publish\(\s*{name}\s*,", text):
                    assert allowed(acl()[service]["write"], topic), f"{service} cannot publish {topic} ({path.name})"


def test_only_the_planner_asks_for_commands_and_only_the_connector_speaks_for_home_assistant():
    rules = acl()
    writers = {
        topic: {s for s in rules if allowed(rules[s]["write"], topic)}
        for topic in [
            events.COMMANDS_REQUEST,
            events.COMMANDS_RESULT,
            events.SERIES_UPDATED,
            events.WEATHER_UPDATED,
            events.READINGS_READY,
            events.FORECASTS_UPDATED,
        ]
    }
    assert writers[events.COMMANDS_REQUEST] == {"planner"}
    assert writers[events.COMMANDS_RESULT] == {"connector"}
    assert writers[events.SERIES_UPDATED] == writers[events.WEATHER_UPDATED] == {"connector"}
    assert writers[events.FORECASTS_UPDATED] == {"forecaster"}
    # the assistant reads, it never commands (D-06)
    assert rules["assistant"]["write"] == {events.health_topic("assistant")}


def test_the_broker_refuses_anonymous_clients():
    conf = (ROOT / "deploy" / "mosquitto" / "mosquitto.conf").read_text()
    assert "allow_anonymous false" in conf and "acl_file" in conf and "password_file" in conf


SECRET = "eyJhbGciOiJIUzI1NiJ9.super-secret-token"


def test_the_token_is_never_printed():
    settings = Settings.from_env({"HA_URL": "http://ha:8123", "HA_TOKEN": SECRET})
    assert SECRET not in repr(settings)


def test_secrets_are_hidden_in_logs(caplog):
    redact = Redact([SECRET, "short"])
    logger = logging.getLogger("housemind.test")
    caplog.handler.addFilter(redact)
    logger.warning("connecting with %s failed", SECRET)
    assert SECRET not in caplog.text and "***" in caplog.text
    assert redact.hide("short") == "short"  # too short to be a secret: not hidden


class RecordingBus:
    def __init__(self):
        self.sent = []

    def subscribe(self, topic, handler):
        self.handler = handler

    def publish(self, topic, event, retain=False):
        self.sent.append((topic, json.loads(event.to_json())))


def service(tmp_path, **env):
    settings = Settings.from_env({"HOUSE_CONFIG": str(EXAMPLE), "HOUSEMIND_DATA": str(tmp_path), **env})
    svc = Service("connector", MIGRATIONS, settings)
    svc.bus = RecordingBus()
    return svc


def test_a_failure_message_never_carries_the_token(tmp_path):
    svc = service(tmp_path, HA_TOKEN=SECRET)
    svc.health("error", f"login refused for token {SECRET}")
    _, payload = svc.bus.sent[-1]
    assert SECRET not in payload["error"]


def test_malformed_and_oversized_messages_do_not_stop_a_service(tmp_path):
    svc = service(tmp_path)
    received = []
    svc.on(events.SERIES_UPDATED, events.SeriesUpdated, lambda s, e: received.append(e))
    svc.receive(events.SERIES_UPDATED, b"x" * (MAX_MESSAGE_BYTES + 1))
    assert svc.inbox.empty()  # too large: dropped before parsing
    svc.receive(events.SERIES_UPDATED, b'{"source": "connector", "quantity": "rm -rf", "points": []}')
    svc.receive(events.SERIES_UPDATED, b"not json at all")
    good = events.SeriesUpdated(source="connector", quantity="pv", resolution="1h", points=[])
    svc.receive(events.SERIES_UPDATED, good.to_json().encode())
    svc.wait(0.2, 0.2)
    assert received == [good]  # the two bad ones were refused, the service went on
    statuses = [p["status"] for _, p in svc.bus.sent]
    assert statuses.count("error") == 2


def test_unknown_fields_in_an_event_are_refused():
    with pytest.raises(ValueError):
        events.ForecastsUpdated.from_json(
            json.dumps(
                {
                    "source": "x",
                    "issued_at": "2026-01-01T00:00:00Z",
                    "quantity": "pv",
                    "method": "baseline",
                    "steps": [],
                    "command": "battery:discharge",
                }
            )
        )


def test_users_script_never_prints_passwords():
    script = (ROOT / "deploy" / "mosquitto" / "users.sh").read_text()
    assert "echo" not in script and "chmod 0400" in script and "chmod 0600" in script


def test_mqtt_password_comes_from_the_secrets_folder(tmp_path):
    (tmp_path / "planner").write_text("p4ssw0rd-from-volume\n")
    settings = Settings.from_env({"MQTT_SECRETS": str(tmp_path)})
    assert settings.mqtt_password("planner") == "p4ssw0rd-from-volume"
    assert Settings.from_env({}).mqtt_password("planner") is None
    assert Path(tmp_path / "planner").read_text().strip() not in repr(settings)


# --- data of the home: export, deletion, retention, hostile files ---


NOW = datetime(2026, 6, 1, tzinfo=UTC)


@pytest.fixture
def connector_db(tmp_path):
    return open_store(tmp_path / "connector.sqlite", MIGRATIONS)


def test_export_never_carries_a_spreadsheet_formula(connector_db, tmp_path):
    config = load_config(EXAMPLE)
    ingest(connector_db, [Reading("sensor.home_power", NOW, 420, "W")], config, "ha_state")
    add_annotation(connector_db, config, "away", NOW, NOW + timedelta(days=1), note='=HYPERLINK("http://x")', now=NOW)
    path = tmp_path / "export.csv"
    assert export_data(connector_db, path) == 2
    text = path.read_text()
    assert "'=HYPERLINK" in text and "\n=" not in text and ",=" not in text
    assert safe("-12") == "'-12" and safe(-12.5) == -12.5  # numbers stay numbers


@pytest.mark.requirement("RF-01")
def test_the_user_can_delete_everything(connector_db):
    config = load_config(EXAMPLE)
    ingest(connector_db, [Reading("sensor.home_power", NOW, 420, "W")], config, "ha_state")
    add_annotation(connector_db, config, "away", NOW, NOW + timedelta(days=1), now=NOW)
    assert delete_everything(connector_db) == 2
    for table in ("readings", "annotations", "intervals"):
        assert connector_db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0  # noqa: S608


def test_raw_data_are_kept_only_ninety_days(connector_db):
    config = load_config(EXAMPLE)
    old, recent = NOW - timedelta(days=91), NOW - timedelta(days=89)
    ingest(connector_db, [Reading("sensor.home_power", t, 1, "W") for t in (old, recent)], config, "ha_state")
    with connector_db:
        for t, resolution in ((old, "15min"), (old, "1h"), (recent, "15min")):
            connector_db.execute(
                "INSERT INTO intervals VALUES ('sensor.home_power', ?, ?, 'consumption', 'power', 1, 1, NULL)",
                (resolution, t.isoformat()),
            )
    assert apply_retention(connector_db, NOW) == 2
    kept = connector_db.execute("SELECT resolution, start FROM intervals ORDER BY start").fetchall()
    assert [r["resolution"] for r in kept] == ["1h", "15min"]  # hourly kept forever


def test_readings_still_to_be_rebuilt_survive_the_retention(connector_db):
    # HOUSE-158: a year of CSV is rebuilt two weeks at a time; removed before, months of history were lost
    config = load_config(EXAMPLE)
    old = NOW - timedelta(days=200)
    ingest(connector_db, [Reading("sensor.home_power", old, 1, "W")], config, "ha_state")
    with connector_db:
        connector_db.execute(
            "INSERT INTO rebuilds (start, end, reason, requested_at) VALUES (?, ?, 'import 1', ?)",
            (old.isoformat(), NOW.isoformat(), NOW.isoformat()),
        )
    assert apply_retention(connector_db, NOW) == 0
    with connector_db:
        connector_db.execute("DELETE FROM rebuilds")
    assert apply_retention(connector_db, NOW) == 1  # once rebuilt, the raw readings go as usual


def test_huge_or_strange_files_are_refused(connector_db, tmp_path):
    config = load_config(EXAMPLE)
    big = tmp_path / "big.csv"
    with open(big, "wb") as f:
        f.truncate(MAX_FILE_BYTES + 1)
    mapping = CsvMapping("t", "UTC", {"p": "sensor.home_power"})
    with pytest.raises(ValueError, match="too large"):
        import_csv(connector_db, big, mapping, config)
    wide = tmp_path / "wide.csv"
    wide.write_text(",".join(f"c{i}" for i in range(500)) + "\n")
    with pytest.raises(ValueError, match="too many columns"):
        import_csv(connector_db, wide, mapping, config)
    assert display_name("../../etc/passwd") == "passwd"
    assert display_name("C:\\Users\\x\\curve.csv") == "curve.csv"
    assert display_name("a\x00b\nc.csv") == "abc.csv"
