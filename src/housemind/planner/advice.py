"""The plan as concrete advice, one sentence per device (RF-12, HOUSE-105).

Every device in the plan gets what to do and when, in local time: when to start a cycle, with the span in which
starting costs about the same; when to heat the water; when to run the dehumidifier; the thermostat's setpoint for
the heat pump; when to charge and use the battery. A sentence is in Italian, as the family reads it.
"""

from dataclasses import dataclass
from datetime import timedelta

import numpy as np

from housemind.common.units import temperature

STEP = timedelta(minutes=15)
MIN_KW = 0.05
CLOSE_EUR = 0.02  # a start that costs this much more than the best is as good as the best
CLOSE_SHARE = 0.05
STORED_SHARE = 0.9  # a kWh the battery stores is worth this share of a kWh bought, after its losses


@dataclass
class Advice:
    device: str
    text: str
    at: object  # when it should be acted on, UTC
    now: bool = False  # something to do within the next quarter of an hour


def spans(times, values, step=STEP):
    """Consecutive steps above MIN_KW (or true), as (start, end) pairs."""
    found, current = [], None
    for t, v in zip(times, values, strict=True):
        if v > MIN_KW if isinstance(v, float | int) and not isinstance(v, bool) else v:
            current = (current[0] if current else t, t + step)
        elif current:
            found.append(current)
            current = None
    if current:
        found.append(current)
    return found


def clock(t, tz):
    return f"{t.astimezone(tz):%H:%M}"


def span_text(found, tz, limit=3):
    if len(found) == 1 and found[0][1] - found[0][0] >= timedelta(hours=24):
        return "for all of the next 24 hours"
    return ", ".join(f"{clock(a, tz)}-{clock(b, tz)}" for a, b in found[:limit])


def start_window(plan, price, profile, options, best):
    """The steps around the planned start where starting the cycle costs about the same, as (first, last)."""
    grid = np.asarray(plan.grid)

    def cost(k):
        steps = np.arange(k, min(k + len(profile), len(grid)))
        return float(np.sum(price[steps] * profile[: len(steps)])) * 0.25

    allowed = set(int(o) for o in options)
    best_cost = cost(best)
    margin = max(CLOSE_EUR, CLOSE_SHARE * abs(best_cost))
    first = last = best
    while first - 1 in allowed and abs(cost(first - 1) - best_cost) <= margin:
        first -= 1
    while last + 1 in allowed and abs(cost(last + 1) - best_cost) <= margin:
        last += 1
    return first, last


def marginal_price(plan, buy, sell):
    """What one more kWh costs at each step: the buying price when the plan buys, what selling would have earned
    when it sells, and when the battery balances the home, the energy it would have stored for later."""
    grid = np.asarray(plan.grid)
    stored = STORED_SHARE * float(np.mean(buy))
    return np.where(grid > MIN_KW, buy, np.where(grid < -MIN_KW, sell, stored))


def for_cycle(device, planned, plan, tz, label, price):
    found = []
    profile = np.array(planned["profile"])
    for key, start in planned["starts"].items():
        options = planned["options"].get(key, [start])
        first, last = start_window(plan, price, profile, options, start)
        a, b = plan.times[first], plan.times[last]
        when = f"at {clock(a, tz)}" if first == last else f"between {clock(a, tz)} and {clock(b, tz)}"
        found.append(Advice(device.id, f"Start the {label} {when}.", a, now=first == 0))
    return found


def for_tank(device, planned, plan, tz, label):
    on = spans(plan.times, planned["kw"])
    if not on:
        return [Advice(device.id, f"No need to heat the water ({label}) in the next 24 hours.", plan.times[0])]
    a, b = on[0]
    if a == plan.times[0]:
        return [Advice(device.id, f"Heat the water ({label}) now, until {clock(b, tz)}.", a, now=True)]
    return [Advice(device.id, f"Heat the water ({label}) {span_text(on, tz)}.", a)]


def for_dehumidifier(device, planned, plan, tz, label):
    on = spans(plan.times, planned["kw"])
    if not on:
        return [Advice(device.id, f"Keep the {label} off in the next 24 hours.", plan.times[0])]
    return [Advice(device.id, f"Turn on the {label} {span_text(on, tz)}.", on[0][0], now=on[0][0] == plan.times[0])]


def for_heat_pump(device, planned, plan, tz, label, units="metric"):
    text = f"Set the thermostat ({label}) to {temperature(planned['temp'][0], units)} for the next hour"
    # one value an hour from the hour the plan starts in: a plan made within the hour has one hour more (HOUSE-128)
    first = plan.times[0].replace(minute=0, second=0, microsecond=0)
    hours = [first + k * timedelta(hours=1) for k in range(len(planned["running"]))]
    running = spans(hours, planned["running"], timedelta(hours=1))
    text += f"; running {span_text(running, tz)}." if running else "; it can stay off."
    return [Advice(device.id, text, plan.times[0], now=True)]


def for_battery(plan, tz):
    parts = []
    for verb, values in (("Charge", plan.charge), ("Use", plan.discharge)):
        found = spans(plan.times, values)
        if found:
            parts.append(f"{verb} the battery {span_text(found, tz)}")
    if not parts:
        return []
    return [Advice("battery", "; ".join(parts) + ".", plan.times[0])]


def advise(plan, config, tz, buy, sell):
    """[Advice] for every device the plan moves; empty for a safe plan, where every device keeps its controller."""
    if plan.fallback:
        return []
    price = marginal_price(plan, np.asarray(buy), np.asarray(sell))
    found = for_battery(plan, tz)
    for device_id, planned in plan.devices.items():
        device = config.device(device_id)
        label = device.id.replace("_", " ")
        if planned["kind"] == "cycle":
            found += for_cycle(device, planned, plan, tz, label, price)
        elif planned["kind"] == "tank":
            found += for_tank(device, planned, plan, tz, label)
        elif planned["kind"] == "humidity":
            found += for_dehumidifier(device, planned, plan, tz, label)
        elif planned["kind"] == "heat_pump":
            found += for_heat_pump(device, planned, plan, tz, label, config.home.units)
    return found
