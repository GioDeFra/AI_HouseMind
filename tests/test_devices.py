"""Devices with brand and model, the electric car, and past readings from CSV (HOUSE-87, D-31, D-35, D-44)."""

import io
import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import EXAMPLE
from test_csv_import import PORTAL
from test_setup import ask, draft, web_settings

from housemind.assistant.api import AssistantApi
from housemind.assistant.limits import Limits, LlmUnavailable
from housemind.assistant.schema import MIGRATIONS as ASSISTANT
from housemind.common.api import ApiError, Client
from housemind.common.config import ConfigError, DeviceKind, load_config
from housemind.common.devices import KINDS, within
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.api import ConnectorApi
from housemind.connector.csv_import import preview
from housemind.connector.csv_match import propose_mapping
from housemind.connector.job import Connector
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.web.server import Web

NOW = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)
LLM = {"LLM_API_URL": "https://llm.example/v1/chat/completions", "LLM_MODEL": "chat", "LLM_API_KEY": "key-123456"}


def test_the_electric_car_is_a_device_with_its_limits(home_raw, write_config):
    car = {"id": "car", "kind": "ev_charger", "brand": "Renault", "model": "Zoe", "max_kw": 7.4, "capacity_kwh": 52}
    home_raw["devices"].append({**car, "min_kw": 1.4})
    assert load_config(write_config(home_raw)).device("car").capacity_kwh == 52
    home_raw["devices"][-1] = {"id": "car", "kind": "ev_charger", "max_kw": 7.4}
    with pytest.raises(ConfigError, match="needs capacity_kwh"):
        load_config(write_config(home_raw))
    home_raw["devices"][-1] = {**car, "min_kw": 11}
    with pytest.raises(ConfigError, match="min_kw is above max_kw"):
        load_config(write_config(home_raw))


def test_every_kind_of_device_is_described_once():
    assert set(KINDS) == {str(k) for k in DeviceKind}
    assert within("battery", {"capacity_kwh": 13.5, "max_charge_kw": 500, "colour": 1, "max_discharge_kw": True}) == {
        "capacity_kwh": 13.5
    }


class FakeLlm:
    """An API compatible with OpenAI chat completions that records what it was sent."""

    def __init__(self, content=None, fail=False):
        self.content = content or json.dumps({"capacity_kwh": 13.5, "max_charge_kw": 5, "max_discharge_kw": 900})
        self.fail = fail
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(json.loads(request.data))
        if self.fail:
            raise OSError("network unreachable")
        body = {"choices": [{"message": {"content": f"```json\n{self.content}\n```"}}], "usage": {"total_tokens": 420}}
        return io.BytesIO(json.dumps(body).encode())


@pytest.fixture
def assistant_db(tmp_path):
    return open_store(tmp_path / "assistant.sqlite", ASSISTANT)


@pytest.mark.requirement("RNF-01")
def test_only_kind_brand_and_model_reach_the_llm(assistant_db):
    llm = FakeLlm()
    limits = Limits(LLM, opener=llm, clock=lambda: NOW)
    result = limits.propose(assistant_db, "battery", "Tesla", "Powerwall 2\n\x00")
    assert result["values"] == {"capacity_kwh": 13.5, "max_charge_kw": 5.0}
    assert result["dropped"] == ["max_discharge_kw"]  # 900 kW is no home battery: dropped, not stretched
    sent = json.dumps(llm.requests[0])
    assert "Tesla" in sent and "Powerwall 2" in sent and "\\u0000" not in sent
    for private in ("My home", "41.9", "sensor.", "Europe/Rome"):
        assert private not in sent
    spend = assistant_db.execute("SELECT * FROM llm_spend").fetchone()
    assert spend["month"] == "2026-11" and spend["requests"] == 1 and spend["tokens"] == 420


def test_without_network_or_key_the_values_are_typed_by_hand(assistant_db):
    with pytest.raises(LlmUnavailable, match="no LLM configured"):
        Limits({}).propose(assistant_db, "battery", "Tesla", "Powerwall")
    with pytest.raises(LlmUnavailable, match="did not answer"):
        Limits(LLM, opener=FakeLlm(fail=True)).propose(assistant_db, "battery", "Tesla", "Powerwall")
    with pytest.raises(LlmUnavailable, match="no JSON"):
        Limits(LLM, opener=FakeLlm(content="I do not know")).propose(assistant_db, "battery", "Tesla", "Powerwall")
    with pytest.raises(ValueError, match="brand and model"):
        Limits(LLM, opener=FakeLlm()).propose(assistant_db, "battery", " ", "Powerwall")


