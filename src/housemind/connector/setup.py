"""What the setup page needs from Home Assistant (D-32, D-33), read only, as the probe does (HOUSE-83).

The sensors HouseMind could read come with their room, the problems that keep them out and their last 24 hours.
The boxes of the page start filled in: the main meters from the Energy panel, the devices from names and
rooms. The user corrects them; the system only proposes (D-10).
"""

import ipaddress
from datetime import timedelta

from housemind.common.config import Kind
from housemind.common.devices import BOXES
from housemind.common.presence import PHONE, discover
from housemind.connector.homeassistant import STATISTIC_UNITS, statistic_time
from housemind.connector.probe import READ_ONLY, ReadOnly, energy_sources, probe

SETUP_READS = READ_ONLY | {
    "config/entity_registry/list",
    "config/area_registry/list",
    "config/device_registry/list",
    "config/auth/list",
    "history/history_during_period",
    "network",  # the addresses of the home server, for the file of a PC (HOUSE-157)
}
DAY = timedelta(days=1)

# Words in the entity id, the name or the room that suggest a device box; Italian and English.
HINTS = {
    "heat_pump": ("heat_pump", "heatpump", "pompa", "pdc", "hvac", "climat", "condizionat"),
    "water_heater": ("water_heater", "boiler", "scaldabagno", "scalda_acqua"),
    "shiftable_cycle": ("wash", "lavatrice", "lavastoviglie", "dishwasher", "dryer", "asciugatrice"),
    "dehumidifier": ("dehumid", "deumid"),
    "ev_charger": ("wallbox", "ev_charger", "charger", "caricatore", "auto_elettrica", "tesla", "zoe", "easee"),
}
BATTERY_WORDS = ("battery", "batteria", "accumulo", "storage")


class SetupReads(ReadOnly):
    """The probe's guard, with the registries that tell the room of each sensor."""

    def call(self, kind, **payload):
        if kind not in SETUP_READS:
            raise PermissionError(f"the setup does not send {kind}")
        return self.ha.call(kind, **payload)


def rooms(ha):
    """{entity: room name}, from the entity's own area or else its device's."""
    try:
        areas = {a["area_id"]: a["name"] for a in ha.call("config/area_registry/list")}
        devices = {d["id"]: d.get("area_id") for d in ha.call("config/device_registry/list")}
        entities = ha.call("config/entity_registry/list")
    except Exception:  # a user without access to the registries still gets the sensors, without rooms
        return {}
    found = {}
    for e in entities:
        area = e.get("area_id") or devices.get(e.get("device_id"))
        if area in areas:
            found[e["entity_id"]] = areas[area]
    return found


def last_day(ha, candidates, now):
    """{entity: hourly kW (or °C, %) of the last 24 h}, for the small graph next to each sensor."""
    entities = [c.entity for c in candidates if c.state_class is not None]
    if not entities:
        return {}
    result = ha.call(
        "recorder/statistics_during_period",
        start_time=(now - DAY).isoformat(),
        end_time=now.isoformat(),
        statistic_ids=entities,
        period="hour",
        types=["mean", "sum"],
        units=STATISTIC_UNITS,
    )
    kinds = {c.entity: c.config_kind for c in candidates}
    series = {}
    for entity, rows in (result or {}).items():
        points, previous = [], None
        for row in rows:
            if kinds.get(entity) in (Kind.COUNTER, Kind.ENERGY):
                total = row.get("sum")
                value = None if previous is None or total is None else total - previous  # kWh in one hour = kW
                previous = total
            elif kinds.get(entity) == Kind.POWER:
                value = None if row.get("mean") is None else row["mean"] / 1000  # statistics come in W
            else:
                value = row.get("mean")
            points.append([statistic_time(row["start"]).isoformat(), value])
        series[entity] = points[1:] if kinds.get(entity) in (Kind.COUNTER, Kind.ENERGY) else points
    return series


def mean_of(points):
    values = [v for _, v in points if v is not None]
    return sum(values) / len(values) if values else None


def hinted_box(candidate, room):
    text = f"{candidate.entity} {candidate.name} {room or ''}".lower().replace(" ", "_")
    return next((box for box, words in HINTS.items() if any(w in text for w in words)), None)


OUTDOOR_WORDS = ("outdoor", "outside", "external", "esterno", "esterna", "exterior", "weather", "meteo")


def outdoor(c):
    text = f"{c.entity} {c.name}".lower()
    return any(w in text for w in OUTDOOR_WORDS)


