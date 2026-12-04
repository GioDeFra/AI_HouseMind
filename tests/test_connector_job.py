import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from conftest import EXAMPLE

from housemind.common.config import load_config
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.annotations import add_annotation, annotations_between, remove_annotation
from housemind.connector.intervals import build_intervals
from housemind.connector.job import Connector
from housemind.connector.readings import Reading, ingest
from housemind.connector.schema import MIGRATIONS
from housemind.connector.weather import forecast_rows, forecast_url

T0 = datetime(2026, 3, 1, 10, tzinfo=UTC)


def no_archive(latitude, longitude, first_day, last_day):
    return {"hourly": {"time": []}}  # the tests never ask the real archive of past forecasts


NOW = datetime(2026, 3, 11, 10, 2, tzinfo=UTC)


@pytest.fixture
def config():
    return load_config(EXAMPLE)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "connector.sqlite", MIGRATIONS)


def weather_payload(start, hours=3):
    times = [int((start + timedelta(hours=h)).timestamp()) for h in range(hours)]
    return {
        "hourly": {
            "time": times,
            "shortwave_radiation": [0.0, 120.5, 300.0][:hours],
            "temperature_2m": [8.1, 9.0, 11.2][:hours],
            "cloud_cover": [100, 80, 20][:hours],
            "relative_humidity_2m": [90, 85, 70][:hours],
        }
    }


@pytest.mark.requirement("RNF-01")
def test_only_a_rounded_position_leaves_the_home():
    query = parse_qs(urlparse(forecast_url(41.902782, 12.496366)).query)
    assert (query["latitude"], query["longitude"]) == (["41.9"], ["12.5"])
    assert "shortwave_radiation" in query["hourly"][0]


def test_forecast_rows_keep_the_issue_time():
    rows = forecast_rows(weather_payload(T0), T0)
    assert rows[1] == ("2026-03-01T10:00:00+00:00", "2026-03-01T11:00:00+00:00", 120.5, 9.0, 80, 85)


def power_hour(db, config, value=1000):
    readings = [Reading("sensor.home_power", T0 + i * timedelta(minutes=5), value, "W") for i in range(12)]
    ingest(db, readings, config, "ha_statistics_5min")
    build_intervals(db, config, "1h", T0, T0 + timedelta(hours=1))


def hour_value(db):
    return db.execute(
        "SELECT value, invalidated_by FROM intervals WHERE sensor = 'sensor.home_power' AND resolution = '1h'"
    ).fetchone()


def test_a_fault_hides_the_sensor_and_can_be_undone(db, config):
    power_hour(db, config)
    fault = add_annotation(
        db, config, "fault", T0, T0 + timedelta(minutes=30), sensor="sensor.home_power", note="clamp loose", now=NOW
    )
    assert tuple(hour_value(db)) == (None, "fault")
    assert remove_annotation(db, config, fault, now=NOW)
    assert tuple(hour_value(db)) == (1000, None)


def test_home_empty_does_not_touch_the_data(db, config):
    power_hour(db, config)
    add_annotation(db, config, "away", T0, T0 + timedelta(days=2), note="holidays", now=NOW)
    assert tuple(hour_value(db)) == (1000, None)
    found = annotations_between(db, T0, T0 + timedelta(hours=1), kinds={"away"})
    assert [a["note"] for a in found] == ["holidays"]


def test_annotations_are_checked(db, config):
    with pytest.raises(ValueError, match="unknown annotation kind"):
        add_annotation(db, config, "broken", T0, T0 + timedelta(hours=1))
    with pytest.raises(ValueError, match="not declared"):
        add_annotation(db, config, "fault", T0, T0 + timedelta(hours=1), sensor="sensor.boiler")
    with pytest.raises(ValueError, match="end after it starts"):
        add_annotation(db, config, "away", T0, T0)


class FakeBus:
    def __init__(self):
        self.sent = []

    def publish(self, topic, event, retain=False):
        self.sent.append((topic, json.loads(event.to_json())))


