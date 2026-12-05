"""Regular intervals at 15 minutes and 1 hour, built from the stored readings (data contract, Confluence page 10).

Each declared sensor gets one row per interval of the grid, even without data (T6). An interval starts at
its time (T2) and is built only once it has ended (T3). Units are normalised: power in W, energy in kWh.
Invalid readings become missing (Q1) for that sensor only (Q2), and the rule that invalidated a value is
kept on the interval (Q6). Raw readings are never changed (Q7): the intervals can always be rebuilt.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from housemind.common import metrics
from housemind.common.config import Kind
from housemind.common.times import floor, utc_text
from housemind.common.units import to_celsius
from housemind.connector.rules import broken_rule

RESOLUTIONS = {"15min": timedelta(minutes=15), "1h": timedelta(hours=1)}
MIN_COVERAGE = 0.8  # A2

# Time a reading stands for, by source. States have no fixed step: it is read from the data. A file's step is the
# one found (or chosen) when it was imported (HOUSE-126), so its readings never mix with the states around them.
STEP = {"ha_statistics_5min": timedelta(minutes=5), "ha_statistics_hour": timedelta(hours=1)}
DEFAULT_STEP = timedelta(minutes=1)

# Factors to the units the intervals are kept in.
TO_W = {"W": 1.0, "kW": 1000.0}
TO_KWH = {"Wh": 0.001, "kWh": 1.0}


@dataclass
class IntervalsReport:
    built: int = 0
    invalid_readings: dict = field(default_factory=lambda: defaultdict(Counter))
    invalid_intervals: dict = field(default_factory=lambda: defaultdict(Counter))


def normalise(kind, value, unit):
    if value is None:
        return None
    if kind == Kind.POWER:
        return value * TO_W[unit]
    if kind in (Kind.COUNTER, Kind.ENERGY):
        return value * TO_KWH[unit]
    if kind == Kind.TEMPERATURE and unit == "°F":  # a home on the imperial system (HOUSE-145)
        return to_celsius(value)
    return value


def load(db, sensor, since, until):
    rows = db.execute(
        "SELECT r.ts, r.value, r.unit, r.source, i.step_s FROM readings r LEFT JOIN imports i ON i.id = r.import_id"
        " WHERE r.sensor = ? AND r.ts >= ? AND r.ts < ? ORDER BY r.ts",
        (sensor, utc_text(since), utc_text(until)),
    ).fetchall()
    return [
        (
            datetime.fromisoformat(r["ts"]),
            r["value"],
            r["unit"],
            r["source"],
            r["step_s"] and timedelta(seconds=r["step_s"]),
        )
        for r in rows
    ]


def typical_step(times):
    gaps = [b - a for a, b in zip(times, times[1:], strict=False) if b > a]
    return median(gaps) if gaps else DEFAULT_STEP


def spans(readings, resolution):
    """(start, end, value, rule) of each reading; readings coarser than the resolution are left out, so an hourly
    file never fills the 15-minute intervals."""
    free = [ts for ts, _, _, source, _, known in readings if source not in STEP and known is None]
    step_free = typical_step(free)
    out = []
    for ts, value, _, source, rule, known in readings:
        step = STEP.get(source) or known or step_free
        if step <= resolution:
            out.append((ts, ts + step, value, rule))
    return out


def mean_interval(items, start, end):
    """Time-weighted mean of the valid values and the share of [start, end) they cover."""
    total = end - start
    covered = timedelta(0)
    weighted = 0.0
    for a, b, value in items:
        overlap = min(b, end) - max(a, start)
        if overlap > timedelta(0) and value is not None:
            covered += overlap
            weighted += value * overlap.total_seconds()
    coverage = min(covered / total, 1.0)
    return (weighted / covered.total_seconds() if covered else None), coverage


def counter_steps(points, max_gap):
    """Energy between consecutive counter readings: (start, end, kWh, rule).

    A negative step is a reset to zero, so the energy is the new value. A step over a gap longer than
    ``max_gap`` cannot be placed in time and invalidates the interval it ends in (A3).
    """
    steps = []
    for (t0, v0), (t1, v1) in zip(points, points[1:], strict=False):
        if v0 is None or v1 is None:
            continue
        if t1 - t0 > max_gap:
            steps.append((t0, t1, None, "A3"))
            continue
        steps.append((t0, t1, v1 if v1 < v0 else v1 - v0, None))
    return steps


def faults(db, sensor, since, until):
    """Periods the user marked as a fault of this sensor, or of every sensor (D-40)."""
    rows = db.execute(
        "SELECT start, end FROM annotations WHERE kind = 'fault' AND (sensor = ? OR sensor IS NULL)"
        " AND start < ? AND end > ?",
        (sensor, utc_text(until), utc_text(since)),
    ).fetchall()
    return [(datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])) for r in rows]


def build_sensor(db, role, sensor, resolution, since, until, report):
    step = RESOLUTIONS[resolution]
    marked = faults(db, sensor.source, since, until)
    margin = max(step, STEP["ha_statistics_hour"])
    checked = []
    # readings just after the end close the last counter step of the period
    for ts, value, unit, source, known in load(db, sensor.source, since - margin, until + margin):
        value = normalise(sensor.kind, value, unit)
        rule = broken_rule(sensor.kind, role, value)
        if rule:
            report.invalid_readings[sensor.source][rule] += 1
            value = None
        checked.append((ts, value, unit, source, rule, known))
    items = spans(checked, step)
    if sensor.kind == Kind.COUNTER:
        points = [(a, value) for a, _, value, _ in items]
        items = counter_steps(points, max_gap=2 * typical_step([t for t, _ in points]))

    rows = []
    start = floor(since, step)
    while start + step <= until:
        end = start + step
        inside = [(a, b, v, rule) for a, b, v, rule in items if b > start and a < end]
        if sensor.kind == Kind.COUNTER:
            value, coverage = energy_in(inside, start, end)
            # a counter step over a gap that ends here cannot be placed in time (A3)
            rule = "A3" if any(r == "A3" and start < b <= end for _, b, _, r in inside) else None
        else:
            value, coverage = mean_interval([(a, b, v) for a, b, v, _ in inside], start, end)
            if sensor.kind == Kind.ENERGY and value is not None:
                value = sum(v for a, _, v, _ in inside if v is not None and start <= a < end)
            rule = None
        if any(a < end and b > start for a, b in marked):
            rule = "fault"
        if rule is None and coverage < MIN_COVERAGE:
            # name the value rule that removed readings here, if any; otherwise the data were missing (A2)
            removed = Counter(r for *_, r in inside if r)
            rule = removed.most_common(1)[0][0] if removed else "A2"
        if rule:
            value = None
            report.invalid_intervals[sensor.source][rule] += 1
            metrics.INVALID_INTERVALS.labels(rule).inc()
        rows.append((sensor.source, resolution, utc_text(start), role, str(sensor.kind), value, coverage, rule))
        start = end
    return rows


def energy_in(steps, start, end):
    """Energy of the counter steps in [start, end), each split by its overlap, and the covered share."""
    total = end - start
    covered = timedelta(0)
    energy = 0.0
    for a, b, kwh, _ in steps:
        overlap = min(b, end) - max(a, start)
        if overlap <= timedelta(0) or kwh is None:
            continue
        covered += overlap
        energy += kwh * (overlap / (b - a))
    return (energy if covered else None), min(covered / total, 1.0)


def build_intervals(db, config, resolution, since, until):
    """Rebuild the intervals of every declared sensor between ``since`` and ``until`` (only ended ones, T3)."""
    report = IntervalsReport()
    rows = []
    for role, sensor in config.sensors.all():
        rows += build_sensor(db, role, sensor, resolution, since, until, report)
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO intervals (sensor, resolution, start, role, kind, value, coverage, invalidated_by)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    report.built = len(rows)
    return report