def propose(prefs, found, room_of):
    """{box: [entities]}: the Energy panel first, then names and rooms; only sensors without problems."""
    usable = {c.entity: c for c in found if not c.problems}
    grid_in, grid_out, solar, devices = energy_sources(prefs)
    boxes = {box: [] for box in BOXES}
    taken = set()

    def put(box, entity):
        if entity in usable and entity not in taken and usable[entity].config_kind in BOXES[box]["kinds"]:
            if BOXES[box]["many"] or not boxes[box]:
                boxes[box].append(entity)
                taken.add(entity)

    for e in grid_in[:1]:
        put("grid_import", e)
    for e in grid_out[:1]:
        put("grid_export", e)
    for e in solar:
        put("pv", e)
    for c in usable.values():  # the state of the battery and of the tank (HOUSE-108)
        text = f"{c.entity} {c.name}".lower().replace(" ", "_")
        if c.config_kind == Kind.STATE_OF_CHARGE:
            put("battery_soc", c.entity)
        elif c.config_kind == Kind.POWER and any(w in text for w in BATTERY_WORDS):
            put("battery_power", c.entity)
        elif c.config_kind == Kind.TEMPERATURE and any(w in text for w in HINTS["water_heater"]):
            put("tank_temperature", c.entity)
    for c in usable.values():
        box = hinted_box(c, room_of.get(c.entity))
        if box:
            put(box, c.entity)
    for e in devices:  # devices of the Energy panel without a hint are loads HouseMind does not plan
        put("non_controllable", e)
    for kind in (Kind.TEMPERATURE, Kind.HUMIDITY):
        # a sensor named outdoor is not the indoors of the home (HOUSE-155)
        same = [c for c in usable.values() if c.kind == kind and not outdoor(c)]
        living = [c for c in same if any(w in (room_of.get(c.entity) or "").lower() for w in ("soggiorno", "living"))]
        for c in (living or same)[:1]:
            put("environment", c.entity)
    return boxes


CONTROL_DOMAINS = (
    "climate",
    "water_heater",
    "switch",
    "number",
    "select",
    "input_number",
    "input_boolean",
    "humidifier",
    "button",
    "input_button",
)


def controls(states):
    """Entities a device could be commanded through, for the devices step (D-36)."""
    return sorted(
        (
            {"entity": s["entity_id"], "name": s.get("attributes", {}).get("friendly_name", s["entity_id"])}
            for s in states
            if s["entity_id"].split(".", 1)[0] in CONTROL_DOMAINS
        ),
        key=lambda c: c["entity"],
    )


def home_assistant_view(ha, now):
    """Everything the setup shows about Home Assistant: place, sensors with rooms and graphs, proposed boxes."""
    ha = SetupReads(ha)
    config, prefs, found = probe(ha, now)
    room_of = rooms(ha)
    graphs = last_day(ha, found, now)
    sensors = [
        {
            "entity": c.entity,
            "name": c.name,
            "kind": str(c.config_kind),
            "unit": c.unit,
            "state_class": c.state_class,
            "room": room_of.get(c.entity),
            "history_days": c.history_days,
            "problems": c.problems,
            "last_day": graphs.get(c.entity, []),
            "mean_last_day": mean_of(graphs.get(c.entity, [])),
        }
        for c in found
    ]
    return {
        "home": {
            "name": config.get("location_name") or "Home",
            "latitude": round(config.get("latitude", 0.0), 2),  # two decimals are enough for the weather
            "longitude": round(config.get("longitude", 0.0), 2),
            "timezone": config.get("time_zone", "UTC"),
            "holidays": config.get("country"),
            # proposed from Home Assistant, changed in the setup (HOUSE-145)
            "currency": config.get("currency") or "EUR",
            "units": "imperial" if (config.get("unit_system") or {}).get("temperature") == "°F" else "metric",
        },
        "energy_panel": prefs is not None,
        "sensors": sensors,
        "boxes": propose(prefs, found, room_of),
        "controls": controls(ha.call("get_states")),
    }


def users(ha):
    """Users of Home Assistant with their role, to tell administrators apart (D-38)."""
    return [
        {"id": u["id"], "name": u.get("name"), "is_admin": "system-admin" in u.get("group_ids", [])}
        for u in ha.call("config/auth/list")
        if not u.get("system_generated")
    ]


def presence_sources(ha):
    """Sources of home empty and night found in Home Assistant (D-41)."""
    return discover(SetupReads(ha).call("get_states"))


def watchable(entity):
    domain = entity.split(".", 1)[0]
    return domain in {"alarm_control_panel", "person", "input_boolean"} or bool(PHONE.match(entity))


def state_history(ha, entities, start, end):
    """{entity: [[time, state], ...]} of presence and night sources only: states, never attributes or positions."""
    entities = [e for e in entities if watchable(e)]
    if not entities:
        return {}
    result = SetupReads(ha).call(
        "history/history_during_period",
        start_time=start.isoformat(),
        end_time=end.isoformat(),
        entity_ids=entities,
        minimal_response=True,
        no_attributes=True,
        significant_changes_only=False,
    )
    return {
        entity: [[statistic_time(row["lu"] * 1000).isoformat(), row.get("s")] for row in rows if "lu" in row]
        for entity, rows in (result or {}).items()
    }


TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
INSIDE = [ipaddress.ip_network(n) for n in ("172.30.32.0/23", "172.17.0.0/16")]  # the add-ons' and Docker's own


def addresses(reads):
    """The IPv4 addresses a PC can reach this home server at, Tailscale first (HOUSE-157): a name such as
    "homeassistant" is often not found inside Docker. Empty when Home Assistant does not tell them."""
    try:
        adapters = reads.call("network").get("adapters", [])
    except Exception:  # an older Home Assistant, or no right to ask: the page keeps the address of the browser
        return []
    found = set()
    for adapter in adapters:
        for entry in adapter.get("ipv4") or []:
            try:
                ip = ipaddress.ip_address(entry["address"])
            except (KeyError, ValueError):
                continue
            if not ip.is_loopback and not ip.is_link_local and not any(ip in n for n in INSIDE):
                found.add(ip)
    return [str(ip) for ip in sorted(found, key=lambda ip: (ip not in TAILSCALE, not ip.is_private, ip))]
