"""Setup of home, contract and sensors from a page (HOUSE-86, D-32, D-33, D-34)."""

import json
import re
from datetime import timedelta
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from conftest import EXAMPLE, ROOT
from test_probe import NOW, FakeHomeAssistant, ms

from housemind.common.api import Api, ApiError, Client
from housemind.common.config import Kind, load_config
from housemind.common.holidays import FIXED
from housemind.common.service import Service
from housemind.common.settings import Settings
from housemind.connector.probe import Candidate
from housemind.connector.setup import SetupReads, home_assistant_view, propose, users
from housemind.web import setup
from housemind.web.schema import MIGRATIONS
from housemind.web.server import Web


class SetupHomeAssistant(FakeHomeAssistant):
    """The probe's home, with rooms, users and the last 24 hours."""

    def call(self, kind, **payload):
        if kind == "config/area_registry/list":
            return [{"area_id": "laundry", "name": "Lavanderia"}, {"area_id": "living", "name": "Soggiorno"}]
        if kind == "config/device_registry/list":
            return [{"id": "d1", "area_id": "laundry"}]
        if kind == "config/entity_registry/list":
            return [{"entity_id": "sensor.washer_power", "device_id": "d1"}]
        if kind == "config/auth/list":
            return [
                {"id": "u1", "name": "Gio", "group_ids": ["system-admin"]},
                {"id": "u2", "name": "Ospite", "group_ids": ["system-users"]},
                {"id": "u3", "name": "Supervisor", "group_ids": ["system-admin"], "system_generated": True},
            ]
        if kind == "recorder/statistics_during_period" and payload["period"] == "hour":
            self.sent.append(kind)
            hours = [NOW - timedelta(hours=24 - h) for h in range(25)]
            rows = {}
            for e in payload["statistic_ids"]:
                if e == "sensor.washer_power":
                    rows[e] = [{"start": ms(t), "mean": 500.0} for t in hours]
                else:
                    rows[e] = [{"start": ms(t), "sum": 2.0 * k} for k, t in enumerate(hours)]
            return rows
        return super().call(kind, **payload)


def test_the_boxes_start_from_the_energy_panel_and_the_names():
    ha = SetupHomeAssistant()
    view = home_assistant_view(ha, NOW)
    boxes = view["boxes"]
    assert boxes["grid_import"] == ["sensor.grid_import"]
    assert boxes["grid_export"] == ["sensor.grid_export"]
    assert boxes["pv"] == ["sensor.solar_energy"]
    assert boxes["shiftable_cycle"] == ["sensor.washer_power"]  # "washer" in its name
    assert boxes["non_controllable"] == []  # the panel's only device went to its box
    assert boxes["consumption"] == []  # nothing measures it: the setup derives it from the balance
    washer = next(s for s in view["sensors"] if s["entity"] == "sensor.washer_power")
    assert washer["room"] == "Lavanderia" and washer["mean_last_day"] == pytest.approx(0.5)
    grid = next(s for s in view["sensors"] if s["entity"] == "sensor.grid_import")
    assert grid["mean_last_day"] == pytest.approx(2.0) and len(grid["last_day"]) == 24
    assert view["home"] == {
        "name": "Casa",
        "latitude": 47.66,
        "longitude": 9.18,
        "timezone": "Europe/Berlin",
        "holidays": "DE",
        "currency": "EUR",  # proposed from Home Assistant (HOUSE-145)
        "units": "metric",
    }
    # sensors with problems are never proposed
    assert not any("old_meter" in e or "broken" in e for entities in boxes.values() for e in entities)


@pytest.mark.requirement("RF-01")
def test_the_setup_only_reads_home_assistant():
    guarded = SetupReads(SetupHomeAssistant())
    with pytest.raises(PermissionError):
        guarded.call("call_service", domain="switch", service="turn_on")
    assert [u["id"] for u in users(guarded) if u["is_admin"]] == ["u1"]  # system users left out


