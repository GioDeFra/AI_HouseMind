"""Boxes of the setup page and kinds of device, described in one place (D-33, D-44).

The setup page, the proposal from Home Assistant and the home file all read from here: adding a kind of
device means adding it here.
"""

from housemind.common.config import Kind

POWER_KINDS = {Kind.POWER, Kind.COUNTER, Kind.ENERGY}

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
    "environment": {"kinds": {Kind.TEMPERATURE, Kind.HUMIDITY}, "many": True},
}
DEVICE_BOXES = [box for box, rule in BOXES.items() if "device" in rule]
