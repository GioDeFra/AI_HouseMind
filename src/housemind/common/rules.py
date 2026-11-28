"""Rules of the home: base values, the three profiles and their checks (D-37, D-41).

Only the rules of the devices present exist; the base values come from the kind of each device
(common/devices.py). A profile moves every value at once: Saving gives the plan more room, Comfort less. The
user can then change any single value. The rules live in the planner's database and travel as one event
(``housemind/rules/changed``): the web service publishes it, the planner checks it, keeps it and plans again.
The tariff is not a rule: it is in the contract.
"""

import re

from housemind.common.devices import KINDS, LONG_DELAY_HOURS, LONG_DELAY_WORDS

PROFILES = ("saving", "balanced", "comfort")
PROFILE_LABELS = {"saving": "Risparmio", "balanced": "Equilibrato", "comfort": "Comfort"}
# How much comfort weighs in the plan, apart from the bands (D-68): the optimizer scales its penalties by the level
COMFORT_LABELS = {"saving": "Risparmio", "balanced": "Bilanciato", "comfort": "Comfort"}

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

# Allowed range of every number, so a rule can never ask the plan for something unsafe (RNF-07)
RANGES = {
    "min_c": (10.0, 30.0),
    "max_c": (10.0, 30.0),
    "degrees": (0.0, 5.0),
    "hours": (0.0, 48.0),
    "percent": (0.0, 100.0),
}
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
EV_MODES = {"ready_by", "solar_only", "now"}  # «Pronta per le…», «Solo sole», «Subito» (D-44)


def base_rules(devices):
    """[{"id", "type", "device", "params"}] for the devices present, with the base values."""
    rules = []
    for device in devices:
        kind = str(device["kind"] if isinstance(device, dict) else device.kind)
        device_id = device["id"] if isinstance(device, dict) else device.id
        for rule_type, params in KINDS[kind].get("rules", []):
            params = dict(params)
            if rule_type == "max_delay" and any(w in device_id.lower() for w in LONG_DELAY_WORDS):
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
        moved.append(dict(rule, params=params))
    return moved


def default_rules(devices, profile="balanced"):
    return with_profile(base_rules(devices), profile)


def check_rules(rules, devices):
    """Raise ValueError if a rule is unknown, belongs to no device present, or asks for a value out of range."""
    expected = {r["id"]: r for r in base_rules(devices)}
    for rule in rules:
        base = expected.get(rule.get("id"))
        if base is None or rule.get("type") != base["type"] or rule.get("device") != base["device"]:
            raise ValueError(f"rule {rule.get('id')!r} does not belong to a device of the home")
        params = rule.get("params") or {}
        if set(params) != set(base["params"]):
            raise ValueError(f"{rule['id']}: expected {', '.join(sorted(base['params']))}")
        for name, value in params.items():
            if name in RANGES:
                low, high = RANGES[name]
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
    """Stored rules for the devices present now: rules of removed devices go, new devices get their base rules."""
    kept = {r["id"]: r for r in rules}
    return [kept.get(r["id"], r) for r in default_rules(devices, profile)]
