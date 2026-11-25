"""Home Assistant WebSocket API: entities and long-term statistics (D-11).

In the add-on the Supervisor gives a token (SUPERVISOR_TOKEN) and the address http://supervisor/core; in
development the address and a long-lived token come from .env (HA_URL, HA_TOKEN). The connector is the only
service that talks to Home Assistant (D-28).
"""

import json
from datetime import UTC, datetime
from itertools import count

from websockets.sync.client import connect

from housemind.common.config import Kind
from housemind.connector.readings import Reading

PERIODS = {"5minute": "ha_statistics_5min", "hour": "ha_statistics_hour"}
# Units asked to Home Assistant, so that statistics arrive in units the configuration accepts.
STATISTIC_UNITS = {"power": "W", "energy": "kWh", "temperature": "°C"}


class HomeAssistantError(RuntimeError):
    pass


def websocket_url(base_url):
    """WebSocket address from the HTTP one; the Supervisor proxy has no /api prefix."""
    url = base_url.rstrip("/").replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    return f"{url}/websocket" if url.endswith("/core") else f"{url}/api/websocket"


class HomeAssistant:
    def __init__(self, base_url, token, timeout_s=30):
        self.url = websocket_url(base_url)
        self.token = token
        self.timeout_s = timeout_s
        self.ws = None
        self.ids = count(1)

    def __enter__(self):
        self.ws = connect(self.url, open_timeout=self.timeout_s, max_size=None)
        first = self.receive()
        if first.get("type") != "auth_required":
            raise HomeAssistantError(f"unexpected greeting: {first.get('type')}")
        self.send({"type": "auth", "access_token": self.token})
        answer = self.receive()
        if answer.get("type") != "auth_ok":
            raise HomeAssistantError("authentication refused: check the token")
        return self

    def __exit__(self, *exc):
        self.ws.close()
        self.ws = None

    def send(self, message):
        self.ws.send(json.dumps(message))

    def receive(self):
        return json.loads(self.ws.recv(timeout=self.timeout_s))

    def call(self, kind, **payload):
        """Send one command and return its result."""
        message_id = next(self.ids)
        self.send({"id": message_id, "type": kind, **payload})
        while True:
            answer = self.receive()
            if answer.get("id") != message_id or answer.get("type") != "result":
                continue
            if not answer.get("success"):
                error = answer.get("error", {})
                raise HomeAssistantError(f"{kind}: {error.get('message', 'failed')}")
            return answer.get("result")

    def entities(self):
        """Every entity with its state and attributes: what the setup offers to drag (D-33)."""
        return self.call("get_states")

    def energy_preferences(self):
        """The Energy dashboard configuration, used to fill the setup boxes in advance (D-33)."""
        return self.call("energy/get_prefs")

    def statistics(self, sensors, start, end, period):
        """Long-term statistics of ``sensors`` between ``start`` and ``end`` (period 5minute or hour)."""
        return self.call(
            "recorder/statistics_during_period",
            start_time=start.astimezone(UTC).isoformat(),
            end_time=end.astimezone(UTC).isoformat(),
            statistic_ids=list(sensors),
            period=period,
            types=["mean", "state", "sum"],
            units=STATISTIC_UNITS,
        )


def statistic_time(value):
    """Times arrive as milliseconds since the epoch (recent versions) or as ISO text (older ones)."""
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, UTC)
    return datetime.fromisoformat(value).astimezone(UTC)


def statistics_to_readings(result, config):
    """Readings from a statistics result, by the kind declared for each sensor.

    Power, temperature and humidity use the mean of the period, stamped at its start (T2). Counters use
    Home Assistant's running sum, which already absorbs meter resets, stamped at the end of the period,
    when that total was reached. Energy sensors get the energy of each period from consecutive sums.
    """
    declared = {sensor.source: sensor for _, sensor in config.sensors.all()}
    readings = []
    for sensor_id, rows in (result or {}).items():
        sensor = declared.get(sensor_id)
        if sensor is None:
            continue
        unit = STATISTIC_UNITS.get(str(sensor.kind), sensor.unit)
        if sensor.kind in (Kind.COUNTER, Kind.ENERGY):
            unit = STATISTIC_UNITS["energy"]
        previous = None
        for row in rows:
            start, end = statistic_time(row["start"]), statistic_time(row["end"])
            if sensor.kind == Kind.COUNTER:
                readings.append(Reading(sensor_id, end, row.get("sum"), unit))
            elif sensor.kind == Kind.ENERGY:
                total = row.get("sum")
                if previous is not None and total is not None:
                    readings.append(Reading(sensor_id, start, total - previous, unit))
                previous = total
            else:
                readings.append(Reading(sensor_id, start, row.get("mean"), unit))
    return readings