def test_the_assistant_api_says_when_to_type_the_values(tmp_path, assistant_db):
    settings = Settings.from_env({"HOUSEMIND_DATA": str(tmp_path)})
    server = AssistantApi(settings, Limits({})).build("k" * 32).serve(0, host="127.0.0.1")
    client = Client(f"http://127.0.0.1:{server.server_port}", "k" * 32)
    try:
        with pytest.raises(ApiError) as refused:
            client.post("/limits", {"kind": "heat_pump", "brand": "Daikin", "model": "Altherma 3"})
        assert refused.value.status == 503 and "by hand" in str(refused.value)
        assert client.get("/spend") == {"months": []}
    finally:
        server.shutdown()


class FakeAssistant:
    def __init__(self):
        self.sent = []

    def post(self, path, body):
        self.sent.append((path, body))
        return {"kind": body["kind"], "brand": body["brand"], "model": body["model"], "values": {}, "dropped": []}


def test_proposed_limits_wait_for_the_user(tmp_path):
    assistant = FakeAssistant()
    server = Web(web_settings(tmp_path, WEB_DEV_ADMIN="1"), clients={"assistant": assistant}).serve(0, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}"
    battery = {"id": "battery", "kind": "battery", "brand": "Tesla", "model": "Powerwall", "capacity_kwh": 13.5}
    try:
        request = {**battery, "home": "My home", "latitude": 41.9}
        assert ask(url, "/api/devices/limits", body=request, method="POST")[0] == 200
        assert assistant.sent == [("/limits", {"kind": "battery", "brand": "Tesla", "model": "Powerwall"})]
        status, result = ask(url, "/api/setup/check", body=draft(devices=[{**battery, "unconfirmed": True}]))
        assert any("confirm the values proposed" in e for e in result["errors"])
        status, result = ask(url, "/api/setup/check", body=draft(devices=[{**battery, "unconfirmed": False}]))
        assert result["errors"] == []
        assert battery in result["home"]["devices"]  # the page's own flags never reach the home file
    finally:
        server.shutdown()


# --- past readings from CSV ------------------------------------------------------------------------------------


def test_the_columns_of_a_portal_export_are_matched(tmp_path):
    path = tmp_path / "curva.csv"
    path.write_text(PORTAL, encoding="utf-8")
    mapping = propose_mapping(preview(path), load_config(EXAMPLE))
    assert mapping["time_column"] == "Data e ora"
    assert mapping["time_format"] == "%d/%m/%Y %H:%M"
    assert mapping["decimal"] == "," and mapping["delimiter"] == ";"
    assert mapping["timezone"] == "Europe/Rome"
    assert mapping["columns"] == {"Consumo (kW)": "sensor.home_power"}
    assert mapping["units"] == {"Consumo (kW)": "kW"}


def test_an_inverter_export_with_several_meters():
    shown = {
        "delimiter": ",",
        "header": ["timestamp", "Grid import [kWh]", "Grid export [kWh]", "PV yield [kWh]"],
        "rows": [["2026-03-01T00:00:00+01:00", "100.0", "50.0", "10.0"]],
    }
    mapping = propose_mapping(shown, load_config(EXAMPLE))
    assert mapping["time_format"] is None and mapping["decimal"] == "."
    assert mapping["columns"] == {
        "Grid import [kWh]": "sensor.grid_import_energy",
        "Grid export [kWh]": "sensor.grid_export_energy",
        "PV yield [kWh]": "sensor.inverter_energy",
    }


@pytest.fixture
def connector_api(tmp_path):
    settings = Settings.from_env({"HOUSEMIND_DATA": str(tmp_path), "HOUSE_CONFIG": str(EXAMPLE)})
    open_store(settings.database("connector"), CONNECTOR).close()
    api = ConnectorApi(settings, load_config(EXAMPLE), home_assistant=None, clock=lambda: NOW)
    server = api.build("k" * 32).serve(0, host="127.0.0.1")
    yield settings, Client(f"http://127.0.0.1:{server.server_port}", "k" * 32)
    server.shutdown()


