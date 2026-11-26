"""Boxes of the setup page and kinds of device, described in one place (D-33, D-35, D-44).

The setup page, the proposal from Home Assistant, the home file and the limits the assistant proposes all
read from here: adding a kind of device means adding it here.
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
}
DEVICE_BOXES = [box for box, rule in BOXES.items() if "device" in rule]

# Technical limits of each kind of device: unit, plausible range, and whether the home file needs it. The
# assistant asks the LLM for these fields only, from brand and model; values outside the range are dropped,
# never stretched to fit, and the user confirms what is left (D-35).
KINDS = {
    "battery": {
        "label": "Batteria",
        "fields": {
            "capacity_kwh": ("kWh", 0.5, 100, True),
            "max_charge_kw": ("kW", 0.1, 50, False),
            "max_discharge_kw": ("kW", 0.1, 50, False),
        },
    },
    "heat_pump": {
        "label": "Pompa di calore",
        "fields": {"max_kw": ("kW", 0.3, 30, False), "min_kw": ("kW", 0.0, 10, False)},
    },
    "water_heater": {"label": "Scaldabagno", "fields": {"max_kw": ("kW", 0.3, 10, False)}},
    "shiftable_cycle": {
        "label": "Elettrodomestico spostabile",
        "fields": {"max_kw": ("kW", 0.1, 5, False), "cycle_hours": ("h", 0.25, 6, False)},
    },
    "dehumidifier": {"label": "Deumidificatore", "fields": {"max_kw": ("kW", 0.05, 2, False)}},
    # charged only, by a deadline: a battery on wheels (D-44)
    "ev_charger": {
        "label": "Auto elettrica",
        "fields": {
            "max_kw": ("kW", 1.4, 22, True),
            "min_kw": ("kW", 1.4, 11, False),
            "capacity_kwh": ("kWh", 10, 200, True),
        },
    },
}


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
