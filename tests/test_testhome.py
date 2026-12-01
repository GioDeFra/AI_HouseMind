import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

import pytest
from conftest import HOUSES

from housemind.common.config import load_config
from housemind.common.settings import Settings
from housemind.forecaster.data import weather_arrays
from housemind.forecaster.features import present
from housemind.testhome.check import compare_features, compare_series, monitoring_result, recent_result, series_result
from housemind.testhome import devices
from housemind.testhome.onboarding import OnboardingError, onboard
from housemind.testhome.replay import (
    HOUR,
    ReplayError,
    choose_shift,
    history_rows,
    replay,
    sensors_to_replay,
    state_of,
)

TEST_HOME = HOUSES / "test-home.yaml"
FIRST = datetime(2015, 2, 1, 5, tzinfo=UTC)  # a Sunday
NOW = datetime(2026, 11, 25, 14, 7, tzinfo=UTC)


def series(days, start=FIRST, value=1.5):
    return {start + h * HOUR: value for h in range(days * 24)}


@pytest.fixture
def config():
    return load_config(TEST_HOME)


def test_the_shift_keeps_hour_and_weekday_and_brings_the_live_days_to_now():
    end = FIRST + timedelta(days=365)
    shift = choose_shift(FIRST, end, 28, NOW)
    assert shift % timedelta(days=7) == timedelta(0)
    live_start = end - timedelta(days=28) + shift
    assert NOW.replace(minute=0) <= live_start < NOW + timedelta(days=7)


def test_sensors_come_from_the_home_file(config):
    load, pv = series(2), series(2, value=0.0)
    pairs = sensors_to_replay(config, load, pv)
    assert [s.source for s, _ in pairs] == ["sensor.test_home_consumption", "sensor.test_home_pv"]


def test_only_power_sensors_can_be_replayed():
    example = load_config(HOUSES / "example.yaml")  # its PV is an energy counter
    with pytest.raises(ReplayError, match="kind power"):
        sensors_to_replay(example, series(1), series(1))


def test_history_is_in_the_sensor_unit_and_skips_missing_hours():
    data = series(1)
    data[FIRST + 3 * HOUR] = None
    shift = timedelta(weeks=600)
    rows = history_rows(data, shift, FIRST + shift + 10 * HOUR, "W")
    assert len(rows) == 9  # ten hours before the limit, one missing
    assert rows[0] == {"start": (FIRST + shift).isoformat(), "mean": 1500.0, "min": 1500.0, "max": 1500.0}


def test_state_of_the_current_hour(config):
    sensor = config.sensors.consumption
    data = series(1)
    data[FIRST + 2 * HOUR] = None
    assert state_of(sensor, data, timedelta(0), FIRST + HOUR + timedelta(minutes=30))["state"] == "1500.0"
    body = state_of(sensor, data, timedelta(0), FIRST + 2 * HOUR)
    assert body["state"] == "unavailable"
    assert body["attributes"]["state_class"] == "measurement"
    assert body["attributes"]["unit_of_measurement"] == "W"


class RecordingHomeAssistant:
    def __init__(self, stored_after=0):
        self.calls = []
        self.stored_after = stored_after  # statistics calls before the recorder has written the history

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def call(self, kind, **payload):
        self.calls.append((kind, payload))
        return "long-lived-token" if kind == "auth/long_lived_access_token" else None

    def statistics(self, sensors, start, end, period):
        self.calls.append(("statistics", sensors))
        if self.stored_after:
            self.stored_after -= 1
            return {}
        return {sensors[0]: [{"start": start.timestamp() * 1000, "mean": 1.0}]}


class Clock:
    def __init__(self, now, jump=None):
        self.now, self.jump = now, jump

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += self.jump or timedelta(seconds=seconds)


