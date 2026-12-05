"""The guided setup (D-32): from what the user chose on the page to the home file (D-26).

The page sends a draft: home and contract, the sensors dragged into each box, the devices. Here the draft
becomes a home file, is checked with the same rules as the services (load_config) and with the minimum
requirements (D-34), and is written. The system warns, the user decides (D-10): only what would stop
HouseMind is an error, the rest are warnings.
"""

import os
import re
import shutil
import tempfile
from pathlib import Path

import yaml

from pydantic import ValidationError

from housemind.common.config import (
    FORMAT_VERSION,
    UNITS,
    ConfigError,
    Device,
    HomeMap,
    HouseConfig,
    Kind,
    load_config,
)
from housemind.common.devices import BOXES, DEVICE_BOXES

# Example contract the page starts from: Italian time bands, editable (D-32).
EXAMPLE_TARIFF = {"type": "time_bands", "buy_eur_kwh": {"F1": 0.30, "F2": 0.27, "F3": 0.24}, "sell_eur_kwh": 0.10}
DOUBLE_COUNT = 1.05  # submeters adding up to more than the total: some load is counted twice


def device_id(entity):
    """A readable device id from its sensor: sensor.washing_machine_power -> washing_machine."""
    name = entity.split(".", 1)[-1]
    name = re.sub(r"_(power|energy|consumption|consumo|potenza|w|kw|kwh)$", "", name)
    return re.sub(r"[^a-z0-9_]", "_", name.lower()) or "device"


def sensor_entry(entity, sensors):
    info = sensors.get(entity) or {}
    return {"source": entity, "kind": info.get("kind"), "unit": info.get("unit")}


def devices_of(draft):
    """Devices of the draft, plus one for each sensor dragged into a device box that no device uses yet."""
    devices = [dict(d) for d in draft.get("devices", [])]
    used = set()
    for d in devices:
        power = d.get("power")
        used.update([power] if isinstance(power, str) else power or [])
    ids = {d.get("id") for d in devices}
    for box in DEVICE_BOXES:
        for entity in draft.get("boxes", {}).get(box, []):
            if entity in used:
                continue
            base = device_id(entity)
            new_id, n = base, 2
            while new_id in ids:
                new_id, n = f"{base}_{n}", n + 1
            devices.append({"id": new_id, "kind": box, "power": entity})
            ids.add(new_id)
    return devices


PRESENCE_WORDS = ("presence", "presenza", "occupancy", "occupato", "motion", "movimento")


def extras_of(entities, sensors, kinds):
    """The extra inputs of the models (HOUSE-109): a short name, the kind (chosen on the page, or from the
    sensor; an on/off sensor that speaks of people is a presence) and the unit."""
    found, names = [], set()
    for entity in entities:
        info = sensors.get(entity, {})
        kind = kinds.get(entity) or info.get("kind")
        if kind == "on_off" and any(w in entity.lower() for w in PRESENCE_WORDS):
            kind = "presence"
        base = device_id(entity)
        name, n = base, 2
        while name in names:
            name, n = f"{base}_{n}", n + 1
        names.add(name)
        found.append({"name": name, "source": entity, "kind": kind, "unit": info.get("unit") or "on/off"})
    return found


def attach_states(devices, boxes):
    """The measured state goes to the battery and to the water heater of the home (HOUSE-108)."""
    battery = next((d for d in devices if d.get("kind") == "battery"), None)
    if battery is not None:
        if boxes.get("battery_soc"):
            battery["soc"] = boxes["battery_soc"][0]
        if boxes.get("battery_power"):
            battery["power"] = boxes["battery_power"][0]
    heater = next((d for d in devices if d.get("kind") == "water_heater"), None)
    if heater is not None and boxes.get("tank_temperature"):
        found = boxes["tank_temperature"][:2]
        heater["temperature"] = found[0] if len(found) == 1 else found