class RecordingHttp:
    """Stands in for the REST calls to Home Assistant (sensors and notifications)."""

    status = 200

    def __init__(self):
        self.urls = []

    def __call__(self, request, timeout):
        self.urls.append(request.full_url)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class FakeHomeAssistant:
    """Constant power from the home meter, as 5-minute or hourly statistics."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def statistics(self, sensors, start, end, period):
        step = timedelta(minutes=5) if period == "5minute" else timedelta(hours=1)
        rows, t = [], start
        while t + step <= end:
            rows.append({"start": t.timestamp() * 1000, "end": (t + step).timestamp() * 1000, "mean": 750.0})
            t += step
        return {"sensor.home_power": rows}


def service(db, config, tmp_path, **env):
    settings = Settings.from_env({"HOUSEMIND_DATA": str(tmp_path), **env})
    return SimpleNamespace(name="connector", db=db, config=config, bus=FakeBus(), settings=settings)


@pytest.mark.requirement("RF-01")
def test_a_run_reads_builds_announces_and_stores_the_weather(db, config, tmp_path):
    svc = service(db, config, tmp_path, HA_URL="http://ha.local:8123", HA_TOKEN="x", HISTORY_DAYS="30")
    weather_calls = []

    def weather(lat, lon):
        weather_calls.append((lat, lon))
        return weather_payload(datetime(2026, 3, 11, 10, tzinfo=UTC))

    job = Connector(
        svc.settings, home_assistant=FakeHomeAssistant, weather=weather, clock=lambda: NOW, archive=no_archive
    )
    job.monitor.opener = RecordingHttp()
    job(svc)

    last_hour = db.execute(
        "SELECT value FROM intervals WHERE sensor = 'sensor.home_power' AND resolution = '1h' AND start = ?",
        ("2026-03-11T09:00:00+00:00",),
    ).fetchone()
    assert last_hour["value"] == 750
    ready = {p["resolution"]: p["up_to"] for topic, p in svc.bus.sent if topic == "housemind/readings/ready"}
    assert ready == {"15min": "2026-03-11T10:00:00Z", "1h": "2026-03-11T10:00:00Z"}
    assert weather_calls == [(41.9, 12.5)]
    # the series travel to the forecaster inside the events, a week at a time
    series = [p for topic, p in svc.bus.sent if topic == "housemind/series/updated"]
    # what the forecasts read: consumption, production and the indoor temperature the heat pump model reads, and
    # the own power of each device with a sensor, for the device models (HOUSE-101)
    assert {p["quantity"] for p in series} == {"consumption", "non_controllable", "pv", "indoor_temperature", "device"}
    assert {p["device"] for p in series if p["quantity"] == "device"} == {"washing_machine", "dishwasher"}
    # no inverter readings in this fake home: the solar series is sent as missing, never as zero (Q1)
    assert all(pt["kw"] is None for p in series if p["quantity"] == "pv" for pt in p["points"])
    last = [p for p in series if p["quantity"] == "consumption" and p["resolution"] == "1h"][-1]["points"][-1]
    assert (last["start"], last["kw"]) == ("2026-03-11T09:00:00Z", 0.75)
    weather = [p for topic, p in svc.bus.sent if topic == "housemind/weather/updated"]
    assert len(weather) == 1 and len(weather[0]["hours"]) == 3

    # within the same hour the forecast is not asked again
    job(svc)
    assert len(weather_calls) == 1


@pytest.mark.requirement("RNF-04")
def test_without_home_assistant_the_weather_still_runs(db, config, tmp_path):
    svc = service(db, config, tmp_path)
    job = Connector(svc.settings, weather=lambda lat, lon: weather_payload(NOW), clock=lambda: NOW, archive=no_archive)
    with pytest.raises(RuntimeError, match="Home Assistant is not configured"):
        job(svc)
    assert db.execute("SELECT COUNT(*) FROM weather").fetchone()[0] == 3


@pytest.mark.requirement("RNF-04")
def test_without_internet_the_readings_still_arrive(db, config, tmp_path):
    svc = service(db, config, tmp_path, HA_URL="http://ha.local:8123", HA_TOKEN="x", HISTORY_DAYS="30")

    def offline(lat, lon):
        raise OSError("network is unreachable")

    job = Connector(
        svc.settings, home_assistant=FakeHomeAssistant, weather=offline, clock=lambda: NOW, archive=no_archive
    )
    job.monitor.opener = RecordingHttp()
    with pytest.raises(RuntimeError, match="forecast"):
        job(svc)
    assert db.execute("SELECT COUNT(*) FROM intervals WHERE value IS NOT NULL").fetchone()[0] > 0
    assert [topic for topic, _ in svc.bus.sent].count("housemind/readings/ready") == 2


def test_add_on_settings_use_the_supervisor():
    settings = Settings.from_env({"SUPERVISOR_TOKEN": "abc"})
    assert (settings.ha_url, settings.ha_token) == ("http://supervisor/core", "abc")


def test_each_part_tells_what_it_is_doing(db, config, tmp_path):
    # HOUSE-149: in plain words, for the control page: a rebuild under way, the past weather to fetch, else the routine
    from types import SimpleNamespace

    from housemind.common.settings import Settings
    from housemind.connector.job import Connector

    from test_device_models import FakeBus

    service = SimpleNamespace(name="connector", db=db, config=config, activity=None, bus=FakeBus())
    connector = Connector(Settings.from_env({}))
    with db:
        db.execute(
            "INSERT INTO rebuilds (start, end, reason, requested_at) VALUES (?, ?, 'import 1', ?)",
            ("2018-03-01T00:00:00+00:00", "2019-01-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00"),
        )
    connector.tell(service, datetime(2026, 3, 1, tzinfo=UTC))
    assert service.activity == "Rebuilding the imported history: done up to 2018-03-01, it ends at 2019-01-01"
    told = service.bus.sent[-1][1]  # and the PC is told how much is still to come (HOUSE-158)
    assert told.days_left == 306 and told.percent == 0
    with db:
        db.execute("DELETE FROM rebuilds")
    connector.tell(service, datetime(2026, 3, 1, tzinfo=UTC))
    assert service.activity == "Reading Home Assistant every 5 minutes"
    assert service.bus.sent[-1][1].percent == 100 and service.bus.sent[-1][2]  # all in, retained