def draft(**changes):
    sensors = {
        "sensor.grid_import": {"kind": "counter", "unit": "kWh", "mean_last_day": 1.0},
        "sensor.home_power": {"kind": "power", "unit": "W", "mean_last_day": 1.0},
        "sensor.washer_power": {"kind": "power", "unit": "W", "mean_last_day": 0.3},
        "sensor.boiler_power": {"kind": "power", "unit": "W", "mean_last_day": 0.9},
        "sensor.living_temperature": {"kind": "temperature", "unit": "°C"},
    }
    base = {
        "home": {"name": "Casa", "latitude": 45.0, "longitude": 9.0, "timezone": "Europe/Rome", "holidays": "IT"},
        "tariff": {**setup.EXAMPLE_TARIFF, "contracted_kw": 3.0},
        "boxes": {
            "grid_import": ["sensor.grid_import"],
            "consumption": ["sensor.home_power"],
            "shiftable_cycle": ["sensor.washer_power"],
            "environment": ["sensor.living_temperature"],
        },
        "sensors": sensors,
        "devices": [],
    }
    base.update(changes)
    return base


def drawn_map(*items):
    rooms = [{"id": "r1", "name": "Laundry", "x": 40, "y": 40, "w": 300, "h": 200}]
    return {"floors": [{"id": "f1", "name": "Ground floor", "rooms": rooms, "items": list(items)}]}


def test_the_map_gives_the_room_and_floor_of_each_device(tmp_path):
    # HOUSE-141: the map drawn in the setup goes into the home file; room and floor follow where the device is
    washer = {"id": "i1", "device": "washer", "x": 100, "y": 100}
    fridge = {"id": "i2", "thing": "fridge", "name": "Old fridge", "x": 600, "y": 400}
    result = setup.check(draft(map=drawn_map(washer, fridge)))
    assert result["errors"] == []
    (device,) = result["home"]["devices"]
    assert (device["room"], device["floor"]) == ("Laundry", "Ground floor")
    assert result["home"]["map"]["floors"][0]["items"] == [washer, fridge]
    path = tmp_path / "home.yaml"
    setup.write_home(path, result["home"])
    assert load_config(path).map.place_of("washer") == ("Laundry", "Ground floor")
    assert setup.current(path)["map"] == result["home"]["map"]  # the setup opens again on the same map
    # out of every room, the device keeps only its floor
    outside = setup.check(draft(map=drawn_map({**washer, "x": 600, "y": 400})))["home"]["devices"][0]
    assert "room" not in outside and outside["floor"] == "Ground floor"
    # a device removed from the home leaves the map with it
    gone = setup.check(draft(map=drawn_map({**washer, "device": "dryer"}, fridge)))
    assert gone["errors"] == [] and gone["home"]["map"]["floors"][0]["items"] == [fridge]


def test_a_wrong_map_is_never_written():
    washer = {"id": "i1", "device": "washer", "x": 100, "y": 100}
    for wrong in (
        drawn_map(washer, {**washer, "id": "i2"}),  # the same device twice
        drawn_map({**washer, "thing": "tv"}),  # a device and a thing at once
        drawn_map({"id": "i3", "thing": "sofa", "x": 10, "y": 10}),  # not a thing of the map
        {
            "floors": [
                {
                    **drawn_map()["floors"][0],
                    "rooms": [{"id": "r1", "name": "Big", "x": 900, "y": 0, "w": 300, "h": 100}],
                }
            ]
        },
        {
            "floors": [
                {**drawn_map()["floors"][0], "rooms": [{"id": "r1", "name": "<b>", "x": 0, "y": 0, "w": 100, "h": 100}]}
            ]
        },
        {"floors": []},
        # HOUSE-146: a room beyond the outline of its floor
        {"floors": [{**drawn_map()["floors"][0], "outline": {"x": 100, "y": 100, "w": 300, "h": 300}}]},
    ):
        assert setup.check(draft(map=wrong))["errors"], wrong
    # HOUSE-149: said in plain words
    unnamed = {
        "floors": [
            {**drawn_map()["floors"][0], "rooms": [{"id": "r1", "name": "", "x": 0, "y": 0, "w": 100, "h": 100}]}
        ]
    }
    assert setup.check(draft(map=unnamed))["errors"] == [
        "A room on the map has no name, or a name with < > &: give it one in the Map step."
    ]
    inside = {"floors": [{**drawn_map()["floors"][0], "outline": {"x": 20, "y": 20, "w": 1060, "h": 640}}]}
    assert setup.check(draft(map=inside))["errors"] == []


def test_without_a_map_the_room_typed_before_stays():
    # home files written before HOUSE-141 keep the room and floor typed for each device
    devices = [{**d, "room": "Laundry", "floor": "Ground floor"} for d in setup.check(draft())["home"]["devices"]]
    result = setup.check(draft(devices=devices))
    assert result["errors"] == [] and "map" not in result["home"]
    assert {(d["room"], d["floor"]) for d in result["home"]["devices"]} == {("Laundry", "Ground floor")}
    wrong = setup.check(draft(devices=[{**devices[0], "room": "<script>"}]))
    assert any("room" in e for e in wrong["errors"])