@pytest.mark.requirement("RF-04")
def test_a_csv_history_is_loaded_and_can_be_taken_away(connector_api):
    settings, client = connector_api
    shown = client.call("POST", "/csv/upload", raw=PORTAL.encode(), content_type="text/csv")
    assert shown["preview"]["header"][0] == "Data e ora" and shown["mapping"]["columns"]
    with pytest.raises(ApiError, match="unknown upload"):
        client.post("/csv/import", {"upload": "../../etc/passwd", "mapping": shown["mapping"]})
    result = client.post("/csv/import", {"upload": shown["upload"], "mapping": shown["mapping"], "name": "curva.csv"})
    assert result["accepted"] == 5 and result["rejected"] == 1
    assert result["from"] == "2025-10-25T23:45:00+00:00"
    assert not list((settings.data_dir / "uploads").iterdir())  # the uploaded file goes once imported
    imports = client.get("/imports")["imports"]
    assert [(i["name"], i["accepted"]) for i in imports] == [("curva.csv", 5)]

    db = open_store(settings.database("connector"), CONNECTOR)
    assert [r["reason"] for r in db.execute("SELECT reason FROM rebuilds")] == ["import 1"]

    class FakeService:
        name = "connector"
        config = load_config(EXAMPLE)

        def __init__(self):
            self.db, self.sent = db, []
            self.bus = self

        def publish(self, topic, event, retain=False):
            self.sent.append((topic, event))

    service = FakeService()
    Connector(settings, clock=lambda: NOW).rebuilds(service, NOW)
    assert db.execute("SELECT COUNT(*) FROM rebuilds").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM intervals WHERE sensor = 'sensor.home_power'").fetchone()[0] > 0
    assert any(event.quantity == "consumption" for _, event in service.sent)

    assert client.delete(f"/imports/{result['import']}") == {"removed": 5}
    assert client.get("/imports")["imports"] == []
    assert db.execute("SELECT COUNT(*) FROM rebuilds").fetchone()[0] == 1  # the period is rebuilt without it
    # and the pages say it is on its way, and how long (HOUSE-158)
    assert client.get("/taking-in") == {"taking_in": {"days_left": 1, "minutes_left": 5, "percent": 0}}


def test_before_the_setup_there_is_nothing_to_import(tmp_path):
    settings = Settings.from_env({"HOUSEMIND_DATA": str(tmp_path)})
    api = ConnectorApi(settings, None, home_assistant=None)
    server = api.build("k" * 32).serve(0, host="127.0.0.1")
    try:
        with pytest.raises(ApiError) as refused:
            Client(f"http://127.0.0.1:{server.server_port}", "k" * 32).call(
                "POST", "/csv/upload", raw=b"a,b\n", content_type="text/csv"
            )
        assert refused.value.status == 409
    finally:
        server.shutdown()


def test_a_long_rebuild_goes_on_two_weeks_at_a_time(tmp_path):
    # HOUSE-147: a year imported from a CSV file is rebuilt in parts, so the pages are not kept waiting
    from housemind.connector.job import REBUILD_PART

    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    start = NOW - timedelta(days=60)
    with db:
        db.execute(
            "INSERT INTO rebuilds (start, end, reason, requested_at) VALUES (?, ?, 'import 1', ?)",
            (start.isoformat(), (NOW - timedelta(days=1)).isoformat(), NOW.isoformat()),
        )

    class FakeService:
        name = "connector"
        config = load_config(EXAMPLE)

        def __init__(self):
            self.db = db
            self.bus = self

        def publish(self, topic, event, retain=False):
            pass

    service, connector = FakeService(), Connector(Settings.from_env({}), clock=lambda: NOW)
    connector.rebuilds(service, NOW, budget_s=0)  # one part a run when the time is up
    (left,) = db.execute("SELECT start FROM rebuilds").fetchall()
    assert datetime.fromisoformat(left[0]) > start + REBUILD_PART - timedelta(minutes=1)  # it goes on from there
    runs = 1
    while db.execute("SELECT COUNT(*) FROM rebuilds").fetchone()[0]:
        connector.rebuilds(service, NOW, budget_s=0)
        runs += 1
    assert runs == 5  # 59 days in parts of 14


def test_the_question_to_the_llm_says_what_the_device_is_and_what_each_value_means():
    # HOUSE-158: a bare "ev_charger" with the name of a car left the model unsure, and it answered null
    from housemind.assistant.limits import MEANS, WHAT, prompt
    from housemind.common.devices import KINDS

    for kind in ("battery", "heat_pump", "water_heater", "shiftable_cycle", "dehumidifier", "ev_charger"):
        assert kind in WHAT and all((kind, field) in MEANS for field in KINDS[kind]["fields"])
    car = prompt("ev_charger", "Volkswagen", "ID.3")
    assert "electric car" in car and "on-board charger" in car and "usable capacity" in car
    assert "Do not guess" not in car and '"capacity_kwh" (kWh)' in car


def test_a_new_kind_of_device_gets_a_clear_question_without_new_words(monkeypatch):
    # HOUSE-158: a kind added later is told from its label and the units of its fields
    from housemind.assistant import limits

    heater = {"label": "Pool heater", "fields": {"max_kw": ("kW", 0.5, 20, False), "run_h": ("h", 0.5, 12, False)}}
    monkeypatch.setitem(limits.KINDS, "pool_heater", heater)
    text = limits.prompt("pool_heater", "Acme", "P1")
    assert "pool heater" in text and '"max_kw" (kW): max, electrical power' in text
    assert '"run_h" (h): run, duration in hours' in text
