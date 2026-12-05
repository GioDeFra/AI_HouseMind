"""Rules of the home: base values, the three profiles and their checks (D-37, D-41).

Only the rules of the devices present exist; the base values come from the kind of each device
(common/devices.py). A profile moves every value at once: Saving gives the plan more room, Comfort less. The
user can then change any single value. The rules live in the planner's database and travel as one event
(``housemind/rules/changed``): the web service publishes it, the planner checks it, keeps it and plans again.
The tariff is not a rule: it is in the contract.

Besides the base rules, the user may add rules to a device (D-80): more quiet hours, a time by which a cycle must
have finished, a comfort band for some hours of the day and a battery reserve for some hours. An added rule has
the id ``device:type:n``, the flag ``added`` and the same checks of the values; the profiles leave it as it is.
"""

import re

from housemind.common.devices import KINDS, LONG_DELAY_HOURS, LONG_DELAY_WORDS

PROFILES = ("saving", "balanced", "comfort")
PROFILE_LABELS = {"saving": "Saving", "balanced": "Balanced", "comfort": "Comfort"}
# How much comfort weighs in the plan, apart from the bands (D-68): the optimizer scales its penalties by the level
COMFORT_LABELS = {"saving": "Saving", "balanced": "Balanced", "comfort": "Comfort"}

# How each profile moves a value: (saving, comfort); balanced keeps the base values.
SHIFTS = {
    ("comfort_heat", "min_c"): (-1.0, 0.5),
    ("comfort_heat", "max_c"): (0.0, 0.0),
    ("comfort_cool", "min_c"): (0.0, 0.0),
    ("comfort_cool", "max_c"): (1.0, -0.5),
    ("away_widen", "degrees"): (1.0, -0.5),
    ("battery_reserve", "percent"): (-5.0, 10.0),
    ("humidity_max", "percent"): (5.0, -5.0),
    ("ev_min_charge", "percent"): (-10.0, 20.0),
}
SCALES = {("max_delay", "hours"): (1.5, 0.5)}

# Allowed range and step of every number, so a rule can never ask the plan for something unsafe (RNF-07); the
# values of the first prototype of the pages, where the rules were agreed (D-37)
LIMITS = {
    ("battery_reserve", "percent"): (5.0, 90.0, 5.0),
    ("battery_window", "percent"): (10.0, 95.0, 5.0),
    ("comfort_heat", "min_c"): (15.0, 30.0, 0.5),
    ("comfort_heat", "max_c"): (16.0, 32.0, 0.5),
    ("comfort_cool", "min_c"): (15.0, 30.0, 0.5),
    ("comfort_cool", "max_c"): (16.0, 32.0, 0.5),
    ("temperature_window", "min_c"): (15.0, 30.0, 0.5),
    ("temperature_window", "max_c"): (16.0, 32.0, 0.5),
    ("away_widen", "degrees"): (0.0, 5.0, 0.5),
    ("humidity_max", "percent"): (40.0, 65.0, 1.0),
    ("heat_pump_min_on", "hours"): (1.0, 6.0, 1.0),
    ("max_delay", "hours"): (0.0, 24.0, 0.5),
    ("ev_min_charge", "percent"): (0.0, 100.0, 5.0),
}
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
EV_MODES = {"ready_by", "solar_only", "now"}  # "Ready by…", "Sun only", "Now" (D-44)
# Rules the user can add to a device of a kind (D-80), with their starting values
ADDABLE = {
    "quiet_hours": ("shiftable_cycle", {"from": "23:00", "to": "07:00"}),
    "finish_by": ("shiftable_cycle", {"at": "20:00"}),
    "temperature_window": ("heat_pump", {"from": "23:00", "to": "07:00", "min_c": 21.0, "max_c": 25.0}),
    "battery_window": ("battery", {"from": "18:00", "to": "22:00", "percent": 50.0}),
}
MAX_ADDED = 10  # added rules of one device