def test_replay_imports_the_past_then_writes_live_until_the_data_end(config, tmp_path):
    days = 30
    load, pv = series(days), series(days, value=0.4)
    pairs = sensors_to_replay(config, load, pv)
    ha, posted = RecordingHomeAssistant(stored_after=3), []
    clock = Clock(NOW)
    replay(
        lambda: ha, lambda e, b: posted.append((clock(), e, b)), pairs, tmp_path / "replay.json", 2, clock, clock.sleep
    )

    imports = [p for kind, p in ha.calls if kind == "recorder/import_statistics"]
    # ready only once Home Assistant has written the last hour of each sensor
    assert [kind for kind, _ in ha.calls[-5:]] == ["statistics"] * 5
    assert {p["metadata"]["statistic_id"] for p in imports} == {"sensor.test_home_consumption", "sensor.test_home_pv"}
    assert imports[0]["metadata"]["mean_type"] == 1 and imports[0]["metadata"]["unit_class"] == "power"
    now_hour = NOW.replace(minute=0)
    last_imported = max(datetime.fromisoformat(r["start"]) for p in imports for r in p["stats"])
    assert last_imported == now_hour - HOUR  # the current hour is live, not history
    # live: every 5 minutes, both sensors, until the shifted end of the data
    first_post, last_post = posted[0][0], posted[-1][0]
    assert first_post - NOW < timedelta(minutes=1) and last_post - first_post < timedelta(days=9)
    assert {e for _, e, _ in posted} == {"sensor.test_home_consumption", "sensor.test_home_pv"}
    state = json.loads((tmp_path / "replay.json").read_text())
    assert state["history_until"] == now_hour.isoformat()


def test_a_restart_in_the_same_hour_does_not_import_again(config, tmp_path):
    pairs = sensors_to_replay(config, series(30), series(30))
    for ha, expected in ((RecordingHomeAssistant(), True), (RecordingHomeAssistant(), False)):
        clock = Clock(NOW, jump=timedelta(days=60))  # the first sleep goes past the end of the data
        replay(lambda: ha, lambda e, b: None, pairs, tmp_path / "replay.json", 2, clock, clock.sleep)
        assert bool(ha.calls) is expected


@pytest.mark.requirement("RNF-07")
def test_the_replay_adds_the_power_of_the_commanded_devices(config, tmp_path):
    pairs = sensors_to_replay(config, series(30), series(30, value=0.4))
    entities = {devices.BATTERY: {"state": "2.0"}}  # charging at 2 kW
    clock, posted = Clock(NOW, jump=timedelta(days=60)), {}
    replay(
        RecordingHomeAssistant, lambda e, b: posted.setdefault(e, b), pairs, tmp_path / "replay.json", 2, clock,
        clock.sleep, devices=devices.TestDevices(), read=entities.get,
    )  # fmt: skip
    assert posted["sensor.test_home_consumption"]["state"] == "3500.0"  # 1.5 kW recorded, 2 kW more from the grid
    assert posted["sensor.test_home_pv"]["state"] == "400.0"
    assert posted[devices.WATER_TEMPERATURE]["state"] == "55.0" and devices.INDOOR_TEMPERATURE in posted


def test_each_commanded_device_moves_by_its_own_model():
    home, states = devices.TestDevices(water_c=50.0, indoor_c=20.0), {}

    def read(entity):
        return {"state": states[entity]} if entity in states else None

    def step(minutes):
        return home.step(read, NOW + timedelta(minutes=minutes))[0]

    assert step(0) == 0.0  # nothing on, nothing pressed yet
    states.update({devices.BATTERY: "5", devices.WATER_HEATING: "on", devices.DEHUMIDIFIER: "on"})
    assert step(60) == pytest.approx(5.0 + devices.WATER_KW + devices.DEHUMIDIFIER_KW)
    assert home.soc_kwh == pytest.approx(10.0) and home.water_c > 55.0  # full after one hour; the water warmer
    assert step(120) == pytest.approx(devices.WATER_KW + devices.DEHUMIDIFIER_KW)  # full: it takes nothing more
    states.update({devices.BATTERY: "-5", devices.WATER_HEATING: "off", devices.DEHUMIDIFIER: "off"})
    states[devices.CYCLES["washing_machine"]] = "2026-11-25T16:10:00+00:00"  # pressed
    assert step(180) == pytest.approx(-5.0 + 1.0)
    assert step(240) == pytest.approx(-4.0 + 1.0)  # down to the reserve: 1 kWh left; the cycle still runs
    assert step(300) == pytest.approx(0.0)  # at the reserve, and the cycle is over
    states[devices.HEAT_PUMP_RUNNING], before = "on", home.indoor_c
    assert step(360) == pytest.approx(devices.HEAT_PUMP_KW) and home.indoor_c > before


class FakeHttp:
    """Answers the onboarding calls of Home Assistant and records them."""

    def __init__(self, user_done=False, down=0, onboarded=False):
        self.paths, self.user_done, self.down, self.onboarded = [], user_done, down, onboarded

    def __call__(self, request, timeout):
        path = request.full_url.split("8123", 1)[1]
        if self.down:
            self.down -= 1
            raise URLError("connection refused")
        self.paths.append(path)
        if self.onboarded and path.startswith("/api/onboarding"):  # the onboarding API is gone once it is done
            raise HTTPError(request.full_url, 404, "Not Found", {}, None)
        answers = {
            "/api/onboarding": [{"step": "user", "done": self.user_done}],
            "/api/onboarding/users": {"auth_code": "code"},
            "/auth/token": {"access_token": "short-lived"},
        }
        return io.BytesIO(json.dumps(answers.get(path, {})).encode())


