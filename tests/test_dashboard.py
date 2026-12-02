"""Dashboard of the home and its plan (HOUSE-111, RF-14): in Home Assistant and on the HouseMind page."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.request import Request, urlopen

import pytest
import yaml
from conftest import EXAMPLE, ROOT
from test_device_models import FakeBus
from test_monitoring import healthy, monitor
from test_planner import day_profile, forecast_event
from test_setup import FakeConnector, ask, web_settings

from housemind.common.api import ApiError
from housemind.common.config import load_config
from housemind.common.events import ForecastStep, ForecastsUpdated
from housemind.common.store import open_store
from housemind.forecaster.schema import MIGRATIONS as FORECASTER
from housemind.forecaster.status_api import StatusApi
from housemind.planner.api import PlannerApi
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS as PLANNER
from housemind.web.server import Web

ISSUED = datetime(2026, 3, 4, 23, tzinfo=UTC)  # midnight in Rome
DASHBOARD = ROOT / "deploy" / "homeassistant" / "housemind-dashboard.yaml"


@pytest.fixture
def planned(tmp_path):
    config = load_config(EXAMPLE)
    db = open_store(tmp_path / "planner.sqlite", PLANNER)
    clock = [ISSUED]
    service = SimpleNamespace(name="planner", db=db, config=config, bus=FakeBus())
    planner = Planner(clock=lambda: clock[0])
    load, pv = day_profile()
    for hour in range(3):  # three hours carried out
        clock[0] = ISSUED + hour * timedelta(hours=1)
        planner.on_forecast(service, forecast_event("consumption", clock[0], load[hour:] + load[:hour]))
        planner.on_forecast(service, forecast_event("pv", clock[0], pv[hour:] + pv[:hour]))
    return planner, service, clock[0]


@pytest.mark.requirement("RF-14")
def test_the_plan_carries_what_the_dashboards_show(planned, tmp_path):
    planner, service, now = planned
    events = [e for topic, e, _ in service.bus.sent if topic == "housemind/plan/updated"]
    last = events[-1]
    assert len(service.db.execute("SELECT * FROM savings").fetchall()) == 3  # the saving of each hour carried out
    assert last.saving_today_eur == pytest.approx(
        sum(r[0] for r in service.db.execute("SELECT eur FROM savings")), abs=0.01
    )
    assert last.saving_month_eur == last.saving_today_eur  # the first day of the month in this test
    assert set(last.devices) == {"battery"} and len(last.devices["battery"]) == 24
    assert last.advice and last.starts_at == now
    settings = SimpleNamespace(database=lambda name: tmp_path / "planner.sqlite")
    shown = PlannerApi(settings, service.config, planner, clock=lambda: now).dashboard(None)
    assert shown["plan"]["devices"] == last.devices and len(shown["plan"]["hours"]) == 24
    assert [a["text"] for a in shown["advice"]] == last.advice
    # HOUSE-126: every device of the home file for the map, with its room and floor when the setup has them
    assert [(d["id"], d["room"], d["floor"]) for d in shown["home_devices"]] == [
        (d.id, d.room, d.floor) for d in service.config.devices
    ]
    assert shown["map"] is None  # no map drawn in this home: the page lays the rooms out by itself (HOUSE-141)


def plan_event(planned):
    _, service, _ = planned
    return [e for topic, e, _ in service.bus.sent if topic == "housemind/plan/updated"][-1]


@pytest.mark.requirement("RF-14")
def test_home_assistant_gets_the_sensors_of_the_dashboard(planned):
    m, ha = monitor()
    now = datetime(2026, 3, 5, 2, tzinfo=UTC)
    healthy(m, now)
    event = plan_event(planned).model_copy(
        update={"comfort": {"temperature": 21.4, "humidity": 48, "low": 20, "high": 22}}
    )
    m.on_plan(None, event)
    steps = [ForecastStep(valid_at=now + timedelta(hours=k), p10=0.2, p50=0.5, p90=0.9) for k in range(24)]
    m.on_forecast(
        None,
        ForecastsUpdated(source="forecaster", issued_at=now, quantity="consumption", method="model-v1", steps=steps),
    )
    m.publish(now, now - timedelta(minutes=3))
    states = {url.rsplit("/", 1)[1]: body for url, _, body in ha.calls if "/states/" in url}
    assert states["sensor.housemind_saving_today"]["state"] == event.saving_today_eur
    assert states["sensor.housemind_advice"]["attributes"]["advice"] == event.advice
    assert states["sensor.housemind_plan_battery"]["attributes"]["kw"] == event.devices["battery"]
    forecast = states["sensor.housemind_forecast_consumption"]["attributes"]
    assert forecast["p10"][0] == 0.2 and forecast["p90"][0] == 0.9 and len(forecast["hours"]) == 24
    assert states["sensor.housemind_comfort"]["state"] == 21.4
    # the ready dashboard reads exactly these sensors
    text = DASHBOARD.read_text()
    yaml.safe_load(text)
    for entity in ("saving_today", "saving_month", "advice", "forecast_consumption", "comfort", "status"):
        assert f"sensor.housemind_{entity}" in text
    assert "sensor.housemind_plan_" in text


def test_the_forecaster_gives_the_forecast_in_use_with_its_band(tmp_path):
    db = open_store(tmp_path / "forecaster.sqlite", FORECASTER)
    with db:
        db.executemany(
            "INSERT INTO forecasts (issued_at, valid_at, quantity, horizon, p10, p50, p90, source)"
            " VALUES (?, ?, 'consumption', '24h', 0.1, 0.4, 0.8, 'baseline')",
            [(ISSUED.isoformat(), (ISSUED + timedelta(hours=k)).isoformat()) for k in range(24)],
        )
    api = StatusApi(SimpleNamespace(database=lambda name: tmp_path / "forecaster.sqlite"), ["consumption"])
    found = api.forecasts(None)["forecasts"]["consumption"]
    assert found["source"] == "baseline" and len(found["steps"]) == 24 and found["steps"][0]["p90"] == 0.8


class Parts(FakeConnector):
    def get(self, path):
        if path == "/dashboard":
            return {"plan": {"devices": {}}, "advice": [], "saving_today_eur": 0.3}
        if path == "/forecasts":
            raise ApiError(503, "forecaster down")
        if path == "/today":
            return {"consumption": [], "pv": []}
        if path == "/rules":
            rules = [{"type": "battery_reserve", "device": "battery", "params": {"percent": 10}}]
            return {"profile": "balanced", "profiles": {}, "rules": rules, "presence": {"away": ["person.anna"]}}
        return super().get(path)


@pytest.mark.requirement("RF-14")
def test_every_user_sees_the_dashboard_and_only_administrators_the_rest(tmp_path):
    parts = Parts()
    clients = {"connector": parts, "planner": parts, "forecaster": parts}
    server = Web(web_settings(tmp_path), clients=clients).serve(0, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        status, shown = ask(url, "/api/dashboard", user="u2")  # not an administrator
        assert status == 200 and shown["plan"]["saving_today_eur"] == 0.3
        assert "error" in shown["forecasts"] and shown["today"] == {"consumption": [], "pv": []}
        assert shown["rules"]["rules"][0]["type"] == "battery_reserve" and "presence" not in shown["rules"]  # no people
        assert ask(url, "/api/control", user="u2")[0] == 403
        status, page = ask(url, "/dashboard.html", user="u2")
        assert status == 200 and b"dashboard.js" in page and b"home.css" in page
        assert ask(url, "/home.css", user="u2")[0] == 200  # the look of the page (HOUSE-126)
        with urlopen(Request(url + "/home.css", headers={"X-Remote-User-Id": "u2"}), timeout=10) as response:
            assert response.headers["Cache-Control"] == "no-cache"  # no old look after an update
    finally:
        server.shutdown()
