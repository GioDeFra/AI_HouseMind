"""End-to-end check of HouseMind on the test home (HOUSE-82).

The test home replays a known dataset, so the right answer is known and the whole path can be checked
against it, not only that something arrives:

1. the hourly series the connector builds from Home Assistant equal the dataset, every hour;
2. the forecaster's copy, received through MQTT, equals it too;
3. the model inputs computed on that copy equal those computed on the dataset read directly, column by
   column and by name, so a feature added later is checked without changing this file;
4. forecasts and a plan are recent, and Home Assistant shows HouseMind's sensors with no problem.

It reads the services' databases (read only) and asks Home Assistant, and waits until everything holds or
the time is up. Run inside the test home: docker compose ... run --rm check
"""

import json
import logging
import math
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.request import Request, urlopen

import numpy as np

from housemind.common.times import floor, utc_text
from housemind.connector.series import consumption, production
from housemind.forecaster.data import KIND, Home, build_inputs, observations, weather_table
from housemind.forecaster.features import HOUR, present, table

log = logging.getLogger(__name__)

TOLERANCE_KW = 1e-6  # the values cross Home Assistant as floats: only rounding may differ
FEATURE_TOLERANCE = 1e-9
FEATURE_DAYS = 14  # issue times compared, every 6 hours over the last two weeks of history
RECENT = timedelta(hours=2)
MAX_DATA_AGE_MIN = 30
SERIES = {"consumption": consumption, "pv": production}


@dataclass
class Result:
    name: str
    ok: bool
    detail: str