def home_file(draft):
    """The home file (as a dict) for a draft of the page."""
    boxes = draft.get("boxes", {})
    sensors = draft.get("sensors", {})

    def one(box):
        found = boxes.get(box) or []
        return sensor_entry(found[0], sensors) if found else None

    devices = devices_of(draft)
    states = [*boxes.get("battery_soc", []), *boxes.get("battery_power", []), *boxes.get("tank_temperature", [])]
    attach_states(devices, boxes)
    device_sensors = [d["power"] for d in devices if isinstance(d.get("power"), str) and d["power"] not in states]
    device_sensors += [p for d in devices if isinstance(d.get("power"), list) for p in d["power"] if p not in states]
    submeters = []
    for entity in [*device_sensors, *boxes.get("non_controllable", [])]:
        if entity not in [s["source"] for s in submeters]:
            submeters.append(sensor_entry(entity, sensors))
    section = {}
    for role in ("consumption", "grid_import", "grid_export"):
        entry = one(role)
        if entry:
            section[role] = entry
    if "consumption" not in section:
        # consumption is not measured: from the balance if the grid meter is there, else the submeters (D-34)
        section["consumption"] = {"from": "balance" if "grid_import" in section else "submeters"}
    if boxes.get("pv"):
        section["pv"] = [sensor_entry(e, sensors) for e in boxes["pv"]]
    if submeters:
        section["submeters"] = submeters
    if states:
        section["states"] = [sensor_entry(e, sensors) for e in states]
    if boxes.get("extras"):
        section["extras"] = extras_of(boxes["extras"], sensors, draft.get("extra_kinds") or {})
    for entity in boxes.get("environment", []):
        role = {"temperature": "indoor_temperature", "humidity": "indoor_humidity"}.get(
            sensors.get(entity, {}).get("kind")
        )
        if role and role not in section:
            section[role] = sensor_entry(entity, sensors)
    tariff = {k: v for k, v in (draft.get("tariff") or EXAMPLE_TARIFF).items() if v not in (None, "")}
    found = {
        "version": FORMAT_VERSION,
        "home": {k: v for k, v in draft.get("home", {}).items() if v not in (None, "")},
        "tariff": tariff,
        "sensors": section,
        "devices": [
            {k: v for k, v in d.items() if k in Device.model_fields and v not in (None, "", [])} for d in devices
        ],
    }
    if draft.get("map"):
        found["map"] = map_of(draft["map"], found["devices"])
    return found


def map_of(drawn, devices):
    """The map of the page (HOUSE-141), without the devices removed since; room and floor of each device follow it."""
    ids = {d["id"] for d in devices}
    floors = [
        {**f, "items": [i for i in f.get("items", []) if i.get("device") is None or i["device"] in ids]}
        for f in drawn.get("floors", [])
    ]
    try:
        placed = HomeMap.model_validate({"floors": floors})
    except ValidationError:
        return {"floors": floors}  # the check of the whole file says what is wrong
    for device in devices:
        device.pop("room", None)
        device.pop("floor", None)
        where = placed.place_of(device["id"])
        if where:
            device.update({k: v for k, v in zip(("room", "floor"), where, strict=True) if v})
    return {"floors": floors}


def box_problems(draft):
    """Sensors in a box that does not accept them, or in two boxes at once (D-33)."""
    problems = []
    seen = {}
    sensors = draft.get("sensors", {})
    for box, entities in draft.get("boxes", {}).items():
        rule = BOXES.get(box)
        if rule is None:
            problems.append(f"unknown box: {box}")
            continue
        if not rule["many"] and len(entities) > 1:
            problems.append(f"{box}: one sensor only, there are {len(entities)}")
        for entity in entities:
            info = sensors.get(entity, {})
            kind = info.get("kind")
            if kind not in {str(k) for k in rule["kinds"]}:
                problems.append(f"{entity}: a sensor of kind {kind} does not go in {box}")
            elif info.get("unit") not in UNITS[Kind(kind)]:
                problems.append(f"{entity}: unit {info.get('unit')!r} not accepted for {kind}")
            if entity in seen:
                problems.append(f"{entity} is both in {seen[entity]} and in {box}: one box per sensor")
            seen[entity] = box
    return problems


def warnings_of(draft, home):
    """What the user should know but may accept: missing total, double counts, the share the submeters cover."""
    boxes = draft.get("boxes", {})
    means = {e: (draft.get("sensors", {}).get(e) or {}).get("mean_last_day") for e in draft.get("sensors", {})}
    found = []
    consumption = home["sensors"]["consumption"]
    submeters = [s["source"] for s in home["sensors"].get("submeters", [])]
    if consumption.get("from") == "submeters":
        found.append(
            "The total consumption is missing: the sum of the submeters leaves out the loads not measured,"
            " which HouseMind will not see."
        )
    total = means.get(consumption.get("source")) if "source" in consumption else None
    parts = [means.get(s) for s in submeters]
    if total and submeters and all(p is not None for p in parts):
        share = sum(parts) / total
        if share > DOUBLE_COUNT:
            found.append(
                f"The submeters add up to {share:.0%} of the total consumption in the last 24 hours:"
                " some load is counted twice."
            )
        else:
            found.append(f"The submeters cover {share:.0%} of the consumption in the last 24 hours.")
    if boxes.get("pv") and not boxes.get("grid_export"):
        found.append("There are solar panels but no grid export: the energy sold will be estimated from the balance.")
    if not home["tariff"].get("contracted_kw"):
        found.append("Without contracted power the plan has no limit on the grid import.")
    return found


def built_from(home):
    """For each quantity HouseMind forecasts, what it is built from: sensors, and for consumption the devices."""
    sensors = home.get("sensors") or {}

    def sources(*roles):
        found = set()
        for role in roles:
            for entry in [sensors.get(role)] if isinstance(sensors.get(role), dict) else sensors.get(role) or []:
                found.add(entry.get("source") or f"from {entry.get('from')}")
        return found

    devices = home.get("devices") or []
    heat_pump = set()
    for d in devices:
        if d.get("kind") == "heat_pump":
            heat_pump.update([d["power"]] if isinstance(d.get("power"), str) else d.get("power") or [])
    return {
        "consumption": {
            "sensors": sources("consumption", "grid_import", "grid_export", "submeters"),
            "devices": {(d.get("id"), d.get("kind")) for d in devices},
        },
        "pv": {"sensors": sources("pv"), "devices": set()},
        "heat_pump": {"sensors": heat_pump | sources("indoor_temperature", "indoor_humidity"), "devices": set()},
    }


