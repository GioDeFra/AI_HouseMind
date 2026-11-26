"""Quality of the data of each sensor, for the control page (D-38, D-40).

For every declared sensor, over the last days: the share of hours with a valid value, the longest gap, the
hours a rule of the data contract refused (with the rule), the faults the user annotated and the newest reading.
"""

from collections import Counter
from datetime import timedelta

from housemind.common.times import floor, utc_text

HOUR = timedelta(hours=1)


def sensor_quality(db, role, sensor, since, until):
    rows = db.execute(
        "SELECT start, value, invalidated_by FROM intervals WHERE sensor = ? AND resolution = '1h'"
        " AND start >= ? AND start < ?",
        (sensor.source, utc_text(since), utc_text(until)),
    ).fetchall()
    valid = {r["start"] for r in rows if r["value"] is not None}
    expected = int((until - since) / HOUR)
    from_text = {utc_text(since + k * HOUR) for k in range(expected)}
    faults = db.execute(
        "SELECT COUNT(*) FROM annotations WHERE kind = 'fault' AND sensor = ? AND start < ? AND end > ?",
        (sensor.source, utc_text(until), utc_text(since)),
    ).fetchone()[0]
    days = []
    for k in range(int((until - since) / timedelta(days=1))):
        day = since + timedelta(days=k)
        hours = {utc_text(day + h * HOUR) for h in range(24)}
        days.append(round(len(hours & valid) / 24, 2))
    return {
        "sensor": sensor.source,
        "role": role,
        "kind": str(sensor.kind),
        "unit": sensor.unit,
        "coverage": round(len(valid & from_text) / expected, 3) if expected else None,
        "longest_gap_h": longest_gap(valid, from_text),
        "refused": dict(Counter(r["invalidated_by"] for r in rows if r["invalidated_by"])),
        "faults": faults,
        "newest": db.execute("SELECT MAX(ts) FROM readings WHERE sensor = ?", (sensor.source,)).fetchone()[0],
        "days": days,
    }


def longest_gap(valid, hours):
    """Longest run of hours without a valid value, in hours."""
    longest = run = 0
    for hour in sorted(hours):
        run = 0 if hour in valid else run + 1
        longest = max(longest, run)
    return longest


def quality(db, config, now, days=7):
    until = floor(now, HOUR)
    since = until - timedelta(days=days)
    return [sensor_quality(db, role, sensor, since, until) for role, sensor in config.sensors.all()]


def training_days(db, since, until, without=None):
    """Days with hourly data, optionally leaving out an annotated period: the effect of an annotation (D-40)."""
    rows = db.execute(
        "SELECT DISTINCT start FROM intervals WHERE resolution = '1h' AND value IS NOT NULL AND start >= ? AND start < ?",
        (utc_text(since), utc_text(until)),
    ).fetchall()
    hours = [r["start"] for r in rows]
    if without is not None:
        start, end = utc_text(without[0]), utc_text(without[1])
        hours = [h for h in hours if not start <= h < end]
    return len({h[:10] for h in hours})
