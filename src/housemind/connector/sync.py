"""Bring the readings up to date with Home Assistant's statistics (D-11, D-25).

The first time a sensor is seen, its history comes from the hourly statistics, which Home Assistant keeps
forever; the recent days come from the 5-minute statistics, which it keeps for about ten days. After that,
each run asks only for the 5-minute statistics since the last one stored. The two never cover the same
time, so an hourly mean and a 5-minute mean are never stored for the same instant.

A Home Assistant whose history was imported (from another system, or the test home) has no 5-minute
statistics for the recent days either: there the hours without any 5-minute reading are taken from the
hourly statistics, once, when the sensor is new.
"""

from datetime import datetime, timedelta

from housemind.connector.homeassistant import PERIODS, statistics_to_readings
from housemind.connector.intervals import floor
from housemind.connector.readings import IngestReport, ingest, utc_text

HOUR = timedelta(hours=1)


def last_stored(db, sensors, source):
    """Latest time stored from ``source`` for each sensor, as text (None if nothing yet)."""
    rows = db.execute(
        f"SELECT sensor, MAX(ts) AS ts FROM readings WHERE source = ? AND sensor IN ({','.join('?' * len(sensors))})"  # noqa: S608 - only "?" placeholders are joined; values are bound parameters
        " GROUP BY sensor",
        (source, *sensors),
    ).fetchall()
    found = {r["sensor"]: r["ts"] for r in rows}
    return {s: found.get(s) for s in sensors}


def without_history(db, sensors):
    """Sensors whose history has not been asked to Home Assistant yet (new in the configuration)."""
    done = {r["sensor"] for r in db.execute("SELECT sensor FROM history_fetched")}
    return [s for s in sensors if s not in done]


def free_hours(db, readings):
    """The readings whose hour holds no reading of the same sensor yet."""
    free = []
    for r in readings:
        start = floor(r.ts, HOUR)
        taken = db.execute(
            "SELECT 1 FROM readings WHERE sensor = ? AND ts >= ? AND ts < ? LIMIT 1",
            (r.sensor, utc_text(start), utc_text(start + HOUR)),
        ).fetchone()
        if taken is None:
            free.append(r)
    return free


def merge(total, part):
    total.accepted += part.accepted
    total.replaced += part.replaced
    total.unchanged += part.unchanged
    total.covered_by_home_assistant += part.covered_by_home_assistant
    total.rejected.update(part.rejected)


def sync_readings(ha, db, config, now, history_days=365, recent_days=10):
    """Fetch what is missing; return the report and the earliest time that may have changed (or None)."""
    sensors = [sensor.source for _, sensor in config.sensors.all()]
    recent_start = floor(now - timedelta(days=recent_days), HOUR)
    report = IngestReport()
    changed_from = None

    new = without_history(db, sensors)
    if new:
        history_start = floor(now - timedelta(days=history_days), HOUR)
        result = ha.statistics(new, history_start, recent_start, "hour")
        merge(report, ingest(db, statistics_to_readings(result, config), config, PERIODS["hour"]))
        with db:
            db.executemany(
                "INSERT OR REPLACE INTO history_fetched (sensor, fetched_at) VALUES (?, ?)",
                [(s, utc_text(now)) for s in new],
            )
        changed_from = history_start

    last = last_stored(db, sensors, PERIODS["5minute"])
    known = [ts for ts in last.values() if ts is not None]
    if new or not known:
        since = recent_start
    else:
        # ask again for the last half hour: a 5-minute statistic can be written a little late. A sensor
        # without statistics in Home Assistant simply never appears, and does not hold the others back.
        since = max(recent_start, min(datetime.fromisoformat(ts) for ts in known) - timedelta(minutes=30))
    result = ha.statistics(sensors, since, now, "5minute")
    part = ingest(db, statistics_to_readings(result, config), config, PERIODS["5minute"])
    merge(report, part)
    if part.accepted or part.replaced:
        changed_from = since if changed_from is None else min(changed_from, since)

    if new:
        result = ha.statistics(new, recent_start, floor(now, HOUR), "hour")
        readings = free_hours(db, statistics_to_readings(result, config))
        part = ingest(db, readings, config, PERIODS["hour"])
        merge(report, part)
        if part.accepted:
            changed_from = recent_start if changed_from is None else min(changed_from, recent_start)
    return report, changed_from
