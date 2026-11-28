"""Replay of a recorded home in Home Assistant: its past as statistics, then live readings hour by hour.

The dataset is moved forward by whole weeks, so that the hour of the day and the day of the week stay the
same (D-18) and at least the last ``live_days`` of the data fall from now on. Everything before the current hour is
imported once as long-term statistics, the history a real home would have. From the current hour on, the
replay writes each sensor's state, as the sensor would, and Home Assistant builds its own 5-minute and hourly
statistics from it. The shift is kept in a small file, so a restart goes on from where it was.

The sensors are the ones the home file declares for consumption and production, as power in W or kW. With
``devices`` (devices.TestDevices, HOUSE-121) the replay also reads the entities HouseMind commands and adds their
power to the recorded consumption, and writes the temperatures their thermostats read.
"""

import json
import logging
import time
from datetime import UTC, datetime, timedelta

from housemind.common.config import Kind
from housemind.common.times import floor, utc_text

log = logging.getLogger(__name__)

HOUR = timedelta(hours=1)
WEEK = timedelta(days=7)
CHUNK = timedelta(days=30)  # statistics sent per message
EVERY = timedelta(minutes=5)  # the state is written again, in case Home Assistant restarted
TO_UNIT = {"W": 1000.0, "kW": 1.0}  # the dataset is in kW
MEAN_ARITHMETIC = 1  # StatisticMeanType in Home Assistant


class ReplayError(RuntimeError):
    pass


def sensors_to_replay(config, load, pv):
    """[(sensor, series)] from the home file: consumption and the first PV sensor."""
    pairs = [(config.sensors.consumption, load)]
    if pv and config.sensors.pv:
        pairs.append((config.sensors.pv[0], pv))
    for sensor, _ in pairs:
        if not hasattr(sensor, "kind") or sensor.kind != Kind.POWER:
            raise ReplayError("the test home replays power sensors: declare consumption and pv with kind power")
    return pairs


def choose_shift(first, end, live_days, now):
    """Whole weeks that bring the start of the last ``live_days`` of the data to now or the week after."""
    cutoff = max(end - timedelta(days=live_days), first)
    return -((cutoff - floor(now, HOUR)) // WEEK) * WEEK


def load_shift(path, first, end, live_days, now):
    """The shift in use, or a new one if there is none for this dataset."""
    if path.exists():
        saved = json.loads(path.read_text())
        if saved["first"] == utc_text(first) and saved["end"] == utc_text(end):
            return timedelta(hours=saved["shift_hours"]), saved.get("history_until")
    shift = choose_shift(first, end, live_days, now)
    return shift, None


def save_shift(path, first, end, shift, history_until):
    state = {
        "first": utc_text(first),
        "end": utc_text(end),
        "shift_hours": shift // HOUR,
        "history_until": utc_text(history_until),
    }
    path.write_text(json.dumps(state))


def metadata(sensor):
    return {
        "has_sum": False,
        "mean_type": MEAN_ARITHMETIC,
        "name": sensor.source.split(".", 1)[-1].replace("_", " ").capitalize(),
        "source": "recorder",
        "statistic_id": sensor.source,
        "unit_class": "power",
        "unit_of_measurement": sensor.unit,
    }


def history_rows(series, shift, until, unit):
    """Hourly statistics of the hours before ``until`` (shifted time); missing hours are left out."""
    factor = TO_UNIT[unit]
    rows = []
    for t in sorted(series):
        start = t + shift
        if start >= until:
            break
        if series[t] is not None:
            value = series[t] * factor
            rows.append({"start": start.isoformat(), "mean": value, "min": value, "max": value})
    return rows


def import_history(ha, pairs, shift, until):
    """Send the past of every sensor as long-term statistics; return the last hour sent for each one."""
    last = {}
    for sensor, series in pairs:
        rows = history_rows(series, shift, until, sensor.unit)
        for i in range(0, len(rows), CHUNK // HOUR):
            chunk = rows[i : i + CHUNK // HOUR]
            ha.call("recorder/import_statistics", metadata=metadata(sensor), stats=chunk)
        if rows:
            last[sensor.source] = datetime.fromisoformat(rows[-1]["start"])
        log.info("%s: %d hours of history sent", sensor.source, len(rows))
    return last


def wait_until_stored(ha, last, sleep=time.sleep, timeout_s=600):
    """Wait for the recorder to write what was sent: it works through a queue, in order, after answering."""
    waited = 0
    for sensor, start in last.items():
        while not ha.statistics([sensor], start, start + HOUR, "hour").get(sensor):
            if waited >= timeout_s:
                raise ReplayError(f"{sensor}: Home Assistant has not stored the history after {timeout_s} s")
            sleep(2)
            waited += 2


def state_of(sensor, series, shift, now, extra_kw=0.0):
    """The state body of a sensor for the hour that contains ``now``, plus ``extra_kw`` of commanded devices."""
    value = series.get(floor(now, HOUR) - shift)
    state = "unavailable" if value is None else f"{(value + extra_kw) * TO_UNIT[sensor.unit]:.1f}"
    attributes = {
        "unit_of_measurement": sensor.unit,
        "device_class": "power",
        "state_class": "measurement",
        "friendly_name": metadata(sensor)["name"],
    }
    return {"state": state, "attributes": attributes}


def replay(
    ha_factory,
    post,
    pairs,
    state_path,
    live_days=28,
    clock=lambda: datetime.now(UTC),
    sleep=time.sleep,
    devices=None,
    read=None,
):
    """Import what is missing of the past, then write the live readings until the data are over."""
    times = sorted({t for _, series in pairs for t in series})
    first, end = times[0], times[-1] + HOUR
    now = clock()
    shift, history_until = load_shift(state_path, first, end, live_days, now)
    current = floor(now, HOUR)
    if history_until != utc_text(current):
        with ha_factory() as ha:
            wait_until_stored(ha, import_history(ha, pairs, shift, current), sleep)
        save_shift(state_path, first, end, shift, current)  # from here the test home counts as ready
    log.info("live from %s; data until %s", utc_text(current), utc_text(end + shift))
    while (now := clock()) < end + shift:
        extra_kw, sensors = devices.step(read, now) if devices is not None else (0.0, {})
        for i, (sensor, series) in enumerate(pairs):  # the first is the consumption
            post(sensor.source, state_of(sensor, series, shift, now, extra_kw if i == 0 else 0.0))
        for entity, body in sensors.items():
            post(entity, body)
        sleep(max((floor(now, EVERY) + EVERY - clock()).total_seconds(), 1))
    log.info("the dataset is over: remove the test home volumes to start again")
