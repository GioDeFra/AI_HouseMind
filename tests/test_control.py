"""Control page for the administrator (HOUSE-89, D-36, D-38, D-40, D-51)."""

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import yaml
from conftest import EXAMPLE
from test_rules import RetainBus
from test_setup import FakeConnector, ask, web_settings

from housemind.common.api import ApiError, Client
from housemind.common.config import load_config
from housemind.common.events import ForecastsUpdated, Health
from housemind.common.settings import Settings
from housemind.common.store import migrate, open_store
from housemind.common.times import utc_text
from housemind.connector.api import ConnectorApi
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.forecaster.schema import MIGRATIONS as FORECASTER
from housemind.forecaster.status_api import StatusApi
from housemind.planner.api import PlannerApi
from housemind.planner.modes import all_to_advice, missing_for_automatic, modes, set_mode, would_have_sent
from housemind.planner.schema import MIGRATIONS as PLANNER
from housemind import __version__
from housemind.web.server import Web

NOW = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)
KEY = "k" * 32


@pytest.fixture
def config():
    return load_config(EXAMPLE)


@pytest.fixture
def planner_db(tmp_path):
    return open_store(tmp_path / "planner.sqlite", PLANNER)


def plans(db, days):
    """A plan every hour for ``days`` days, with the battery's steps."""
    with db:
        for h in range(days * 24):
            at = NOW - timedelta(days=days) + timedelta(hours=h)
            plan_id = db.execute(
                "INSERT INTO plans (computed_at, reason, estimated_cost_eur) VALUES (?, 'hourly', 1.0)", (utc_text(at),)
            ).lastrowid
            db.execute(
                "INSERT INTO plan_steps (plan_id, ts, device, action, value) VALUES (?, ?, 'battery', 'charge', 1.5)",
                (plan_id, utc_text(at)),
            )


def test_every_device_starts_in_advice(planner_db, config):
    assert {d: row["mode"] for d, row in modes(planner_db, config).items()} == {
        "heat_pump": "advice",
        "washing_machine": "advice",
        "dishwasher": "advice",
        "battery": "advice",
    }


@pytest.mark.requirement("RNF-07")
def test_automatic_comes_only_after_the_conditions_and_a_trial(planner_db, config):
    battery = config.device("battery")
    missing = missing_for_automatic(planner_db, battery, False, NOW)
    assert missing == [
        "no control entity",
        "fewer than 7 days of plans for the home",
        "no trained model in use",
    ]
    with pytest.raises(ValueError, match="stays in advice"):
        set_mode(planner_db, config, "battery", "trial", "Gio", True, NOW)

    commanded = config.model_copy(
        update={"devices": [d.model_copy(update={"control": "number.battery_power"}) for d in config.devices]}
    )
    plans(planner_db, 8)
    washer = commanded.device("washing_machine")
    assert missing_for_automatic(planner_db, commanded.device("heat_pump"), True, NOW) == [
        "no power sensor of its own",  # without its own meter it stays in advice (D-42)
        "the model of the device is not ready yet",  # nor without its model (HOUSE-118, D-69)
    ]
    assert missing_for_automatic(planner_db, washer, True, NOW) == ["the model of the device is not ready yet"]
    with planner_db:
        planner_db.execute(
            """INSERT INTO device_models (device, model) VALUES ('washing_machine', '{"ready": true}')"""
        )
    assert missing_for_automatic(planner_db, washer, True, NOW) == []
    row = set_mode(planner_db, commanded, "battery", "trial", "Gio", True, NOW)
    assert row["mode"] == "trial" and row["trial_started_at"] == utc_text(NOW) and row["changed_by"] == "Gio"
    with pytest.raises(ValueError, match="24-hour trial"):
        set_mode(planner_db, commanded, "battery", "automatic", "Gio", True, NOW + timedelta(hours=23))
    assert (
        set_mode(planner_db, commanded, "battery", "automatic", "Gio", True, NOW + timedelta(hours=24))["mode"]
        == "automatic"
    )
    with pytest.raises(ValueError, match="24-hour trial"):
        set_mode(planner_db, commanded, "washing_machine", "automatic", "Gio", True, NOW)  # never without a trial

    paused = set_mode(planner_db, commanded, "dishwasher", "paused", "Gio", False, NOW)
    assert paused["paused_until"] == utc_text(NOW + timedelta(hours=2))
    back = all_to_advice(planner_db, commanded, "Gio", NOW)
    assert {row["mode"] for row in back.values()} == {"advice"}
    with pytest.raises(ValueError):
        set_mode(planner_db, config, "oven", "advice", "Gio", False, NOW)