@pytest.mark.requirement("RF-04")
def test_a_draft_becomes_a_valid_home_file(tmp_path):
    result = setup.check(draft())
    assert result["errors"] == []
    home = result["home"]
    assert home["sensors"]["consumption"] == {"source": "sensor.home_power", "kind": "power", "unit": "W"}
    assert home["sensors"]["submeters"] == [{"source": "sensor.washer_power", "kind": "power", "unit": "W"}]
    assert home["sensors"]["indoor_temperature"]["source"] == "sensor.living_temperature"
    assert home["devices"] == [{"id": "washer", "kind": "shiftable_cycle", "power": "sensor.washer_power"}]
    assert any("cover 30%" in w for w in result["warnings"])

    path = tmp_path / "home.yaml"
    setup.write_home(path, home)
    config = load_config(path)
    assert config.devices[0].id == "washer" and config.tariff.contracted_kw == 3.0
    assert setup.current(path)["sensors"]["consumption"]["source"] == "sensor.home_power"
    setup.write_home(path, {**home, "home": {**home["home"], "name": "Casa nuova"}})
    assert load_config(path).home.name == "Casa nuova"
    assert load_config(tmp_path / "home.yaml.previous").home.name == "Casa"  # the old one is kept


def test_without_a_meter_consumption_comes_from_the_balance_or_the_submeters():
    boxes = {"grid_import": ["sensor.grid_import"], "shiftable_cycle": ["sensor.washer_power"]}
    assert setup.check(draft(boxes=boxes))["home"]["sensors"]["consumption"] == {"from": "balance"}
    result = setup.check(draft(boxes={"shiftable_cycle": ["sensor.washer_power"]}))
    assert result["home"]["sensors"]["consumption"] == {"from": "submeters"}
    assert any("loads not measured" in w for w in result["warnings"])


@pytest.mark.requirement("RF-04")
def test_the_setup_does_not_close_without_the_minimum():
    no_consumption = setup.check(draft(boxes={"environment": ["sensor.living_temperature"]}))
    assert any("consumption of the home" in e for e in no_consumption["errors"])
    assert any("At least one device" in e for e in no_consumption["errors"])
    wrong_box = setup.check(draft(boxes={"consumption": ["sensor.living_temperature"]}))
    assert any("does not go in consumption" in e for e in wrong_box["errors"])
    twice = draft(boxes={"consumption": ["sensor.home_power"], "shiftable_cycle": ["sensor.home_power"]})
    assert any("one box per sensor" in e for e in setup.check(twice)["errors"])
    bad_unit = draft()
    bad_unit["sensors"]["sensor.home_power"] = {"kind": "power", "unit": "MJ"}
    assert any("unit" in e for e in setup.check(bad_unit)["errors"])


def test_double_counting_and_missing_export_are_warned():
    d = draft(
        boxes={"consumption": ["sensor.home_power"], "water_heater": ["sensor.boiler_power", "sensor.washer_power"]}
    )
    d["boxes"]["pv"] = ["sensor.grid_import"]
    result = setup.check(d)
    assert any("counted twice" in w for w in result["warnings"])
    assert any("grid export" in w for w in result["warnings"])
    assert [x["id"] for x in result["home"]["devices"]] == ["boiler", "washer"]


def test_an_invalid_file_is_never_written(tmp_path):
    path = tmp_path / "home.yaml"
    home = setup.check(draft())["home"]
    with pytest.raises(Exception, match="latitude"):
        setup.write_home(path, {**home, "home": {**home["home"], "latitude": 200}})
    assert not path.exists() and list(tmp_path.iterdir()) == []


# --- the pages, behind Ingress ---------------------------------------------------------------------------------


class FakeConnector:
    def __init__(self):
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        if path == "/users":
            return {"users": [{"id": "u1", "name": "Gio", "is_admin": True}, {"id": "u2", "is_admin": False}]}
        if path == "/setup/home-assistant":
            return home_assistant_view(SetupHomeAssistant(), NOW)
        if path == "/night":
            return {"on": False, "until": None, "by": None}
        if path == "/away":  # HOUSE-156
            return {"away": False, "by": None, "manual": False, "has_source": False}
        if path == "/live":  # HOUSE-150
            return {"consumption": 1.2, "pv": None, "devices": {}, "at": None}
        raise ApiError(404, path)

    def post(self, path, body):
        self.calls.append(path)
        if path == "/night":  # HOUSE-148
            return {
                "on": body["on"],
                "until": "2026-03-12T06:00:00+00:00" if body["on"] else None,
                "by": body.get("by"),
            }
        if path == "/away":  # HOUSE-156
            return {"away": body["on"], "by": body.get("by"), "manual": True, "has_source": False}
        raise ApiError(404, path)


