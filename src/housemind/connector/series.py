"""Series by role, built from the intervals: what the forecasts read.

Every series is the mean power over the interval, in kW, whatever the kind of the sensors behind it, so that
power and energy sensors can be added together. Consumption follows the configuration (C1): a measured
sensor, the sum of the submeters or the balance grid import + PV - grid export. The non-controllable part
is consumption minus the measured devices HouseMind plans (D-42): no hand-made accounting map.
"""

from dataclasses import dataclass

from housemind.common.config import Derived, Kind
from housemind.connector.intervals import RESOLUTIONS


@dataclass(frozen=True)
class Point:
    start: str
    kw: float | None
    complete: bool = True


def interval_kw(kind, value, hours):
    if value is None:
        return None
    if kind == Kind.POWER:
        return value / 1000.0
    if kind in (Kind.COUNTER, Kind.ENERGY):
        return value / hours
    raise ValueError(f"a {kind} sensor cannot be part of a consumption (S4)")


def sensor_kw(db, sensor, resolution, since, until):
    """{start: kW} of one sensor; missing intervals map to None."""
    hours = RESOLUTIONS[resolution].total_seconds() / 3600
    rows = db.execute(
        "SELECT start, value FROM intervals WHERE sensor = ? AND resolution = ? AND start >= ? AND start < ?",
        (sensor.source, resolution, since, until),
    ).fetchall()
    return {r["start"]: interval_kw(sensor.kind, r["value"], hours) for r in rows}


def grid(db, resolution, since, until):
    rows = db.execute(
        "SELECT DISTINCT start FROM intervals WHERE resolution = ? AND start >= ? AND start < ? ORDER BY start",
        (resolution, since, until),
    ).fetchall()
    return [r["start"] for r in rows]


def total(parts, starts, require_all):
    """Sum of the parts at each start. With ``require_all`` one missing part makes the sum missing;
    otherwise a partial sum is kept and marked incomplete (C3), and only no part at all is missing (C2)."""
    points = []
    for start in starts:
        values = [part.get(start) for part in parts]
        known = [v for v in values if v is not None]
        if not known or (require_all and len(known) < len(values)):
            points.append(Point(start, None, False))
        else:
            points.append(Point(start, sum(known), len(known) == len(values)))
    return points


def consumption(db, config, resolution, since, until):
    """Consumption of the home in kW at each interval, as the configuration defines it (C1)."""
    sensors = config.sensors
    starts = grid(db, resolution, since, until)

    def kw(sensor):
        return sensor_kw(db, sensor, resolution, since, until)

    if not isinstance(sensors.consumption, Derived):
        return total([kw(sensors.consumption)], starts, require_all=True)
    if sensors.consumption.from_ == "submeters":
        return total([kw(s) for s in sensors.submeters], starts, require_all=False)
    # balance: every term is needed, a missing one is not zero (Q1)
    parts = [kw(sensors.grid_import), *(kw(s) for s in sensors.pv)]
    if sensors.grid_export:
        parts.append({start: None if v is None else -v for start, v in kw(sensors.grid_export).items()})
    return total(parts, starts, require_all=True)


def production(db, config, resolution, since, until):
    """Solar production in kW: the sum of the inverters, all of them needed. Empty without solar panels."""
    if not config.sensors.pv:
        return []
    starts = grid(db, resolution, since, until)
    parts = [sensor_kw(db, s, resolution, since, until) for s in config.sensors.pv]
    return total(parts, starts, require_all=True)


def non_controllable(db, config, resolution, since, until):
    """Consumption minus the measured devices HouseMind plans (D-42), in kW."""
    declared = {sensor.source: sensor for _, sensor in config.sensors.all()}
    planned = []
    for device in config.devices:
        power = [device.power] if isinstance(device.power, str) else device.power or []
        planned += [declared[p] for p in power]
    whole = consumption(db, config, resolution, since, until)
    devices = [sensor_kw(db, s, resolution, since, until) for s in planned]
    points = []
    for point in whole:
        parts = [d.get(point.start) for d in devices]
        if point.kw is None or any(p is None for p in parts):
            points.append(Point(point.start, None, False))
        else:
            points.append(Point(point.start, point.kw - sum(parts), point.complete))
    return points


def heat_pump_sensors(config):
    """The power sensors of the heat pump, if the home declares them (D-60)."""
    declared = {sensor.source: sensor for _, sensor in config.sensors.all()}
    found = []
    for device in config.devices:
        if device.kind == "heat_pump":
            power = [device.power] if isinstance(device.power, str) else device.power or []
            found += [declared[p] for p in power]
    return found


def heat_pump(db, config, resolution, since, until):
    """Power of the heat pump in kW, all its sensors needed. Empty without a sensor of its own."""
    sensors = heat_pump_sensors(config)
    if not sensors:
        return []
    starts = grid(db, resolution, since, until)
    return total([sensor_kw(db, s, resolution, since, until) for s in sensors], starts, require_all=True)


def indoor(role):
    """Indoor temperature (°C) or humidity (%), as the mean over each interval; empty without the sensor."""

    def build(db, config, resolution, since, until):
        sensor = getattr(config.sensors, role)
        if sensor is None:
            return []
        rows = db.execute(
            "SELECT start, value FROM intervals WHERE sensor = ? AND resolution = ? AND start >= ? AND start < ?"
            " ORDER BY start",
            (sensor.source, resolution, since, until),
        ).fetchall()
        return [Point(r["start"], r["value"], r["value"] is not None) for r in rows]

    return build


def device_power(device):
    """Power of one device in kW from its own sensors, all of them needed (D-69); empty without a sensor."""

    def build(db, config, resolution, since, until):
        declared = {sensor.source: sensor for _, sensor in config.sensors.all()}
        power = [device.power] if isinstance(device.power, str) else device.power or []
        if not power:
            return []
        starts = grid(db, resolution, since, until)
        return total([sensor_kw(db, declared[p], resolution, since, until) for p in power], starts, require_all=True)

    return build
