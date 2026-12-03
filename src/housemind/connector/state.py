"""The measured state of the battery and of the tank, as last read (HOUSE-108).

Every five minutes, after the readings, the connector sends the newest reading of each state sensor the home
declares: the battery's charge in kWh (a share becomes energy with the battery's capacity), its power, positive
when charging, and the tank's temperature (top and bottom averaged). Only readings of the last hour are sent, each
with its own time: the planner decides whether it is recent enough to plan from.
"""

from datetime import datetime, timedelta

from housemind.common.events import STATE_UPDATED, DeviceState, StateUpdated
from housemind.connector.intervals import normalise
from housemind.connector.readings import utc_text
from housemind.connector.series import soc_kwh, state_sensors

FRESH = timedelta(hours=1)
TANK_PAIR = timedelta(minutes=30)  # top and bottom read further apart than this are not averaged


def newest(db, sensor, now, fresh=FRESH):
    """(time, value in the sensor's unit) of its newest reading of the last hour (or of ``fresh``), or None."""
    row = db.execute(
        "SELECT ts, value, unit FROM readings WHERE sensor = ? AND ts > ? AND ts <= ? AND value IS NOT NULL"
        " ORDER BY ts DESC LIMIT 1",
        (sensor.source, utc_text(now - fresh), utc_text(now)),
    ).fetchone()
    if row is None:
        return None
    return datetime.fromisoformat(row["ts"]), normalise(sensor.kind, row["value"], row["unit"])


def read_states(db, config, now):
    """[DeviceState] of every state sensor with a recent reading."""
    found = []
    for device in config.devices:
        if device.soc:
            (sensor,) = state_sensors(config, device, "soc")
            read = newest(db, sensor, now)
            kwh = soc_kwh(read[1], sensor, device) if read else None
            if kwh is not None:
                found.append(DeviceState(device=device.id, quantity="soc_kwh", value=kwh, measured_at=read[0]))
            power = [device.power] if isinstance(device.power, str) else device.power or []
            declared = {s.source: s for _, s in config.sensors.all()}
            reads = [newest(db, declared[p], now) for p in power]
            if power and all(reads):
                kw = sum(r[1] for r in reads) / 1000  # normalised to W
                found.append(
                    DeviceState(device=device.id, quantity="battery_kw", value=kw, measured_at=min(r[0] for r in reads))
                )
        if device.temperature:
            reads = [newest(db, s, now) for s in state_sensors(config, device, "temperature")]
            if reads and all(reads) and max(r[0] for r in reads) - min(r[0] for r in reads) <= TANK_PAIR:
                mean = sum(r[1] for r in reads) / len(reads)
                found.append(
                    DeviceState(device=device.id, quantity="tank_c", value=mean, measured_at=min(r[0] for r in reads))
                )
    return found


def send_state(service, now):
    """Publish what the state sensors read now; nothing when the home has none or none read recently."""
    states = read_states(service.db, service.config, now)
    if states:
        service.bus.publish(STATE_UPDATED, StateUpdated(source=service.name, states=states), retain=True)
    return states
