"""Ingestion of readings, whatever their source: Home Assistant, a CSV file or the simulator.

Every source turns its data into Reading objects and calls ingest(). Only structural problems are refused
here (T1, undeclared sensors, units that do not fit the kind); values are kept as they arrive (Q7) and the
value rules (rules.py) are applied when the intervals are built.
"""

import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from housemind.common import metrics
from housemind.common.config import UNITS, Kind
from housemind.common.times import utc_text

# Home Assistant measures inside the home, so where it overlaps a file of past readings it wins (D-31).
HOME_ASSISTANT = {"ha_statistics_5min", "ha_statistics_hour", "ha_state"}
SOURCES = HOME_ASSISTANT | {"dataset", "simulator"}


@dataclass(frozen=True)
class Reading:
    sensor: str
    ts: datetime
    value: float | None
    unit: str


@dataclass
class IngestReport:
    accepted: int = 0
    replaced: int = 0
    unchanged: int = 0
    covered_by_home_assistant: int = 0
    rejected: Counter = field(default_factory=Counter)

    @property
    def total_rejected(self):
        return sum(self.rejected.values())


# Plausible values of the state sensors (HOUSE-108): a charge outside them, or a tank colder than tap water or hotter
# than boiling, is a broken sensor, not a state to plan from. A kWh charge is checked against the battery later.
RANGES = {
    (Kind.STATE_OF_CHARGE, "%"): (0.0, 100.0),
    (Kind.STATE_OF_CHARGE, "kWh"): (0.0, 1000.0),
    (Kind.TEMPERATURE, "°C"): (-40.0, 100.0),
    (Kind.TEMPERATURE, "°F"): (-40.0, 212.0),
}


def to_number(raw):
    """A reading's value as a float; non-numeric states (unavailable, unknown, '') become None."""
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def problem(reading, declared):
    """Why a reading cannot be stored, or None."""
    sensor = declared.get(reading.sensor)
    if sensor is None:
        return "undeclared_sensor"
    if reading.ts.tzinfo is None:
        return "T1"
    if reading.unit not in UNITS[sensor.kind]:
        return "unit"
    low, high = RANGES.get((sensor.kind, reading.unit), (-math.inf, math.inf))
    value = to_number(reading.value)
    if value is not None and not low <= value <= high:
        return "range"
    return None


def ingest(db, readings, config, source, import_id=None):
    """Store ``readings`` from ``source`` and return what happened to them.

    A reading for a sensor and time already stored is skipped when equal. When it differs, Home Assistant
    replaces a file or the simulator (D-31); in every other case the stored reading stays (Q7) and the new
    one is refused as a conflict (T1).
    """
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}")
    declared = {sensor.source: sensor for _, sensor in config.sensors.all()}
    report = IngestReport()
    seen = set()
    with db:
        for reading in readings:
            why = problem(reading, declared)
            ts = None if why else utc_text(reading.ts)
            if why is None and (reading.sensor, ts) in seen:
                why = "T1"
            if why:
                report.rejected[why] += 1
                continue
            seen.add((reading.sensor, ts))
            value = to_number(reading.value)
            stored = db.execute(
                "SELECT value, unit, source FROM readings WHERE sensor = ? AND ts = ?", (reading.sensor, ts)
            ).fetchone()
            if stored is None:
                db.execute(
                    "INSERT INTO readings (sensor, ts, value, unit, source, import_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (reading.sensor, ts, value, reading.unit, source, import_id),
                )
                report.accepted += 1
            elif (stored["value"], stored["unit"]) == (value, reading.unit):
                report.unchanged += 1
            elif source in HOME_ASSISTANT and stored["source"] not in HOME_ASSISTANT:
                db.execute(
                    "UPDATE readings SET value = ?, unit = ?, source = ?, import_id = NULL WHERE sensor = ? AND ts = ?",
                    (value, reading.unit, source, reading.sensor, ts),
                )
                report.replaced += 1
            elif stored["source"] in HOME_ASSISTANT and source not in HOME_ASSISTANT:
                report.covered_by_home_assistant += 1
            else:
                report.rejected["T1"] += 1
    record(report, source)
    return report


def record(report, source):
    for outcome, count in (
        ("accepted", report.accepted),
        ("replaced", report.replaced),
        ("unchanged", report.unchanged),
    ):
        if count:
            metrics.READINGS.labels(source, outcome).inc(count)
    for reason, count in report.rejected.items():
        metrics.READINGS.labels(source, f"rejected_{reason}").inc(count)
