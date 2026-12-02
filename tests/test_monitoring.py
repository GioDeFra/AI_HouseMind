"""Monitoring phase (D-53): metrics for Prometheus, sensors and alerts in Home Assistant."""

import json
import re
import socket
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from conftest import EXAMPLE, ROOT
from prometheus_client import REGISTRY

from housemind.common import events, metrics
from housemind.common.config import load_config
from housemind.common.events import ForecastsUpdated, Health, PlanUpdated
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.monitoring import Monitor
from housemind.connector.readings import Reading, ingest
from housemind.connector.schema import MIGRATIONS

NOW = datetime(2026, 3, 11, 10, 0, tzinfo=UTC)
MONITORING = ROOT / "deploy" / "monitoring"


def value(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_readings_are_counted(tmp_path):
    config = load_config(EXAMPLE)
    db = open_store(tmp_path / "c.sqlite", MIGRATIONS)
    before = value("housemind_readings_total", source="ha_state", outcome="accepted")
    rejected = value("housemind_readings_total", source="ha_state", outcome="rejected_unit")
    ingest(
        db, [Reading("sensor.home_power", NOW, 1, "W"), Reading("sensor.home_power", NOW, 1, "kWh")], config, "ha_state"
    )
    assert value("housemind_readings_total", source="ha_state", outcome="accepted") == before + 1
    assert value("housemind_readings_total", source="ha_state", outcome="rejected_unit") == rejected + 1


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_metrics_are_served_for_prometheus():
    port = free_port()
    metrics.serve(port)
    metrics.UP.labels("planner").set(1)
    text = urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5).read().decode()
    assert 'housemind_up{service="planner"} 1.0' in text
    assert "housemind_plan_solve_seconds_bucket" in text


def metric_names_in(text):
    names = set(re.findall(r"\b(housemind_[a-z_]+)", text))
    known = {m.name for m in REGISTRY.collect()}
    suffixes = ("_total", "_bucket", "_count", "_sum", "_created")
    return {n for n in names if n not in known and not any(n.endswith(s) and n[: -len(s)] in known for s in suffixes)}


def test_alerts_and_dashboard_use_only_metrics_the_code_exposes():
    rules = yaml.safe_load((MONITORING / "alerts.yml").read_text())
    exprs = " ".join(r["expr"] for g in rules["groups"] for r in g["rules"])
    assert metric_names_in(exprs) == set()
    dashboard = json.loads((MONITORING / "grafana" / "housemind.json").read_text())
    targets = " ".join(t["expr"] for p in dashboard["panels"] for t in p.get("targets", []))
    assert metric_names_in(targets) == set()
    assert len([p for p in dashboard["panels"] if p["type"] != "row"]) >= 12


class FakeHomeAssistant:
    """Records the REST calls instead of sending them."""

    def __init__(self):
        self.calls = []

    def __call__(self, request, timeout):
        self.calls.append((request.full_url, request.get_header("Authorization"), json.loads(request.data)))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    status = 200


def monitor(**env):
    settings = Settings.from_env({"HA_URL": "http://supervisor/core", "HA_TOKEN": "t" * 20, **env})
    fake = FakeHomeAssistant()
    return Monitor(settings, opener=fake), fake


def healthy(m, at, error_in=None):
    for name in ("connector", "forecaster", "planner", "assistant", "web"):
        status = "error" if name == error_in else "ok"
        m.on_health(None, Health(source=name, status=status, sent_at=at))


@pytest.mark.requirement("RF-14")
def test_four_sensors_are_written_in_home_assistant():
    m, ha = monitor()
    healthy(m, NOW)
    m.on_forecast(
        None, ForecastsUpdated(source="forecaster", issued_at=NOW, quantity="consumption", method="model-v2", steps=[])
    )
    m.on_plan(
        None,
        PlanUpdated(
            source="planner",
            plan_id=1,
            computed_at=NOW,
            estimated_cost_eur=2.1,
            estimated_saving_eur=0.456,
            fallback=False,
        ),
    )
    assert m.publish(NOW, NOW - timedelta(minutes=4)) == 5  # the four, and the forecast of the dashboard
    states = {url.rsplit("/", 1)[1]: body for url, _, body in ha.calls}
    assert states["sensor.housemind_status"]["state"] == "ok"
    assert states["sensor.housemind_data_age"]["state"] == 4
    assert states["sensor.housemind_forecast"]["state"] == "model-v2"
    assert states["sensor.housemind_saving"]["state"] == 0.46
    url, auth, _ = ha.calls[0]
    assert url.startswith("http://supervisor/core/api/states/") and auth == "Bearer " + "t" * 20


def test_a_problem_is_notified_once_and_its_end_too():
    m, ha = monitor(NOTIFY_SERVICE="notify.mobile_app_phone")
    healthy(m, NOW, error_in="forecaster")
    m.check(NOW, NOW)
    healthy(m, NOW + timedelta(minutes=5), error_in="forecaster")
    m.check(NOW + timedelta(minutes=5), NOW + timedelta(minutes=5))  # same problem: no second message
    notes = [(url, body) for url, _, body in ha.calls if "/services/" in url]
    assert len(notes) == 1 and notes[0][0].endswith("/services/notify/mobile_app_phone")
    assert "Forecaster in error" in notes[0][1]["message"]
    healthy(m, NOW + timedelta(minutes=6))
    m.check(NOW + timedelta(minutes=6), NOW + timedelta(minutes=5))
    notes = [body for url, _, body in ha.calls if "/services/" in url]
    assert len(notes) == 2 and "fine again" in notes[1]["message"]


def test_silent_services_and_missing_readings_are_problems():
    m, _ = monitor()
    healthy(m, NOW - timedelta(minutes=10))
    problems = m.current_problems(NOW, NOW - timedelta(hours=2))
    assert "planner does not answer" in problems
    assert "no recent reading from Home Assistant" in problems


def test_an_old_weather_forecast_is_a_problem():
    # HOUSE-144: no new forecast for three hours (no internet, Open-Meteo down) is told like the other problems
    m, _ = monitor()
    healthy(m, NOW)
    m.newest_weather = NOW - timedelta(hours=1)
    assert not any("weather" in p for p in m.current_problems(NOW, NOW))
    m.newest_weather = NOW - timedelta(hours=4)
    assert "no new weather forecast for 3 hours (no internet?)" in m.current_problems(NOW, NOW)
    m.newest_weather = None  # never one since the start: a problem only after three hours
    m.started = NOW - timedelta(minutes=30)
    assert not any("weather" in p for p in m.current_problems(NOW, NOW))
    m.started = NOW - timedelta(hours=4)
    assert any("weather" in p for p in m.current_problems(NOW, NOW))


def test_without_home_assistant_nothing_is_sent():
    settings = Settings.from_env({})
    ha = FakeHomeAssistant()
    assert Monitor(settings, opener=ha).publish(NOW, None) == 0 and ha.calls == []


def test_notifications_of_other_services_reach_the_phone():
    m, ha = monitor()
    m.on_notification(None, events.Notification(source="planner", title="HouseMind", message="Charge the battery"))
    url, _, body = ha.calls[0]
    assert url.endswith("/services/notify/notify") and body["message"] == "Charge the battery"
