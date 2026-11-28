"""Commands for the devices in automatic mode (HOUSE-118, D-36).

After each plan, the first hour of every device in automatic mode becomes one Home Assistant service call on the
entity chosen in the setup: the battery's power (a ``number``, kW, positive when charging) or its mode (a
``select``: charge, discharge, idle); the setpoint of the water heater and of the heat pump; the start of a cycle;
the dehumidifier on or off. A device whose entity is of another kind stays in advice.

The connector sends it and reads back whether the device followed (``on_result``).
"""

from datetime import timedelta

import numpy as np

from housemind.common.config import DeviceKind
from housemind.planner.device_models import TANK_ABOVE_C, TANK_BELOW_C

IDLE_KW = 0.05
SETPOINT_C = 55.0  # a water heater whose setpoint is neither learned nor declared
REPEAT_AFTER = timedelta(hours=2)  # the same command is not sent again sooner


def domain_of(entity):
    return entity.split(".", 1)[0]


def first_hour(values):
    return float(np.mean(values[:4])) if len(values) else 0.0


def on_off(entity, on):
    domain = domain_of(entity)
    if domain in ("switch", "input_boolean", "humidifier"):
        return {
            "domain": domain,
            "service": "turn_on" if on else "turn_off",
            "data": {},
            "expect": {"state": "on" if on else "off"},
        }
    return None


def set_temperature(entity, value):
    if domain_of(entity) not in ("climate", "water_heater"):
        return None
    return {
        "domain": domain_of(entity),
        "service": "set_temperature",
        "data": {"temperature": value},
        "expect": {"attribute": "temperature", "value": value},
    }


def tank_setpoint(device, model):
    learned = ((model or {}).get("params") or {}).get("setpoint_c")
    return learned or device.setpoint_c or SETPOINT_C


def command_for(device, plan, model):
    """{"domain", "service", "data", "expect", "value", "reason"} for the plan's first hour, or None."""
    entity = device.control
    if not entity:
        return None
    if device.kind == DeviceKind.BATTERY:
        kw = round(first_hour(plan.charge) - first_hour(plan.discharge), 2)
        if domain_of(entity) in ("number", "input_number"):
            call = {"domain": domain_of(entity), "service": "set_value", "data": {"value": kw}, "expect": {"state": kw}}
        elif domain_of(entity) == "select":
            option = "charge" if kw > IDLE_KW else "discharge" if kw < -IDLE_KW else "idle"
            call = {
                "domain": "select",
                "service": "select_option",
                "data": {"option": option},
                "expect": {"state": option},
            }
        else:
            return None
        return {**call, "value": kw, "reason": "batteria secondo il piano"}
    planned = plan.devices.get(device.id)
    if planned is None:
        return None
    if device.kind == DeviceKind.WATER_HEATER:
        kw = first_hour(planned["kw"])
        setpoint = tank_setpoint(device, model)
        heat_per_c = model["params"]["heat_per_c_kwh"]
        # the temperature the plan wants at the end of the hour, inside the tank's band
        target = setpoint - TANK_BELOW_C + planned["heat"][3] / heat_per_c if kw > IDLE_KW else setpoint - TANK_BELOW_C
        target = float(round(min(max(target, setpoint - TANK_BELOW_C), setpoint + TANK_ABOVE_C)))
        call = set_temperature(entity, target) or on_off(entity, kw > IDLE_KW)
        return call and {
            **call,
            "value": target if "temperature" in call["data"] else kw,
            "reason": "acqua calda secondo il piano",
        }
    if device.kind == DeviceKind.HEAT_PUMP:
        setpoint = round(planned["temp"][0] * 2) / 2  # thermostats take half degrees
        call = set_temperature(entity, setpoint) or on_off(entity, bool(planned["running"][0]))
        return call and {**call, "value": setpoint, "reason": "temperatura secondo il piano"}
    if device.kind == DeviceKind.DEHUMIDIFIER:
        on = bool(planned["on"][0])
        call = on_off(entity, on)
        return call and {**call, "value": float(on), "reason": "umidità secondo il piano"}
    if device.kind == DeviceKind.SHIFTABLE_CYCLE:
        if not any(start == 0 for start in planned["starts"].values()):
            return None  # its start is later: nothing to do now
        if domain_of(entity) == "button":
            call = {"domain": "button", "service": "press", "data": {}, "expect": {}}
        else:
            call = on_off(entity, True)
        return call and {**call, "value": 1.0, "reason": "avvio del ciclo secondo il piano"}
    return None
