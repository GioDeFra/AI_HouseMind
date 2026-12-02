"""Commands for the devices in automatic mode (HOUSE-118, HOUSE-119, D-36).

After each plan, the first hour of every device in automatic mode becomes one Home Assistant service call on the
entity chosen in the setup: the battery's power (a ``number``, kW, positive when charging) or its mode (a
``select``: ``charge`` from the grid, or ``self_consumption``); the setpoint of the water heater and of the heat pump; the start of a cycle;
the dehumidifier on or off. A device whose entity is of another kind stays in advice.

Safety comes first (RNF-07): every command is checked against the device's limits and the comfort band before it is
sent, and refused otherwise. The connector sends it and reads back whether the device followed; a change made by
hand always wins and pauses the device, and repeated failures bring it back to advice (``on_result``).
"""

from datetime import timedelta

import numpy as np

from housemind.common.units import to_fahrenheit
from housemind.common.config import DeviceKind
from housemind.planner.device_models import TANK_ABOVE_C, TANK_BELOW_C
from housemind.planner.home import GRID_CHARGE_KW, rule

IDLE_KW = 0.05
SAFE_TANK_C = (30.0, 80.0)
SAFE_ROOM_C = (10.0, 30.0)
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


def in_home_units(call, units):
    """The call as Home Assistant takes it: a thermostat of a home on the imperial system is set in whole °F, the
    plan and its checks stay in °C (HOUSE-145)."""
    if units != "imperial" or "temperature" not in call["data"]:
        return call
    value = float(round(to_fahrenheit(call["data"]["temperature"])))
    return {**call, "data": {**call["data"], "temperature": value}, "expect": {**call["expect"], "value": value}}


def tank_setpoint(device, model):
    learned = ((model or {}).get("params") or {}).get("setpoint_c")
    return learned or device.setpoint_c or SETPOINT_C


def command_for(device, plan, model):
    """{"domain", "service", "data", "expect", "value", "reason"} for the plan's first hour, or None."""
    entity = device.control
    if not entity:
        return None
    if device.kind == DeviceKind.BATTERY:
        # the battery on its own rule (D-78): it covers the home by itself, and charges from the grid only when the
        # plan wants to; a power entity gets the hour's expected surplus or deficit, which is the rule an hour at a time
        grid_charge = first_hour(plan.grid_charge_kw)
        charging = grid_charge > GRID_CHARGE_KW
        if domain_of(entity) in ("number", "input_number"):
            net = first_hour(plan.net_kw)
            kw = grid_charge if charging else -net  # within what the battery can take or give
            kw = round(min(max(kw, -(device.max_discharge_kw or device.capacity_kwh)), device.max_charge_kw or kw), 2)
            call = {"domain": domain_of(entity), "service": "set_value", "data": {"value": kw}, "expect": {"state": kw}}
        elif domain_of(entity) == "select":
            kw = round(grid_charge, 2) if charging else 0.0
            option = "charge" if charging else "self_consumption"
            call = {
                "domain": "select",
                "service": "select_option",
                "data": {"option": option},
                "expect": {"state": option},
            }
        else:
            return None
        return {**call, "value": kw, "reason": "battery as planned"}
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
            "reason": "hot water as planned",
        }
    if device.kind == DeviceKind.HEAT_PUMP:
        # inside the comfort band of the hour, then in half degrees as thermostats take them
        setpoint = round(min(max(planned["temp"][0], planned["low"][0]), planned["high"][0]) * 2) / 2
        call = set_temperature(entity, setpoint) or on_off(entity, bool(planned["running"][0]))
        return call and {**call, "value": setpoint, "reason": "temperature as planned"}
    if device.kind == DeviceKind.DEHUMIDIFIER:
        on = bool(planned["on"][0])
        call = on_off(entity, on)
        return call and {**call, "value": float(on), "reason": "humidity as planned"}
    if device.kind == DeviceKind.SHIFTABLE_CYCLE:
        if not any(start == 0 for start in planned["starts"].values()):
            return None  # its start is later: nothing to do now
        if domain_of(entity) in ("button", "input_button"):
            call = {"domain": domain_of(entity), "service": "press", "data": {}, "expect": {}}
        else:
            call = on_off(entity, True)
        return call and {**call, "value": 1.0, "reason": "cycle start as planned"}
    return None


def problems(device, command, plan, rules, model):
    """Why ``command`` must not be sent (RNF-07): limits of the device, comfort band; empty when it is safe."""
    found = []
    value = command["value"]
    if device.kind == DeviceKind.BATTERY:
        if value > (device.max_charge_kw or device.capacity_kwh) + 1e-6:
            found.append(f"charge of {value} kW above the maximum")
        if -value > (device.max_discharge_kw or device.capacity_kwh) + 1e-6:
            found.append(f"discharge of {-value} kW above the maximum")
        reserve = rule(rules, "battery_reserve", device.id)
        lowest = (reserve["percent"] if reserve else 10.0) / 100 * device.capacity_kwh
        if plan.soc and min(plan.soc[:4]) < lowest - 1e-6:
            found.append("the charge would fall below the reserve")
    elif device.kind == DeviceKind.WATER_HEATER and "temperature" in command["data"]:
        setpoint = tank_setpoint(device, model)
        low, high = max(SAFE_TANK_C[0], setpoint - TANK_BELOW_C), min(SAFE_TANK_C[1], setpoint + TANK_ABOVE_C)
        if not low <= value <= high:
            found.append(f"water temperature {value} °C outside {low:g}-{high:g} °C")
    elif device.kind == DeviceKind.HEAT_PUMP and "temperature" in command["data"]:
        planned = plan.devices[device.id]
        low, high = max(SAFE_ROOM_C[0], planned["low"][0]), min(SAFE_ROOM_C[1], planned["high"][0])
        if not low - 0.25 <= value <= high + 0.25:  # half degrees of the thermostat
            found.append(f"temperature {value} °C outside the comfort band {low:g}-{high:g} °C")
    return found
