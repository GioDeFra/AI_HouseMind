"""Extra sensors the user adds as inputs of the forecasts (HOUSE-109).

Power, temperature and humidity come with the statistics like every other sensor. An on/off sensor (a door, a
presence, a pump) has no statistics in Home Assistant: the connector reads its state every five minutes, keeps
1 or 0, and its intervals hold the share of the time it was on.
"""

from datetime import timedelta

from housemind.connector.intervals import RESOLUTIONS, build_intervals, floor
from housemind.connector.readings import Reading, ingest
from housemind.connector.setup import SetupReads

ON = {"on", "home", "true", "detected", "open", "occupied"}
UNKNOWN = {None, "", "unknown", "unavailable"}


def binary_extras(config):
    return [e for e in config.sensors.extras if e.kind in ("on_off", "presence")]


def read_binary(service, now, ha):
    """Keep the state of every on/off extra as read now; return how many were read."""
    extras = {e.source: e for e in binary_extras(service.config)}
    if not extras:
        return 0
    states = {s["entity_id"]: s.get("state") for s in SetupReads(ha).call("get_states") if s["entity_id"] in extras}
    readings = [
        Reading(source, now, 1.0 if state in ON else 0.0, "on/off")
        for source, state in states.items()
        if state not in UNKNOWN
    ]
    if readings:
        ingest(service.db, readings, service.config, "ha_state")
        for resolution, step in RESOLUTIONS.items():
            since = floor(now - timedelta(hours=1), step)
            build_intervals(service.db, service.config, resolution, since, floor(now, step))
    return len(readings)
