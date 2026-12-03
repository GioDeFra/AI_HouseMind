"""The power of the home now, for the pages: consumption, solar production and each device (HOUSE-150).

The newest reading of each power sensor, if it is recent: Home Assistant gives the five-minute statistics, so "now"
is the last few minutes. A device or a total whose sensors have not all read recently is left out, never guessed;
energy counters are left out too, since one reading of them is not a power.
"""

from datetime import timedelta

from housemind.common.config import Derived, Kind, Sensor
from housemind.connector.state import newest

FRESH = timedelta(minutes=20)  # a five-minute statistic arrives a few minutes late


def power_kw(db, sensors, now):
    """(kW, time of the oldest reading) of the sum of the sensors, or None when one of them has no recent power."""
    if not sensors or any(s is None or s.kind != Kind.POWER for s in sensors):
        return None
    reads = [newest(db, s, now, FRESH) for s in sensors]
    if not all(reads):
        return None
    return sum(r[1] for r in reads) / 1000, min(r[0] for r in reads)


def live(db, config, now):
    """{"consumption", "pv": kW or None, "devices": {id: kW}, "at": time of the oldest reading used, or None}."""
    sensors = config.sensors
    declared = {s.source: s for _, s in sensors.all()}
    found, times = {"devices": {}}, []

    def keep(read):
        if read is None:
            return None
        times.append(read[1])
        return round(read[0], 3)

    found["pv"] = keep(power_kw(db, sensors.pv, now))
    use = sensors.consumption
    if isinstance(use, Sensor):
        found["consumption"] = keep(power_kw(db, [use], now))
    elif isinstance(use, Derived) and use.from_ == "submeters":
        found["consumption"] = keep(power_kw(db, sensors.submeters, now))
    else:  # the balance: what comes from the grid and the sun, less what goes back to the grid
        grid_in = power_kw(db, [sensors.grid_import], now)
        grid_out = power_kw(db, [sensors.grid_export], now) if sensors.grid_export else (0.0, now)
        sun = power_kw(db, sensors.pv, now) if sensors.pv else (0.0, now)
        both = grid_in and grid_out and sun
        found["consumption"] = keep(
            (grid_in[0] + sun[0] - grid_out[0], min(grid_in[1], grid_out[1], sun[1])) if both else None
        )
    for device in config.devices:
        names = [device.power] if isinstance(device.power, str) else device.power or []
        kw = keep(power_kw(db, [declared.get(n) for n in names], now))
        if kw is not None:
            found["devices"][device.id] = kw
    found["at"] = min(times).isoformat() if times else None
    return found