def test_the_trial_shows_what_would_have_been_sent(planner_db, config):
    plans(planner_db, 2)
    shown = would_have_sent(planner_db, config.device("battery"), utc_text(NOW - timedelta(hours=24)))
    assert len(shown) == 24 and shown[0]["action"] == "charge"
    assert would_have_sent(planner_db, config.device("heat_pump"), utc_text(NOW)) == []


def test_old_modes_survive_the_new_schema(tmp_path):
    db = open_store(tmp_path / "planner.sqlite", PLANNER[:1])
    with db:
        db.execute("INSERT INTO device_modes (device, mode) VALUES ('battery', 'manual')")
    migrate(db, PLANNER)
    assert db.execute("SELECT mode FROM device_modes WHERE device = 'battery'").fetchone()[0] == "manual"


def test_the_planner_api_changes_modes(tmp_path, planner_db, config):
    settings = SimpleNamespace(database=lambda name: tmp_path / f"{name}.sqlite")
    planner = SimpleNamespace(forecasts={"consumption": SimpleNamespace(method="model-v2")})
    server = PlannerApi(settings, config, planner, clock=lambda: NOW).build(KEY).serve(0, host="127.0.0.1")
    client = Client(f"http://127.0.0.1:{server.server_port}", KEY)
    try:
        shown = client.get("/modes")
        assert shown["model_in_use"] is True and len(shown["devices"]) == 4
        assert client.put("/modes/battery", {"mode": "paused", "user": "Gio"})["mode"] == "paused"
        with pytest.raises(ApiError) as refused:
            client.put("/modes/battery", {"mode": "trial", "user": "Gio"})
        assert refused.value.status == 400 and "advice" in str(refused.value)
        assert {d["mode"] for d in client.post("/modes/advice", {"user": "Gio"})["devices"].values()} == {"advice"}
    finally:
        server.shutdown()


def test_the_forecaster_says_what_is_in_use_and_what_waits(tmp_path):
    db = open_store(tmp_path / "forecaster.sqlite", FORECASTER)
    with db:
        db.execute(
            "INSERT INTO training_requests (quantity, reason, created_at) VALUES ('consumption', 'level x3', ?)",
            (utc_text(NOW),),
        )
        db.execute(
            "INSERT INTO evaluations VALUES ('2026-11-25', 'consumption', 'baseline', 0.12, 0.3, 0.8, 24)",
        )
    settings = SimpleNamespace(database=lambda name: tmp_path / f"{name}.sqlite")
    server = StatusApi(settings, ["consumption", "pv"]).build(KEY).serve(0, host="127.0.0.1")
    try:
        status = Client(f"http://127.0.0.1:{server.server_port}", KEY).get("/status")
    finally:
        server.shutdown()
    consumption = status["quantities"][0]
    assert consumption["in_use"] == "baseline" and consumption["champion"] is None
    assert consumption["evaluations"][0]["pinball"] == 0.12
    assert [p["reason"] for p in status["pending"]] == ["level x3"]


# --- the connector: quality, annotations, export, deletion -----------------------------------------------------


@pytest.fixture
def connector(tmp_path, config):
    settings = Settings.from_env({"HOUSEMIND_DATA": str(tmp_path), "HOUSE_CONFIG": str(EXAMPLE)})
    db = open_store(settings.database("connector"), CONNECTOR)
    since = NOW - timedelta(days=7)
    with db:
        for h in range(7 * 24):
            start = utc_text(since + timedelta(hours=h))
            gap = 50 <= h < 60  # ten hours missing
            refused = h == 100
            db.execute(
                "INSERT INTO intervals (sensor, resolution, start, role, kind, value, coverage, invalidated_by)"
                " VALUES ('sensor.home_power', '1h', ?, 'consumption', 'power', ?, ?, ?)",
                (start, None if gap or refused else 0.5, 0.0 if gap else 1.0, "Q3" if refused else None),
            )
        db.execute(
            "INSERT INTO readings (sensor, ts, value, unit, source) VALUES ('sensor.home_power', ?, 1, 'W', 'dataset')",
            (utc_text(NOW - timedelta(hours=1)),),
        )
        db.execute(
            "INSERT INTO readings (sensor, ts, value, unit, source) VALUES ('=cmd|calc', ?, 1, 'W', 'dataset')",
            (utc_text(NOW),),
        )
    server = (
        ConnectorApi(settings, config, home_assistant=None, clock=lambda: NOW).build(KEY).serve(0, host="127.0.0.1")
    )
    yield db, Client(f"http://127.0.0.1:{server.server_port}", KEY)
    server.shutdown()