def read_only(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def shifted(series, shift):
    return {t + shift: v for t, v in series.items()}


def compare_series(found, expected, start, end):
    """(compared, different, missing) over the hours in [start, end) where the dataset has a value."""
    compared = different = missing = 0
    for t, value in expected.items():
        if value is None or not start <= t < end:
            continue
        got = found.get(t)
        if got is None:
            missing += 1
            continue
        compared += 1
        if abs(got - value) > TOLERANCE_KW:
            different += 1
    return compared, different, missing


def series_result(name, found, expected, start, end):
    compared, different, missing = compare_series(found, expected, start, end)
    ok = compared > 0 and different == 0 and missing == 0
    return Result(name, ok, f"{compared} hours equal, {different} different, {missing} missing")


def connector_series(db, config, quantity, start, end):
    points = SERIES[quantity](db, config, "1h", utc_text(start), utc_text(end))
    return {datetime.fromisoformat(p.start): p.kw for p in points}


def feature_table(obs, weather, home, quantity, issues):
    start, end = min(issues) - timedelta(days=35), max(issues) + 25 * HOUR
    inputs = build_inputs(home, {"target": obs}, weather, start, end, HOUR, 24)
    return table(KIND[quantity], "24h", inputs, np.array([inputs.position(t) for t in issues]), training=False)


def compare_features(obs_found, obs_expected, weather, home, quantity, issues):
    """{feature: largest difference} between the inputs computed on the two series (NaN equals NaN).

    The features are compared by name, whatever the module computes for this home (D-55).
    """
    home = Home.of(home)
    names = present(KIND[quantity], "24h", home.sources())
    largest = dict.fromkeys(names, 0.0)
    a = feature_table(obs_found, weather, home, quantity, issues)
    b = feature_table(obs_expected, weather, home, quantity, issues)
    for name in names:
        x, y = a[name], b[name]
        if not np.array_equal(np.isnan(x), np.isnan(y)):
            largest[name] = math.inf
            continue
        both = ~np.isnan(x)
        if both.any():
            largest[name] = max(largest[name], float(np.max(np.abs(x[both] - y[both]))))
    return largest


def home_assistant_states(base_url, token, entities, opener=urlopen):
    found = {}
    for entity in entities:
        request = Request(  # noqa: S310 - the test home's own address
            f"{base_url.rstrip('/')}/api/states/{entity}", headers={"Authorization": f"Bearer {token}"}
        )
        if not request.full_url.startswith(("http://", "https://")):
            raise ValueError("Home Assistant address must be http or https")
        try:
            with opener(request, timeout=10) as response:
                found[entity] = json.load(response)["state"]
        except OSError:
            found[entity] = None
    return found


def monitoring_result(states):
    age = states.get("sensor.housemind_data_age")
    problems = []
    if states.get("sensor.housemind_status") != "ok":
        problems.append(f"status {states.get('sensor.housemind_status')}")
    if age is None or not age.isdigit() or int(age) > MAX_DATA_AGE_MIN:
        problems.append(f"data age {age}")
    if states.get("sensor.housemind_forecast") in (None, "none"):
        problems.append("no forecast in use")
    if states.get("sensor.housemind_saving") in (None, "unknown"):
        problems.append("no plan")
    return Result("Home Assistant sensors", not problems, "; ".join(problems) or "status ok, data fresh")


def recent_result(name, latest, now):
    if latest is None:
        return Result(name, False, "none yet")
    when = datetime.fromisoformat(latest)
    return Result(name, now - when <= RECENT, f"latest {utc_text(when)}")


def check_once(settings, config, dataset, replay_state, states, now):
    """Every check, once; ``dataset`` is {quantity: {start: kW}} in the dataset's own time."""
    shift = timedelta(hours=replay_state["shift_hours"])
    history_until = datetime.fromisoformat(replay_state["history_until"])
    since = max(floor(now - timedelta(days=settings.history_days), HOUR), min(dataset["consumption"]) + shift)
    connector = read_only(settings.database("connector"))
    forecaster = read_only(settings.database("forecaster"))
    planner = read_only(settings.database("planner"))
    results = []
    live = connector.execute("SELECT MAX(ts) FROM readings WHERE source = 'ha_statistics_5min'").fetchone()[0]
    results.append(Result("live readings", live is not None, f"latest 5-minute statistic {live}"))
    quantities = ["consumption", "pv"] if config.sensors.pv else ["consumption"]
    weather = weather_table(forecaster)
    issues = [history_until - k * 6 * HOUR for k in range(FEATURE_DAYS * 4)]
    for quantity in quantities:
        expected = shifted(dataset[quantity], shift)
        found = connector_series(connector, config, quantity, since, history_until)
        results.append(series_result(f"{quantity}: connector series", found, expected, since, history_until))
        copy = observations(forecaster, quantity)
        results.append(series_result(f"{quantity}: forecaster copy", copy, expected, since, history_until))
        largest = compare_features(copy, expected, weather, config, quantity, issues)
        worst = max(largest, key=largest.get)
        ok = largest[worst] <= FEATURE_TOLERANCE
        detail = f"{len(largest)} features at {len(issues)} issue times, largest difference {largest[worst]:.1e}"
        results.append(Result(f"{quantity}: model inputs", ok, detail if ok else f"{detail} ({worst})"))
        latest = forecaster.execute("SELECT MAX(issued_at) FROM forecasts WHERE quantity = ?", (quantity,))
        results.append(recent_result(f"{quantity}: forecasts", latest.fetchone()[0], now))
    results.append(recent_result("plan", planner.execute("SELECT MAX(computed_at) FROM plans").fetchone()[0], now))
    results.append(monitoring_result(states))
    for db in (connector, forecaster, planner):
        db.close()
    return results


def run_check(settings, config, dataset, state_path, token, timeout_s, clock=lambda: datetime.now(UTC)):
    """Check until everything holds or ``timeout_s`` has passed; return the last results."""
    deadline = time.monotonic() + timeout_s
    entities = ["sensor.housemind_status", "sensor.housemind_data_age", "sensor.housemind_forecast"]
    entities.append("sensor.housemind_saving")
    while True:
        results = None
        try:
            replay_state = json.loads(state_path.read_text())
            states = home_assistant_states(settings.ha_url, token, entities)
            results = check_once(settings, config, dataset, replay_state, states, clock())
        except (OSError, sqlite3.Error, ValueError, KeyError) as e:
            results = [Result("services ready", False, str(e))]
        if all(r.ok for r in results) or time.monotonic() > deadline:
            return results
        log.info("waiting: %s", ", ".join(r.name for r in results if not r.ok))
        time.sleep(20)


def report(results):
    width = max(len(r.name) for r in results)
    for r in results:
        print(f"{'PASS' if r.ok else 'FAIL'}  {r.name:{width}}  {r.detail}")
    return all(r.ok for r in results)