def heat_pump_modes(home):
    return {d.get("id"): d.get("mode") or "forecast" for d in home.get("devices") or [] if d.get("kind") == "heat_pump"}


def touched(old, new):
    """The changes in the home a new home file makes, one per quantity it touches (D-61).

    ``replaced`` is true when only sensors were swapped, one for one: the new ones may continue the old series.
    """
    if not old:
        return []
    before, after = built_from(old), built_from(new)
    found = []
    was, now = heat_pump_modes(old), heat_pump_modes(new)
    switched = {device: mode for device, mode in now.items() if device in was and was[device] != mode}
    for quantity, now in after.items():
        was = before[quantity]
        added, removed = now["sensors"] - was["sensors"], was["sensors"] - now["sensors"]
        new_devices, old_devices = now["devices"] - was["devices"], was["devices"] - now["devices"]
        if not (added or removed or new_devices or old_devices):
            continue
        reasons = [f"new sensor {s}" for s in sorted(added)] + [f"sensor removed {s}" for s in sorted(removed)]
        reasons += [f"new device {d}" for d, _ in sorted(new_devices)]
        reasons += [f"device removed {d}" for d, _ in sorted(old_devices)]
        replaced = len(added) == len(removed) > 0 and not new_devices and not old_devices
        found.append({"quantity": quantity, "reasons": reasons, "replaced": replaced})
    for device, mode in sorted(switched.items()):  # a switch of the heat pump touches only the heat pump (D-67)
        reason = f"{device} {'run by HouseMind' if mode == 'managed' else 'forecast, with its own thermostat'}"
        change = next((c for c in found if c["quantity"] == "heat_pump"), None)
        if change is None:
            change = {"quantity": "heat_pump", "reasons": [], "replaced": False}
            found.append(change)
        change["reasons"].append(reason)
        change["replaced"] = False
        change["mode"] = mode
    return found


def plain(err):
    """A mistake of the draft as the page tells it: in plain words where it can, else where it is (HOUSE-149)."""
    loc = [str(x) for x in err["loc"]]
    if loc[:1] == ["map"] and loc[-1] == "name":
        what = "A room" if "rooms" in loc else "A floor" if "floors" in loc and len(loc) == 4 else "Something"
        return f"{what} on the map has no name, or a name with < > &: give it one in the Map step."
    if loc[:1] == ["map"]:
        return f"The map: {err['msg'].removeprefix('Value error, ')}. Fix it in the Map step."
    return f"{'.'.join(loc) or 'file'}: {err['msg']}"


def check(draft, current=None):
    """{"home": the file, "errors": [...], "warnings": [...], "changes": [...]}: the summary step of the page.

    ``changes`` are the changes in the home against the saved file ``current`` (D-61).
    """
    home = home_file(draft)
    errors = box_problems(draft)
    if home["sensors"]["consumption"].get("from") == "submeters" and not home["sensors"].get("submeters"):
        errors.append(
            "The consumption of the home is missing: a sensor of the total consumption, the grid import"
            " or at least one submeter is needed."
        )
    if not home["devices"]:
        errors.append("At least one device to plan is needed.")
    for device in draft.get("devices", []):
        if device.get("unconfirmed"):  # limits proposed by the assistant wait for the user (D-35)
            errors.append(f"{device.get('id')}: confirm the values proposed from brand and model, or correct them.")
    if not errors:
        try:
            HouseConfig.model_validate(home)
        except ValidationError as e:
            errors += [plain(err) for err in e.errors()]
    return {
        "home": home,
        "errors": errors,
        "warnings": warnings_of(draft, home) if not errors else [],
        "changes": touched(current, home) if not errors else [],
    }


def yaml_text(home):
    header = "# Written by the HouseMind setup. Format: Confluence page 09 (D-26).\n"
    return header + yaml.safe_dump(home, sort_keys=False, allow_unicode=True)


def write_home(path, home):
    """Write the home file next to the old one, check it with load_config, then put it in place.

    The previous version stays as <file>.previous, so a setup that goes wrong can be undone by hand.
    """
    path = Path(path)
    text = yaml_text(home)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".home-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        load_config(temp)
        if path.exists():
            shutil.copyfile(path, path.with_suffix(path.suffix + ".previous"))
        os.replace(temp, path)
    except (ConfigError, OSError):
        Path(temp).unlink(missing_ok=True)
        raise
    return text


def current(path):
    """The saved home file as a dict, or None before the first setup."""
    try:
        return load_config(path).model_dump(mode="json", by_alias=True, exclude_none=True)
    except ConfigError:
        return None