def test_quality_of_each_sensor(connector):
    _, client = connector
    sensors = {s["sensor"]: s for s in client.get("/quality")["sensors"]}
    home = sensors["sensor.home_power"]
    assert home["coverage"] == pytest.approx((168 - 11) / 168, abs=0.001)  # ten hours missing, one refused
    assert home["longest_gap_h"] == 10 and home["refused"] == {"Q3": 1}
    assert home["newest"] == utc_text(NOW - timedelta(hours=1)) and len(home["days"]) == 7
    assert sensors["sensor.grid_import_energy"]["coverage"] == 0  # declared, nothing arrived


@pytest.mark.requirement("RF-01")
def test_annotations_show_their_effect_and_can_be_undone(connector):
    db, client = connector
    midnight = NOW.replace(hour=0)
    period = {"start": utc_text(midnight - timedelta(days=3)), "end": utc_text(midnight - timedelta(days=1))}
    effect = client.post("/annotations/effect", period)
    assert effect["training_days_after"] == effect["training_days"] - 2
    with pytest.raises(ApiError, match="kind must be"):
        client.post("/annotations", {**period, "kind": "holiday"})
    with pytest.raises(ApiError, match="time zone"):
        client.post("/annotations", {"start": "2026-11-20T00:00", "end": "2026-11-21T00:00", "kind": "away"})
    added = client.post("/annotations", {**period, "kind": "fault", "sensor": "sensor.home_power", "note": "pinza"})
    assert [a["note"] for a in client.get("/annotations")["annotations"]] == ["pinza"]
    assert client.get("/quality")["sensors"][0]["faults"] == 1
    assert client.delete(f"/annotations/{added['annotation']}") == {"removed": True}
    with pytest.raises(ApiError) as missing:
        client.delete(f"/annotations/{added['annotation']}")
    assert missing.value.status == 404
    assert db.execute("SELECT COUNT(*) FROM rebuilds").fetchone()[0] == 2  # both changes rebuild their period


@pytest.mark.requirement("RF-01")
def test_the_user_takes_the_data_away_and_deletes_them(connector):
    db, client = connector
    export = client.get("/export")
    text = export.data.decode()
    assert text.startswith("table,sensor,time") and "'=cmd|calc" in text  # a formula is never run by a spreadsheet
    with pytest.raises(ApiError, match="DELETE"):
        client.post("/delete-everything", {"confirm": "yes"})
    assert client.post("/delete-everything", {"confirm": "DELETE"})["removed"] > 168
    assert db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


# --- the page -----------------------------------------------------------------------------------------------------


