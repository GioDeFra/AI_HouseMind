"""Boxes of the setup page and kinds of device, described in one place (D-33, D-35, D-37, D-44).

The setup page, the proposal from Home Assistant, the home file, the limits the assistant proposes and the base
rules all read from here: adding a kind of device means adding it here.
"""

POWER_KINDS = {"power", "counter", "energy"}

# Boxes of the sensors step, as in the study: what each one accepts, whether it takes more than one sensor,
# and the kind of device a sensor dragged into it becomes.
BOXES = {
    "grid_import": {"kinds": POWER_KINDS, "many": False},
    "grid_export": {"kinds": POWER_KINDS, "many": False},
    "pv": {"kinds": POWER_KINDS, "many": True},
    "consumption": {"kinds": POWER_KINDS, "many": False},
    "heat_pump": {"kinds": POWER_KINDS, "many": True, "device": "heat_pump"},
    "water_heater": {"kinds": POWER_KINDS, "many": True, "device": "water_heater"},
    "shiftable_cycle": {"kinds": POWER_KINDS, "many": True, "device": "shiftable_cycle"},
    "dehumidifier": {"kinds": POWER_KINDS, "many": True, "device": "dehumidifier"},
    "ev_charger": {"kinds": POWER_KINDS, "many": True, "device": "ev_charger"},
    "non_controllable": {"kinds": POWER_KINDS, "many": True},
    "environment": {"kinds": {"temperature", "humidity"}, "many": True},
    # the measured state of the devices (HOUSE-108): battery charge and power, tank temperature (top and bottom)
    "battery_soc": {"kinds": {"state_of_charge"}, "many": False},
    "battery_power": {"kinds": POWER_KINDS - {"counter", "energy"}, "many": False},
    "tank_temperature": {"kinds": {"temperature"}, "many": True},
    # any other sensor the user wants the forecasts to try; the study keeps it only if it helps (HOUSE-109)
    "extras": {"kinds": {"power", "temperature", "humidity", "on_off"}, "many": True},
}
DEVICE_BOXES = [box for box, rule in BOXES.items() if "device" in rule]

# Technical limits of each kind of device: unit, plausible range, and whether the home file needs it. The
# assistant asks the LLM for these fields only, from brand and model; values outside the range are dropped,
# never stretched to fit, and the user confirms what is left (D-35).
# Base rules of each kind, with the values tried in the demo (D-22, D-37): only the rules of the devices present
# are shown, and the profiles move them all together (common/rules.py).
KINDS = {
    "battery": {
        "label": "Batteria",
        "fields": {
            "capacity_kwh": ("kWh", 0.5, 100, True),
            "max_charge_kw": ("kW", 0.1, 50, False),
            "max_discharge_kw": ("kW", 0.1, 50, False),
        },
        "rules": [("battery_reserve", {"percent": 10})],
    },
    "heat_pump": {
        "label": "Pompa di calore",
        "fields": {"max_kw": ("kW", 0.3, 30, False), "min_kw": ("kW", 0.0, 10, False)},
        "rules": [
            ("comfort_heat", {"min_c": 20.0, "max_c": 22.0}),
            ("comfort_cool", {"min_c": 22.0, "max_c": 24.0}),
            ("away_widen", {"degrees": 1.5}),
            ("heat_pump_min_on", {"hours": 2.0}),
        ],
    },
    "water_heater": {
        "label": "Scaldabagno",
        "fields": {
            "max_kw": ("kW", 0.3, 10, False),
            "tank_litres": ("L", 30, 500, False),
            "cop": ("COP", 0.8, 5, False),
        },
        "rules": [("hot_water_ready", {"at": "07:00"})],
    },
    "shiftable_cycle": {
        "label": "Elettrodomestico spostabile",
        "fields": {"max_kw": ("kW", 0.1, 5, False), "cycle_hours": ("h", 0.25, 6, False)},
        "rules": [("max_delay", {"hours": 4.0}), ("quiet_hours", {"from": "23:00", "to": "07:00"})],
    },
    "dehumidifier": {
        "label": "Deumidificatore",
        "fields": {"max_kw": ("kW", 0.05, 2, False)},
        "rules": [("humidity_max", {"percent": 55.0})],
    },
    # charged only, by a deadline: a battery on wheels (D-44)
    "ev_charger": {
        "label": "Auto elettrica",
        "fields": {
            "max_kw": ("kW", 1.4, 22, True),
            "min_kw": ("kW", 1.4, 11, False),
            "capacity_kwh": ("kWh", 10, 200, True),
        },
        "rules": [
            ("ev_ready_by", {"weekday": "07:30", "weekend": "09:00", "mode": "ready_by"}),
            ("ev_min_charge", {"percent": 30.0}),
        ],
    },
}
# A dishwasher waits longer than a washing machine (D-37); recognised from its id
LONG_DELAY_HOURS = 18.0
LONG_DELAY_WORDS = ("dish", "lavastoviglie")


def required(kind):
    """Fields the home file must have for a device of this kind."""
    return [name for name, (_, _, _, needed) in KINDS[kind]["fields"].items() if needed]


def within(kind, values):
    """Only the known fields of ``kind`` whose value is a number inside its range."""
    kept = {}
    for name, (_, low, high, _) in KINDS[kind]["fields"].items():
        value = values.get(name)
        if isinstance(value, int | float) and not isinstance(value, bool) and low <= value <= high:
            kept[name] = float(value)
    return kept


def plans_measured_devices(config):
    """True when some device the plan moves has its own power sensor: then the consumption without them is a
    series of its own, the one the plan starts from (D-42)."""
    return any(d.kind != "battery" and d.power for d in config.devices)
