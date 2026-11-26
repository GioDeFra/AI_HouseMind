import json
import threading
from datetime import UTC, datetime, timedelta

import pytest
from conftest import EXAMPLE
from websockets.sync.server import serve

from housemind.common.config import load_config
from housemind.common.store import open_store
from housemind.connector.homeassistant import (
    HomeAssistant,
    HomeAssistantError,
    statistics_to_readings,
    websocket_url,
)
from housemind.connector.schema import MIGRATIONS
from housemind.connector.sync import sync_readings

TOKEN = "test-token"
NOW = datetime(2026, 3, 11, 10, 2, tzinfo=UTC)


def ms(ts):
    return ts.timestamp() * 1000


@pytest.fixture
def config():
    return load_config(EXAMPLE)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "connector.sqlite", MIGRATIONS)


@pytest.fixture
def fake_home_assistant():
    """A WebSocket server that speaks the Home Assistant protocol for a few commands."""

    def handler(ws):
        ws.send(json.dumps({"type": "auth_required"}))
        auth = json.loads(ws.recv())
        if auth.get("access_token") != TOKEN:
            ws.send(json.dumps({"type": "auth_invalid"}))
            return
        ws.send(json.dumps({"type": "auth_ok"}))
        for raw in ws:
            message = json.loads(raw)
            if message["type"] == "get_states":
                result = [
                    {"entity_id": "sensor.home_power", "state": "420", "attributes": {"unit_of_measurement": "W"}}
                ]
                ws.send(json.dumps({"id": message["id"], "type": "result", "success": True, "result": result}))
            else:
                error = {"code": "unknown_command", "message": "Unknown command."}
                ws.send(json.dumps({"id": message["id"], "type": "result", "success": False, "error": error}))

    with serve(handler, "127.0.0.1", 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.socket.getsockname()[1]}"
        server.shutdown()


def test_websocket_address():
    assert websocket_url("http://homeassistant.local:8123/") == "ws://homeassistant.local:8123/api/websocket"
    assert websocket_url("https://example.org") == "wss://example.org/api/websocket"
    assert websocket_url("http://supervisor/core") == "ws://supervisor/core/websocket"


@pytest.mark.requirement("RF-01")
def test_protocol_with_a_server(fake_home_assistant):
    with HomeAssistant(fake_home_assistant, TOKEN) as ha:
        assert ha.entities()[0]["entity_id"] == "sensor.home_power"
        with pytest.raises(HomeAssistantError, match="Unknown command"):
            ha.call("something/else")


def test_a_wrong_token_is_a_clear_error(fake_home_assistant):
    with pytest.raises(HomeAssistantError, match="check the token"):
        with HomeAssistant(fake_home_assistant, "wrong"):
            pass


def test_statistics_become_readings(config):
    t0 = datetime(2026, 3, 1, 10, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=5)
    t2 = t1 + timedelta(minutes=5)
    result = {
        "sensor.home_power": [{"start": ms(t0), "end": ms(t1), "mean": 410.0}],
        "sensor.grid_import_energy": [
            {"start": ms(t0), "end": ms(t1), "sum": 12.5, "state": 1012.5},
            {"start": ms(t1), "end": ms(t2), "sum": 12.6, "state": 1012.6},
        ],
        "sensor.living_room_temperature": [{"start": t0.isoformat(), "end": t1.isoformat(), "mean": 20.5}],
        "sensor.not_declared": [{"start": ms(t0), "end": ms(t1), "mean": 1.0}],
    }
    readings = {(r.sensor, r.ts): r for r in statistics_to_readings(result, config)}
    assert readings[("sensor.home_power", t0)].value == 410.0
    assert readings[("sensor.home_power", t0)].unit == "W"
    # a counter is stamped when its total was reached: the end of the period
    assert readings[("sensor.grid_import_energy", t2)].value == 12.6
    assert readings[("sensor.grid_import_energy", t2)].unit == "kWh"
    assert readings[("sensor.living_room_temperature", t0)].unit == "°C"
    assert all(sensor != "sensor.not_declared" for sensor, _ in readings)


class RecordingHomeAssistant:
    """Answers statistics calls with a constant power and records what was asked."""

    def __init__(self, five_minutes=True):
        self.calls = []
        self.five_minutes = five_minutes

    def statistics(self, sensors, start, end, period):
        self.calls.append((period, start, end))
        if period == "5minute" and not self.five_minutes:
            return {}
        step = timedelta(minutes=5) if period == "5minute" else timedelta(hours=1)
        rows, t = [], start
        while t + step <= end:
            rows.append({"start": ms(t), "end": ms(t + step), "mean": 500.0})
            t += step
        return {"sensor.home_power": rows}


@pytest.mark.requirement("RF-01")
def test_first_sync_takes_history_then_recent_days(db, config):
    ha = RecordingHomeAssistant()
    report, changed_from = sync_readings(ha, db, config, NOW, history_days=30, recent_days=10)
    periods = [period for period, _, _ in ha.calls]
    assert periods == ["hour", "5minute", "hour"]  # the last one fills recent hours without 5-minute data
    hour_end, five_start = ha.calls[0][2], ha.calls[1][1]
    assert hour_end == five_start == datetime(2026, 3, 1, 10, tzinfo=UTC)
    assert report.accepted > 0 and report.total_rejected == 0
    assert changed_from == datetime(2026, 2, 9, 10, tzinfo=UTC)


def test_later_syncs_ask_only_what_is_new(db, config):
    ha = RecordingHomeAssistant()
    sync_readings(ha, db, config, NOW, history_days=30, recent_days=10)
    ha.calls.clear()
    later = NOW + timedelta(minutes=10)
    report, changed_from = sync_readings(ha, db, config, later, history_days=30, recent_days=10)
    assert [period for period, _, _ in ha.calls] == ["5minute"]
    assert ha.calls[0][1] == datetime(2026, 3, 11, 9, 25, tzinfo=UTC)  # last stored 09:55, minus half an hour
    assert report.accepted == 2 and changed_from == ha.calls[0][1]


@pytest.mark.requirement("RF-01")
def test_an_imported_history_fills_the_recent_days_from_hourly_statistics(db, config):
    # a history imported in Home Assistant has hourly statistics only, also for the last ten days
    ha = RecordingHomeAssistant(five_minutes=False)
    sync_readings(ha, db, config, NOW, history_days=30, recent_days=10)
    recent = db.execute(
        "SELECT COUNT(*) FROM readings WHERE source = 'ha_statistics_hour' AND ts >= '2026-03-01T10:00:00+00:00'"
    ).fetchone()[0]
    assert recent == 10 * 24  # up to 10:00 today, the last hour that has ended


def test_hourly_statistics_never_cover_an_hour_with_5_minute_readings(db, config):
    ha = RecordingHomeAssistant()
    sync_readings(ha, db, config, NOW, history_days=30, recent_days=10)
    mixed = db.execute(
        "SELECT COUNT(*) FROM readings WHERE source = 'ha_statistics_hour' AND ts >= '2026-03-01T10:00:00+00:00'"
    ).fetchone()[0]
    assert mixed == 0