def base_rules(devices):
    """[{"id", "type", "device", "params"}] for the devices present, with the base values."""
    rules = []
    for device in devices:
        kind = str(device["kind"] if isinstance(device, dict) else device.kind)
        device_id = device["id"] if isinstance(device, dict) else device.id
        long_wait = any(w in device_id.lower() for w in LONG_DELAY_WORDS)
        for rule_type, params in KINDS[kind].get("rules", []):
            if rule_type == "quiet_hours" and not long_wait:
                continue  # quiet at night only for the dishwasher, which can wait for the next day
            params = dict(params)
            if rule_type == "max_delay" and long_wait:
                params["hours"] = LONG_DELAY_HOURS
            rules.append({"id": f"{device_id}:{rule_type}", "type": rule_type, "device": device_id, "params": params})
    return rules


def with_profile(rules, profile):
    """The same rules with every value moved by ``profile``."""
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}")
    if profile == "balanced":
        return [dict(r, params=dict(r["params"])) for r in rules]
    which = 0 if profile == "saving" else 1
    moved = []
    for rule in rules:
        params = dict(rule["params"])
        for name, value in rule["params"].items():
            if (rule["type"], name) in SHIFTS:
                params[name] = round(value + SHIFTS[(rule["type"], name)][which], 1)
            elif (rule["type"], name) in SCALES:
                params[name] = round(value * SCALES[(rule["type"], name)][which], 1)
            if (rule["type"], name) in LIMITS:  # a profile never leaves the allowed range
                low, high, _ = LIMITS[(rule["type"], name)]
                params[name] = min(max(params[name], low), high)
        moved.append(dict(rule, params=params))
    return moved


def default_rules(devices, profile="balanced"):
    return with_profile(base_rules(devices), profile)


def kinds_of(devices):
    return {
        (d["id"] if isinstance(d, dict) else d.id): str(d["kind"] if isinstance(d, dict) else d.kind) for d in devices
    }


def added_base(rule, devices):
    """The template of an added rule (id, type, device, params), or None if it cannot belong to the home."""
    kind, params = ADDABLE.get(rule.get("type"), (None, None))
    device = rule.get("device")
    if kind is None or kinds_of(devices).get(device) != kind:
        return None
    if not str(rule.get("id", "")).startswith(f"{device}:{rule['type']}:"):
        return None
    return {"id": rule["id"], "type": rule["type"], "device": device, "params": params}


def check_rules(rules, devices):
    """Raise ValueError if a rule is unknown, belongs to no device present, or asks for a value out of range."""
    expected = {r["id"]: r for r in base_rules(devices)}
    ids, added = set(), {}
    for rule in rules:
        if rule.get("id") in ids:
            raise ValueError(f"rule {rule.get('id')!r} appears twice")
        ids.add(rule.get("id"))
        base = added_base(rule, devices) if rule.get("added") else expected.get(rule.get("id"))
        if base is None or rule.get("type") != base["type"] or rule.get("device") != base["device"]:
            raise ValueError(f"rule {rule.get('id')!r} does not belong to a device of the home")
        if rule.get("added"):
            added[base["device"]] = added.get(base["device"], 0) + 1
            if added[base["device"]] > MAX_ADDED:
                raise ValueError(f"{base['device']}: at most {MAX_ADDED} added rules")
        params = rule.get("params") or {}
        if set(params) != set(base["params"]):
            raise ValueError(f"{rule['id']}: expected {', '.join(sorted(base['params']))}")
        for name, value in params.items():
            if (rule["type"], name) in LIMITS:
                low, high, _ = LIMITS[(rule["type"], name)]
                if not isinstance(value, int | float) or isinstance(value, bool) or not low <= value <= high:
                    raise ValueError(f"{rule['id']}: {name} must be between {low:g} and {high:g}")
            elif name == "mode":
                if value not in EV_MODES:
                    raise ValueError(f"{rule['id']}: unknown mode {value!r}")
            elif not isinstance(value, str) or not TIME.match(value):
                raise ValueError(f"{rule['id']}: {name} must be a time like 07:00")
        if "min_c" in params and params["max_c"] - params["min_c"] < 1.0:
            raise ValueError(f"{rule['id']}: the comfort band must be at least 1 °C wide")


def complete(rules, devices, profile="balanced"):
    """Stored rules for the devices present now: rules of removed devices go, new devices get their base rules.
    The rules added by the user follow the base ones, as long as their device is still in the home."""
    kept = {r["id"]: r for r in rules if not r.get("added")}
    added = [r for r in rules if r.get("added") and added_base(r, devices) is not None]
    return [kept.get(r["id"], r) for r in default_rules(devices, profile)] + added