def test_onboarding_creates_the_owner_and_keeps_password_and_token(tmp_path):
    http, ha = FakeHttp(down=2), RecordingHomeAssistant()
    token = onboard("http://homeassistant:8123", tmp_path, opener=http, sleep=lambda s: None, websocket=lambda u, t: ha)
    assert token == "long-lived-token"
    assert http.paths[:3] == ["/api/onboarding", "/api/onboarding/users", "/auth/token"]
    assert "/api/onboarding/integration" in http.paths
    assert (tmp_path / "homeassistant").read_text() == token
    assert len((tmp_path / "homeassistant-password").read_text()) >= 20
    assert (tmp_path / "homeassistant").stat().st_mode & 0o077 == 0  # readable by its owner only
    # the next start uses the stored token
    assert onboard("http://homeassistant:8123", tmp_path, opener=FakeHttp(user_done=True)) == token


def test_an_owner_without_its_token_is_a_clear_error(tmp_path):
    with pytest.raises(OnboardingError, match="remove the homeassistant volume"):
        onboard("http://homeassistant:8123", tmp_path, opener=FakeHttp(user_done=True))
    with pytest.raises(OnboardingError, match="remove the homeassistant volume"):
        onboard("http://homeassistant:8123", tmp_path, opener=FakeHttp(onboarded=True), sleep=pytest.fail)


def test_a_home_assistant_already_onboarded_is_up_at_once(tmp_path):
    # HOUSE-126: /api/onboarding answers 404 after the onboarding; that is Home Assistant up, not still starting
    (tmp_path / "homeassistant").write_text("stored-token")
    http = FakeHttp(onboarded=True, down=1)
    slept = []
    assert onboard("http://homeassistant:8123", tmp_path, opener=http, sleep=slept.append) == "stored-token"
    assert slept == [5] and http.paths == ["/api/onboarding"]


def test_the_connector_takes_the_token_from_a_file(tmp_path):
    (tmp_path / "token").write_text("from-file\n")
    env = {"HA_TOKEN": "from-env", "HA_TOKEN_FILE": str(tmp_path / "token")}
    assert Settings.from_env(env).ha_token == "from-file"
    env["HA_TOKEN_FILE"] = str(Path(tmp_path / "missing"))
    assert Settings.from_env(env).ha_token == "from-env"


def test_series_are_compared_hour_by_hour():
    expected = series(2)
    found = dict(expected)
    end = FIRST + 48 * HOUR
    assert compare_series(found, expected, FIRST, end) == (48, 0, 0)
    found[FIRST + HOUR] += 0.01  # a unit or rounding error in the path
    del found[FIRST + 2 * HOUR]  # an hour lost on the way
    assert compare_series(found, expected, FIRST, end) == (47, 1, 1)
    assert not series_result("consumption", found, expected, FIRST, end).ok


def test_model_inputs_are_compared_by_feature_name():
    tz = ZoneInfo("America/New_York")
    expected = series(20)
    issues = [FIRST + 19 * 24 * HOUR]
    weather = weather_arrays([])
    largest = compare_features(dict(expected), expected, weather, tz, "consumption", issues)
    names = present("consumption", "24h", {"target", "weather", "irradiance", "outdoor_temperature"})
    assert set(largest) == set(names) and max(largest.values()) == 0.0
    shifted_hour = dict(expected)
    shifted_hour[FIRST + 18 * 24 * HOUR] = 2.5  # an hour stored one hour off would change the routine
    largest = compare_features(shifted_hour, expected, weather, tz, "consumption", issues)
    assert largest["hour_lag_24"] > 0 and largest["hour_sin"] == 0.0


def test_home_assistant_must_show_housemind_healthy():
    healthy = {
        "sensor.housemind_status": "ok",
        "sensor.housemind_data_age": "4",
        "sensor.housemind_forecast": "baseline",
        "sensor.housemind_saving": "0.42",
    }
    assert monitoring_result(healthy).ok
    assert not monitoring_result({**healthy, "sensor.housemind_data_age": "95"}).ok
    assert not monitoring_result({**healthy, "sensor.housemind_status": "problem"}).ok
    assert not recent_result("plan", None, NOW).ok
    assert recent_result("plan", "2026-11-25T13:00:00+00:00", NOW).ok