def web_settings(tmp_path, **env):
    return Settings.from_env({"HOUSE_CONFIG": str(tmp_path / "home.yaml"), "INGRESS_PROXY": "127.0.0.1", **env})


@pytest.fixture
def web(tmp_path):
    connector = FakeConnector()
    server = Web(web_settings(tmp_path), clients={"connector": connector}).serve(0, host="127.0.0.1")
    yield f"http://127.0.0.1:{server.server_port}", connector
    server.shutdown()


def ask(url, path, user=None, body=None, method=None, content_type="application/json"):
    headers = {"X-Remote-User-Id": user} if user else {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = content_type
    request = Request(url + path, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=10) as response:
            payload = response.read()
            is_json = response.headers["Content-Type"].startswith("application/json")
            return response.status, json.loads(payload) if is_json else payload
    except HTTPError as e:
        return e.code, json.loads(e.read())


def test_only_administrators_through_ingress_reach_the_setup(web, tmp_path):
    url, connector = web
    assert ask(url, "/api/me")[0] == 403  # no user from Ingress
    status, me = ask(url, "/api/me", user="u2")
    assert status == 200 and me["user"]["is_admin"] is False and me["set_up"] is False
    assert ask(url, "/api/setup", user="u2")[0] == 403
    status, page = ask(url, "/", user="u2")
    assert status == 200 and b"HouseMind" in page  # the page itself, which then says what the user may do
    status, view = ask(url, "/api/setup", user="u1")
    assert status == 200 and view["current"] is None and view["ha"]["boxes"]["pv"] == ["sensor.solar_energy"]
    assert connector.calls.count("/users") == 1  # administrators are kept for a few minutes
    assert ask(url, "/api/setup/check", user="u1", body=draft(), content_type="text/plain")[0] == 415


def test_anyone_of_the_family_presses_the_night_button(web):
    # HOUSE-148: on the dashboard, for every user of Home Assistant, not only the administrators
    url, connector = web
    assert ask(url, "/api/night", user="u2") == (200, {"on": False, "until": None, "by": None})
    status, pressed = ask(url, "/api/night", user="u2", body={"on": True}, method="POST")
    assert status == 200 and pressed["on"] is True and "/night" in connector.calls
    assert ask(url, "/api/live", user="u2")[1]["consumption"] == 1.2  # the power now, for the scene (HOUSE-150)
    assert ask(url, "/api/setup", user="u2")[0] == 403  # the rest stays for the administrators
    status, away = ask(url, "/api/away", user="u2", body={"on": True}, method="POST")  # HOUSE-156
    assert status == 200 and away["away"] is True and away["manual"] is True and "/away" in connector.calls


def first_page(url, path, user):
    """Where the server sends a user who opens ``path``, without following it."""
    import http.client
    from urllib.parse import urlparse

    at = urlparse(url)
    connection = http.client.HTTPConnection(at.hostname, at.port, timeout=10)
    connection.request("GET", path, headers={"X-Remote-User-Id": user})
    response = connection.getresponse()
    return response.status, response.getheader("Location")


def test_the_server_sends_each_user_to_the_right_first_page(web, tmp_path):
    # HOUSE-149: no page shows for an instant before another; once saved, the setup opens from the control page only
    url, _ = web
    assert first_page(url, "/", "u2") == (302, "dashboard.html?entry=1")  # the family
    assert first_page(url, "/", "u1") == (200, None)  # an administrator, before the home is saved: the setup
    setup.write_home(tmp_path / "home.yaml", setup.check(draft())["home"])
    assert first_page(url, "/", "u1") == (
        302,
        "dashboard.html?entry=1",
    )  # the home today first, for everyone (HOUSE-153)
    assert first_page(url, "/?setup", "u1") == (200, None)  # opened from the control page
    assert first_page(url, "/?step=rules", "u1") == (200, None)


def test_once_saved_the_administrator_starts_from_the_control_page(web, tmp_path):
    # HOUSE-147: the setup page asks whether a home file is saved, and then opens the control page instead
    url, _ = web
    assert ask(url, "/api/setup/saved", user="u1") == (200, {"saved": False})
    setup.write_home(tmp_path / "home.yaml", setup.check(draft())["home"])
    assert ask(url, "/api/setup/saved", user="u1") == (200, {"saved": True})
    assert ask(url, "/api/setup/saved", user="u2")[0] == 403  # administrators only, as the rest of the setup
    assert ask(url, "/api/rules/costs", user="u1")[0] == 404  # the estimate of each rule's cost is gone


@pytest.mark.requirement("RF-04")
def test_the_page_checks_and_writes_the_home_file(web, tmp_path):
    url, _ = web
    status, result = ask(url, "/api/setup/check", user="u1", body=draft(devices=[]), method="POST")
    assert status == 200 and result["errors"] == []
    status, refused = ask(url, "/api/setup/save", user="u1", body=draft(boxes={}), method="POST")
    assert status == 422 and "consumption of the home" in refused["error"]
    status, saved = ask(url, "/api/setup/save", user="u1", body=draft(), method="POST")
    assert status == 200 and saved["saved"] is True
    assert load_config(tmp_path / "home.yaml").home.name == "Casa"
    assert ask(url, "/api/me", user="u1")[1]["set_up"] is True


def test_a_read_only_home_file_is_offered_to_download(tmp_path):
    folder = tmp_path / "houses"
    folder.mkdir()
    folder.chmod(0o500)
    settings = Settings.from_env({"HOUSE_CONFIG": str(folder / "home.yaml"), "WEB_DEV_ADMIN": "1"})
    server = Web(settings, clients={"connector": FakeConnector()}).serve(0, host="127.0.0.1")
    try:
        status, result = ask(f"http://127.0.0.1:{server.server_port}", "/api/setup/save", body=draft(), method="POST")
    finally:
        server.shutdown()
        folder.chmod(0o700)
    assert status == 200 and result["saved"] is False and "sensor.home_power" in result["yaml"]


def test_the_internal_api_needs_the_shared_key():
    api = Api("k" * 32)
    api.route("GET", "/imports/{id}", lambda request: {"id": request.params["id"]})
    server = api.serve(0, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        assert Client(url, "k" * 32).get("/imports/7") == {"id": "7"}
        with pytest.raises(ApiError) as refused:
            Client(url, "wrong").get("/imports/7")
        assert refused.value.status == 401
        with pytest.raises(ApiError) as missing:
            Client(url, "k" * 32).get("/nothing")
        assert missing.value.status == 404
    finally:
        server.shutdown()
    with pytest.raises(ApiError):
        Client(None, "k").get("/imports/7")  # a service without an address is reported, not called


def test_before_the_setup_the_services_wait_and_after_it_they_restart(tmp_path):
    settings = Settings.from_env({"HOUSE_CONFIG": str(tmp_path / "home.yaml"), "HOUSEMIND_DATA": str(tmp_path)})
    service = Service("web", MIGRATIONS, settings, wait_for_setup=False)
    assert service.config is None and not service.config_changed()
    (tmp_path / "home.yaml").write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    assert service.config_changed()  # the loop then stops, and the add-on starts the service again
    assert Service("connector", [], settings).config.home.name == "My home"


def test_country_list_and_service_not_running():
    page = (ROOT / "src/housemind/web/static/index.html").read_text()
    shown = set(re.findall(r'<option value="([A-Z]{2})">', page.split('id="home-holidays"')[1].split("</select>")[0]))
    assert shown == set(FIXED)  # the setup offers exactly the countries whose holidays are known
    with pytest.raises(ApiError) as refused:
        Client("http://127.0.0.1:9", "k" * 32, timeout_s=2).get("/rules/costs")
    assert refused.value.status == 503 and "not running yet" in str(refused.value)


def test_an_outdoor_sensor_is_not_proposed_as_the_indoors():
    def sensor(entity, name):
        return Candidate(entity, name, Kind.TEMPERATURE, "°C", "12", "measurement")

    outdoor = sensor("sensor.pecan_outdoor_temperature", "Pecan outdoor temperature")
    assert propose(None, [outdoor], {})["environment"] == []  # HOUSE-155
    living = sensor("sensor.living_temperature", "Living temperature")
    assert propose(None, [outdoor, living], {})["environment"] == ["sensor.living_temperature"]