class Services(FakeConnector):
    """Planner, forecaster and assistant behind one fake; the assistant does not answer."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def get(self, path):
        if path == "/modes":
            return {"devices": [], "commands": [], "model_in_use": False}
        if path == "/status":
            return {"baseline": "baseline", "quantities": [], "pending": []}
        if path in ("/quality", "/annotations", "/imports", "/export"):
            return {"path": path}
        if path == "/spend":
            raise ApiError(503, "assistant down")
        return super().get(path)

    def put(self, path, body):
        self.sent.append(("PUT", path, body))
        return {"mode": body["mode"]}

    def post(self, path, body=None):
        self.sent.append(("POST", path, body))
        return {"ok": True}

    def delete(self, path):
        self.sent.append(("DELETE", path, None))
        return {"removed": True}


@pytest.fixture
def page(tmp_path):
    services, bus = Services(), RetainBus()
    clients = {name: services for name in ("connector", "planner", "forecaster", "assistant")}
    web = Web(web_settings(tmp_path), clients=clients, bus=bus, now=lambda: NOW)
    server = web.serve(0, host="127.0.0.1")
    yield f"http://127.0.0.1:{server.server_port}", web, services, bus
    server.shutdown()


@pytest.mark.requirement("RF-14")
def test_only_administrators_see_the_control_page(page):
    url, web, services, bus = page
    assert ask(url, "/api/control", user="u2")[0] == 403
    status, html = ask(url, "/admin.html", user="u2")
    assert status == 200 and b"control" in html
    web.on_health(None, Health(source="planner", status="ok", sent_at=NOW - timedelta(seconds=30)))
    web.on_health(None, Health(source="forecaster", status="error", error="no data", sent_at=NOW))
    status, control = ask(url, "/api/control", user="u1")
    assert status == 200
    assert control["services"]["planner"] == {"status": "ok", "seconds_ago": 30, "error": None, "activity": None}
    assert control["services"]["forecaster"]["error"] == "no data"
    assert control["services"]["connector"]["status"] == "unknown"
    assert control["llm"] == {"error": "assistant down"}  # one service down leaves only its part empty
    assert control["modes"]["model_in_use"] is False


def test_the_administrator_acts_from_the_page(page):
    url, _, services, bus = page
    assert ask(url, "/api/modes/battery", user="u1", body={"mode": "trial"}, method="PUT")[0] == 200
    assert services.sent[-1] == ("PUT", "/modes/battery", {"mode": "trial", "user": "Gio"})
    assert ask(url, "/api/modes/advice", user="u1", body={}, method="POST")[0] == 200
    assert services.sent[-1] == ("POST", "/modes/advice", {"user": "Gio"})
    assert ask(url, "/api/training/consumption", user="u1", body={"approve": True}, method="POST")[0] == 200
    topic, event, retain = bus.sent[-1]
    assert topic == "housemind/training/decision" and event.approve and event.quantity == "consumption"
    assert ask(url, "/api/training/weather", user="u1", body={"approve": True}, method="POST")[0] == 400
    ask(url, "/api/delete-everything", user="u1", body={"confirm": "DELETE"}, method="POST")
    assert services.sent[-1] == ("POST", "/delete-everything", {"confirm": "DELETE"})
    ask(url, "/api/annotations/3", user="u1", method="DELETE")
    assert services.sent[-1] == ("DELETE", "/annotations/3", None)


def test_health_events_are_read_as_events():
    event = Health.from_json(json.dumps({"source": "planner", "status": "ok", "sent_at": NOW.isoformat()}))
    assert event.source == "planner"
    assert ForecastsUpdated  # the control page shows the same forecasts the planner receives


def test_the_page_guides_the_pairing_of_a_pc_and_the_dashboard_suggests_one(tmp_path):
    class Forecaster:
        def __init__(self, studies):
            self.studies = studies

        def get(self, path):
            return {"studies": self.studies}

    old = {"pcs": [], "due": [{"quantity": "consumption", "requested_at": (NOW - timedelta(days=30)).isoformat()}]}
    web = Web(web_settings(tmp_path), clients={"forecaster": Forecaster(old)}, now=lambda: NOW)
    shown = web.trainer_view()
    assert shown == {
        "enabled": False,
        "port": 8765,
        "set_up": False,
        "image": f"ghcr.io/giodefra/housemind-trainer:{__version__}",
        "addon_config": None,
    }
    assert web.no_pc_for_long()  # a month waiting (more than a week, HOUSE-147) and no PC
    web.clients["forecaster"] = Forecaster({**old, "pcs": [{"name": "studio"}]})
    assert not web.no_pc_for_long()
    recent = {"pcs": [], "due": [{"quantity": "consumption", "requested_at": NOW.isoformat()}]}
    web.clients["forecaster"] = Forecaster(recent)
    assert not web.no_pc_for_long()


def test_the_pc_gets_one_file_and_one_command(tmp_path):
    # HOUSE-142: the control page writes the compose file of the PC, with or without the history of the home
    web = Web(web_settings(tmp_path), clients={})
    body = {"server": "http://192.168.1.20:8765", "code": "123456", "zone": "Europe/Rome"}
    plain = yaml.safe_load(web.pc_file(SimpleNamespace(body=body))["yaml"])
    assert list(plain["services"]) == ["trainer"] and "configs" not in plain
    trainer = plain["services"]["trainer"]
    assert trainer["image"] == f"ghcr.io/giodefra/housemind-trainer:{__version__}" and "build" not in trainer
    assert trainer["environment"]["HOUSEMIND_CODE"] == "123456" and trainer["environment"]["TZ"] == "Europe/Rome"
    assert "HOUSEMIND_METRICS_PORT" not in trainer["environment"] and trainer["read_only"] is True
    text = web.pc_file(SimpleNamespace(body={**body, "history": True}))["yaml"]
    found = yaml.safe_load(text)
    assert list(found["services"]) == ["trainer", "prometheus", "grafana"]
    assert all(not v.startswith("./") for s in found["services"].values() for v in s.get("volumes", []))
    assert all(
        p.startswith("127.0.0.1:") for name in ("prometheus", "grafana") for p in found["services"][name]["ports"]
    )
    # the settings are inside the file, and the $ of the alerts survive compose's variables
    assert "/metrics/forecaster" in found["configs"]["prometheus-pc_yml"]["content"]
    # the only variable left to compose is the processors, set by the starter (HOUSE-160)
    left = text.replace("$${", "").replace("${HOUSEMIND_CPUS:-2}", "")
    assert "$$labels.job" in found["configs"]["alerts_yml"]["content"] and "${" not in left
    for wrong in ({"server": "http://x:8765; rm -rf /"}, {"code": "12"}, {"zone": "Europe/Rome\nevil: 1"}):
        with pytest.raises(ApiError) as refused:
            web.pc_file(SimpleNamespace(body={**body, **wrong}))
        assert refused.value.status == 400


@pytest.mark.skipif(not shutil.which("docker"), reason="docker compose checks the file")
def test_docker_compose_accepts_the_file_of_the_pc(tmp_path):
    web = Web(web_settings(tmp_path), clients={})
    body = {"server": "http://192.168.1.20:8765", "code": "123456", "zone": "Europe/Rome", "history": True}
    path = tmp_path / "housemind-pc.yaml"
    path.write_text(web.pc_file(SimpleNamespace(body=body))["yaml"])
    command = [shutil.which("docker"), "compose", "-f", str(path), "config", "-q"]
    checked = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603 - our own file
    assert checked.returncode == 0, checked.stderr


def test_the_control_page_shows_the_contract_and_the_rules(tmp_path):
    # HOUSE-147: both are changed from the control page, which shows them as they are
    class Planner:
        def get(self, path):
            return {"profile": "balanced", "comfort_level": "balanced", "rules": [{"type": "battery_reserve"}]}

    setup_home = tmp_path / "home.yaml"
    from test_setup import draft

    from housemind.web import setup

    setup.write_home(setup_home, setup.check(draft())["home"])
    web = Web(web_settings(tmp_path), clients={"planner": Planner()}, now=lambda: NOW)
    shown = web.control(None)
    assert shown["contract"]["type"] == "time_bands" and shown["currency"] == "EUR"
    assert shown["rules"]["profile"] == "balanced"


def test_the_control_page_says_what_each_part_is_doing(tmp_path):
    # HOUSE-149: the health of each service carries its activity, in plain words
    web = Web(web_settings(tmp_path), clients={}, now=lambda: NOW)
    web.on_health(
        None, Health(source="forecaster", status="ok", activity="Forecasting every hour with the model of pv")
    )
    shown = web.control(None)["services"]["forecaster"]
    assert shown["activity"] == "Forecasting every hour with the model of pv"


def test_the_control_page_lists_the_people_and_what_each_one_sees(tmp_path):
    # HOUSE-152: the people of Home Assistant with the role Home Assistant gives them, administrators first
    web = Web(web_settings(tmp_path), clients={"connector": FakeConnector()}, now=lambda: NOW)
    assert web.people() == {"people": [{"name": "Gio", "is_admin": True}, {"name": "–", "is_admin": False}]}
    assert "error" in Web(web_settings(tmp_path), clients={}, now=lambda: NOW).people()  # the connector is off


def test_the_weather_can_be_left_out_of_the_forecasts(tmp_path):
    # HOUSE-157: for a history whose weather is of another year; the PC is told and its study reads none either
    from test_setup import draft

    from housemind.forecaster.data import Home
    from housemind.forecaster.trainer_api import data_payload
    from housemind.web import setup

    setup_home = tmp_path / "home.yaml"
    setup.write_home(setup_home, setup.check(draft())["home"])
    web = Web(web_settings(tmp_path), clients={}, now=lambda: NOW)
    assert web.control(None)["use_weather"] is True
    user = {"name": "Gio", "is_admin": True}
    assert web.change_weather(SimpleNamespace(body={"on": False}, user=user)) == {"use_weather": False}
    home = Home.of(load_config(setup_home))
    assert not home.weather and "weather" not in home.sources() and "irradiance" not in home.sources()
    db = open_store(tmp_path / "forecaster.sqlite", FORECASTER)
    payload = data_payload(db, home, "consumption", "24h", NOW)
    assert payload["weather"] == [] and payload["use_weather"] is False


def test_the_file_of_a_pc_gets_an_address_of_the_home_server_tailscale_first():
    # HOUSE-157: "homeassistant" is often not found inside Docker; Home Assistant tells the addresses
    from housemind.connector.setup import addresses

    class Network:
        def call(self, kind, **payload):
            assert kind == "network"
            ipv4 = ["127.0.0.1", "172.30.32.1", "192.168.11.197", "100.113.252.35", "169.254.1.1"]
            return {"adapters": [{"name": f"if{i}", "ipv4": [{"address": a}]} for i, a in enumerate(ipv4)]}

    class Refused:
        def call(self, kind, **payload):
            raise PermissionError(kind)

    assert addresses(Network()) == ["100.113.252.35", "192.168.11.197"]
    assert addresses(Refused()) == []
