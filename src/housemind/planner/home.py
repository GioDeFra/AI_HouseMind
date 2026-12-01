"""The plan of the whole home from what the planner knows: forecasts, device models, rules, readings, state.

Each device enters the plan only if the home has it and its model is ready (D-69); the others run on their own
controllers and stay inside the forecast consumption. The battery needs no model: its limits are in the home
file. The program is the study's (``optimizer.py``); here are its inputs, on 96 steps of 15 minutes from the
start of the plan, and the checks on what comes out.

Safety comes first (RNF-07). Missing forecasts give no plan: the battery stays as it is and every device keeps
its own controller (D-50). If the solver finds no plan within its time limit (D-70), or the plan breaks a limit,
the battery falls back on the battery-only program of D-50 and every other device keeps its own controller.
"""

import math
import time
from dataclasses import dataclass, field
from datetime import timedelta
from zoneinfo import ZoneInfo

import numpy as np

from housemind.common.config import DeviceKind
from housemind.common.presence import asleep
from housemind.planner import optimizer as opt
from housemind.planner.battery import EFFICIENCY, RESERVE, plan_battery
from housemind.planner.device_models import BACKUP_BELOW_C, WARM_C, hour_terms, hp_effect, occupancy_terms, w_from
from housemind.planner.tariff import buy_price

STEP = timedelta(minutes=15)
STEPS = 96
STEP_H = 0.25
HOUR = timedelta(hours=1)
SHORT = 8  # steps taken from the 2-hour forecasts
THERMOSTAT_DEADBAND_C = 1.5  # the water heater's own thermostat switches on this far below its setpoint
HUMIDITY_LOW, HUMIDITY_HIGH, HUMIDITY_LIMIT = 45.0, 55.0, 60.0  # % relative humidity (flexible/01)
AWAY_HUMIDITY = 3.0  # the top of the humidity band rises this much with the home empty (58 % in flexible/01)
AWAY_WIDEN_C = 1.5  # the comfort band widens this much with the home empty, unless a rule says otherwise
HOT_WATER_DAYS = 3  # days of the water heater's own power the hot water forecast needs
TOLERANCE = 1e-4


@dataclass
class Known:
    """What the planner knows when it plans; times in UTC."""

    config: object
    start: object  # a quarter of an hour
    forecasts: dict  # (quantity, horizon) -> ForecastsUpdated
    models: dict = field(default_factory=dict)  # device id -> model dict (DevicesUpdated)
    rules: list = field(default_factory=list)
    comfort_level: str = "balanced"
    series: dict = field(default_factory=dict)  # quantity -> {start: value}, every 15 minutes
    weather: dict = field(default_factory=dict)  # valid hour -> (temperature °C, irradiance W/m², humidity %)
    requests: list = field(
        default_factory=list
    )  # open "start when convenient" requests: dicts with id, device, finish_by
    state: dict = field(default_factory=dict)
    presence: dict | None = None  # home empty and night now, the periods the home was empty, the sleep schedule


GRID_CHARGE_KW = 0.05  # below this a planned charge from the grid is noise of the forecasts


@dataclass
class HomePlan:
    """The plan as the planner keeps it: every 15-minute step from ``times[0]``."""

    times: list
    charge: list
    discharge: list
    soc: list
    grid: list
    cost_eur: float
    cost_without_eur: float
    fallback: bool
    reason: str = ""
    devices: dict = field(default_factory=dict)  # device id -> {"kind", "kw" per step, plus what the kind needs}
    left_alone: dict = field(default_factory=dict)  # device id -> why it is not in the plan
    solve_s: float = 0.0
    violations: list = field(default_factory=list)
    without_kw: list = field(default_factory=list)  # the grid without HouseMind: every device on its controller

    @property
    def saving_eur(self):
        return self.cost_without_eur - self.cost_eur

    @property
    def net_kw(self):
        """What the home draws from the grid each step before the battery: the planned devices included."""
        return np.asarray(self.grid) - np.asarray(self.charge) + np.asarray(self.discharge)

    @property
    def grid_charge_kw(self):
        """The part of each step's charge the plan takes from the grid, beyond the forecast surplus."""
        return np.maximum(np.asarray(self.charge) - np.maximum(-self.net_kw, 0.0), 0.0)


def battery_rule(net_kw, grid_charge_kw):
    """(charge, discharge) of the battery in a step (D-78, the notebook's ``BATTERY_IN_REPLAY = "rule"``): it stores
    any surplus and covers any deficit on its own, and charges from the grid only when the plan meant to, at a cheap
    hour. Following the planned power instead covers less over the year, because the plan's surplus and deficit are
    forecasts; the plan still models the battery, to place the other devices around it."""
    if grid_charge_kw > GRID_CHARGE_KW:
        return max(max(-net_kw, 0.0), grid_charge_kw), 0.0
    return max(-net_kw, 0.0), max(net_kw, 0.0)


def rule(rules, kind, device=None):
    found = next((r for r in rules if r["type"] == kind and (device is None or r.get("device") == device)), None)
    return found["params"] if found else None


def rules_of(rules, kind, device=None):
    """The params of every rule of a type, the base one and those added by the user (D-80)."""
    return [r["params"] for r in rules if r["type"] == kind and (device is None or r.get("device") == device)]


def window(rule, t):
    """Whether the local time ``t`` falls in the hours of a rule with ``from`` and ``to``."""
    return inside(t.hour * 60 + t.minute, minutes(rule["from"]), minutes(rule["to"]))


def minutes(text):
    return int(text[:2]) * 60 + int(text[3:5])


def inside(minute, a, b):
    """A span of the day from minute a to minute b; it may cross midnight."""
    return (a <= minute < b) if a < b else (minute >= a or minute < b)


def per_step(known, quantity):
    """p50 of ``quantity`` for each step: the 2-hour forecast for the first steps, then the 24-hour one; None where
    neither covers the step. A plan made again within the hour reaches past the end of the 24-hour forecast: its
    last steps take the forecast of the same hour a day earlier."""
    times = [known.start + k * STEP for k in range(STEPS)]
    long = known.forecasts.get((quantity, "24h"))
    hourly = {s.valid_at: s.p50 for s in long.steps} if long else {}
    hours = [t - timedelta(minutes=t.minute) for t in times]
    values = [hourly.get(h, hourly.get(h - timedelta(days=1))) for h in hours]
    short = known.forecasts.get((quantity, "2h"))
    if short is not None and short.issued_at <= known.start:
        fine = {s.valid_at: s.p50 for s in short.steps}
        for k in range(SHORT):
            values[k] = fine.get(times[k], values[k])
    return values


def past_mean(series, times, days=7):
    """kW of a device at each step: the mean of the same step on the previous ``days`` days measured; 0 without."""
    out = []
    for t in times:
        found = [v for d in range(1, days + 1) if (v := series.get(t - timedelta(days=d))) is not None]
        out.append(float(np.mean(found)) if found else 0.0)
    return np.array(out)


def latest(series, before):
    found = [(t, v) for t, v in series.items() if t <= before and v is not None]
    return max(found)[1] if found else None


def weather_hours(known, hours):
    """Outdoor temperature, irradiance (kW/m²) and humidity of each hour; the last known value where missing."""
    rows, last = [], (15.0, 0.0, 60.0)
    for t in hours:
        found = known.weather.get(t)
        if found:
            last = tuple(v if v is not None else last[k] for k, v in enumerate(found))
        rows.append(last)
    out = np.array(rows, dtype=float)
    return out[:, 0], out[:, 1] / 1000, out[:, 2]


def is_cooling(known):
    """The heat pump cools when the mean outdoor temperature of the last 24 hours is above WARM_C (optimizer/01)."""
    past = [known.weather[t][0] for t in known.weather if known.start - 24 * HOUR <= t < known.start]
    past = [v for v in past if v is not None]
    if not past:  # no past hours stored yet: the next 24
        past = [
            v[0] for t, v in known.weather.items() if known.start <= t < known.start + 24 * HOUR and v[0] is not None
        ]
    return bool(past) and float(np.mean(past)) > WARM_C


def away_hours(known, hours):
    """Whether the home is empty in each hour: measured for the hour under way, then as on the same hour a week
    before (optimizer/01); never without a source of home empty (HOUSE-104)."""
    presence = known.presence
    if not presence or not presence.get("declared"):
        return np.zeros(len(hours), dtype=bool)
    empty = presence.get("empty", [])

    def empty_at(t):
        return any(a <= t < b for a, b in empty)

    return np.array([presence["away"] if i == 0 else empty_at(t - timedelta(days=7)) for i, t in enumerate(hours)])


def night_steps(known, local):
    """Whether each step falls in the night: measured now for the first hour, then the sleep schedule (D-41)."""
    presence = known.presence
    if not presence:
        return np.zeros(len(local), dtype=bool)
    schedule = presence.get("schedule")
    return np.array(
        [presence["night"] if k < 4 else bool(schedule) and asleep(schedule, t) for k, t in enumerate(local)]
    )


def hot_water(series, times, cop, loss_per_step, fallback):
    """Heat drawn from the tank at each step, kWh: what the water heater put back on the same step of the last
    7 days, less the standing losses; flat at ``fallback`` with fewer than HOT_WATER_DAYS days of its power."""
    days = [[series.get(t - timedelta(days=d)) for t in times] for d in range(1, 8)]
    days = [day for day in days if sum(v is not None for v in day) > 0.9 * len(times)]
    if len(days) < HOT_WATER_DAYS:
        return np.full(len(times), fallback)
    put_back = np.array([[cop * (v or 0.0) * STEP_H for v in day] for day in days]).mean(axis=0)
    total = put_back.sum()
    # the losses are spread over the day: what is left of the heat put back was drawn, at the times it was put back
    return put_back * (max(total - loss_per_step * len(times), 0.0) / total) if total > 0 else put_back


def ready_models(known):
    """({device: model} in the plan, {device: reason} left on its own controller)."""
    in_plan, left = {}, {}
    open_cycles = {r["device"] for r in known.requests}
    for device in known.config.devices:
        if device.kind == DeviceKind.BATTERY:
            continue
        model = known.models.get(device.id)
        if model is None:
            left[device.id] = "no model yet"
        elif not model.get("ready"):
            left[device.id] = model.get("reason") or "model not ready"
        elif device.kind == DeviceKind.HEAT_PUMP and not device.managed:
            left[device.id] = "forecast: its own thermostat runs it (D-67)"
        elif (
            device.kind == DeviceKind.HEAT_PUMP
            and latest(known.series.get("indoor_temperature", {}), known.start) is None
        ):
            left[device.id] = "the indoor temperature of now is missing"
        elif device.kind == DeviceKind.HEAT_PUMP and season_of(known) not in model["params"].get("seasons", []):
            left[device.id] = "the thermal model does not know this season yet"
        elif device.kind == DeviceKind.SHIFTABLE_CYCLE and device.id not in open_cycles:
            left[device.id] = "no cycle to start"
        elif device.kind == DeviceKind.DEHUMIDIFIER and not readings_for_humidity(known):
            left[device.id] = "the indoor temperature and humidity of now are missing"
        elif device.kind == DeviceKind.EV_CHARGER:
            left[device.id] = "the electric car comes in a later milestone"
        else:
            in_plan[device.id] = model
    return in_plan, left


def season_of(known):
    return "cool" if is_cooling(known) else "heat"


def readings_for_humidity(known):
    temp = latest(known.series.get("indoor_temperature", {}), known.start)
    rh = latest(known.series.get("indoor_humidity", {}), known.start)
    return temp is not None and rh is not None


def build(known):
    """(Problem, details) for the plan from ``known.start``, or (None, reason) when a forecast is missing."""
    config, start = known.config, known.start
    tz = ZoneInfo(config.home.timezone)
    times = [start + k * STEP for k in range(STEPS)]
    local = [t.astimezone(tz) for t in times]
    consumption = per_step(known, "consumption")
    base = per_step(known, "non_controllable")
    if all(v is not None and math.isfinite(v) for v in base):
        # the forecast without the measured devices, plus their usual power: the same whole, with the devices' part
        # from their own sensors instead of from the model, so the plan starts from what it cannot move (D-42)
        measured = [d.id for d in config.devices if d.kind != DeviceKind.BATTERY and d.power]
        usual = sum((past_mean(known.series.get(f"device:{d}", {}), times) for d in measured), np.zeros(STEPS))
        consumption = (np.array(base) + usual).tolist()
    pv = per_step(known, "pv") if config.sensors.pv else [0.0] * STEPS
    if any(v is None or not math.isfinite(v) for v in consumption + pv):
        return None, "forecasts missing"
    buy_eur = np.array([buy_price(config.tariff, t) for t in local])
    sell_eur = np.full(STEPS, config.tariff.sell_eur_kwh)
    mean_buy = float(buy_eur.mean()) or 1.0
    in_plan, left = ready_models(known)
    # the plan decides these devices: their usual power comes out of the forecast consumption
    planned_kw = np.zeros(STEPS)
    for device_id in in_plan:
        planned_kw += past_mean(known.series.get(f"device:{device_id}", {}), times)
    other = np.maximum(np.array(consumption) - planned_kw, 0.0)
    heat_pump = next((d for d in config.devices if d.kind == DeviceKind.HEAT_PUMP), None)
    hp_forecast = per_step(known, "heat_pump") if heat_pump is not None else [None]
    if heat_pump is not None and heat_pump.id not in in_plan and all(v is not None for v in hp_forecast):
        # a heat pump left to its thermostat: its own forecast in place of its usual share of the consumption (D-67)
        usual = past_mean(known.series.get(f"device:{heat_pump.id}", {}), times)
        other = np.maximum(other - usual, 0.0) + np.maximum(np.array(hp_forecast), 0.0)
    known_load = other - np.maximum(np.array(pv), 0.0)
    offset = start.minute // 15
    problem = opt.Problem(
        STEP_H,
        STEPS,
        known_load,
        buy_eur / mean_buy,
        sell_eur / mean_buy,
        cooling=is_cooling(known),
        weights=opt.Weights().at_level(known.comfort_level),
        offset=offset,
        contracted_kw=config.tariff.contracted_kw,
    )
    battery = next((d for d in config.devices if d.kind == DeviceKind.BATTERY), None)
    state = known.state
    if battery is not None:
        reserve = rule(known.rules, "battery_reserve")
        soc_min = min(max((reserve["percent"] / 100) if reserve else RESERVE, 0.0), 1.0) * battery.capacity_kwh
        # measured on the home (HOUSE-108): the efficiency found, and never more capacity than declared
        fitted = known.models.get(battery.id, {})
        fitted = fitted.get("params", {}) if fitted.get("ready") else {}
        capacity = min(battery.capacity_kwh, fitted.get("capacity_kwh", battery.capacity_kwh))
        soc_min = min(soc_min, capacity)
        efficiency = fitted.get("efficiency", EFFICIENCY)
        problem.battery = opt.Battery(
            battery.max_charge_kw or battery.capacity_kwh / 2,
            battery.max_discharge_kw or battery.capacity_kwh / 2,
            efficiency,
            soc_min,
            capacity,
            min(max(state.get("soc_kwh", capacity / 2), soc_min), capacity),
            stored_value=efficiency,  # a kWh left at the end is worth what it saves later, at a mean price (D-50)
        )
        windows = rules_of(known.rules, "battery_window")
        if windows:  # a higher reserve in some hours, added by the user (D-80): a soft limit of the optimizer
            floors = [max([w["percent"] / 100 * capacity for w in windows if window(w, t)], default=0.0) for t in local]
            problem.battery.floors = np.minimum(np.array(floors), capacity)
    hours = [start - timedelta(minutes=start.minute) + i * HOUR for i in range(problem.hours)]
    sin_h, cos_h = hour_terms([t.astimezone(tz).hour for t in hours])
    t_out, sun, rh_out = weather_hours(known, hours)
    away = away_hours(known, hours)
    occupied = (~away).astype(float)
    night = night_steps(known, local)
    cooling = problem.cooling
    details = {"times": times, "buy_eur": buy_eur, "sell_eur": sell_eur, "mean_buy": mean_buy, "in_plan": {}}
    details["left_alone"] = left
    details["consumption"], details["pv"] = np.array(consumption), np.maximum(np.array(pv), 0.0)
    details["without_kw"] = details["consumption"] - details["pv"]
    for device_id, model in in_plan.items():
        device = config.device(device_id)
        params = model["params"]
        if device.kind == DeviceKind.WATER_HEATER:
            heat_per_c = params["heat_per_c_kwh"]
            e_set = params["e_set_kwh"]
            ready = rule(known.rules, "hot_water_ready", device_id)
            at = minutes(ready["at"]) if ready else None
            problem.tank = opt.Tank(
                params["heat_pump_kw"],
                params.get("resistance_kw", 0.0),
                params["cop"],
                params["standing_loss_kwh_per_day"] / 96,
                params["e_max_kwh"],
                e_set,
                e_set - THERMOSTAT_DEADBAND_C * heat_per_c,
                min(max(state.get(f"heat:{device_id}", e_set), 0.0), params["e_max_kwh"]),
                hot_water(
                    known.series.get(f"device:{device_id}", {}),
                    times,
                    params["cop"],
                    params["standing_loss_kwh_per_day"] / 96,
                    params["drawn_kwh_per_day"] / 96,
                ),
                ready_steps=[k for k, t in enumerate(local) if at is not None and t.hour * 60 + t.minute == at],
            )
            details["in_plan"][device_id] = "tank"
        elif device.kind == DeviceKind.SHIFTABLE_CYCLE:
            profile = np.array(params["profile_kw"])
            length = len(profile)
            spans = [(minutes(q["from"]), minutes(q["to"])) for q in rules_of(known.rules, "quiet_hours", device_id)]
            # finished by a time of day (D-80): the first time it comes in the plan, the earliest of the rules
            ends = [
                k
                for k in range(1, STEPS + 1)
                for f in rules_of(known.rules, "finish_by", device_id)
                if (local[0] + k * STEP).strftime("%H:%M") == f["at"]
            ]
            deadline = min(ends) if ends else None
            for request in [r for r in known.requests if r["device"] == device_id]:
                finish = (request["finish_by"] - start) // STEP
                last = max(min(finish - length, STEPS - length), 0)

                def quiet_at(k, spans=spans):  # its quiet hours, and the night of the home (D-41)
                    t = local[min(k, STEPS - 1)]
                    return night[min(k, STEPS - 1)] or any(inside(t.hour * 60 + t.minute, a, b) for a, b in spans)

                quiet = quiet_at if spans or night.any() else None
                options = opt.cycle_options(0, last, length, quiet=quiet, deadline=deadline)
                after = None
                if device.after:
                    after = next((r["id"] for r in known.requests if r["device"] == device.after), None)
                problem.cycles.append(opt.Cycle(request["id"], profile, options, after=after))
                # without HouseMind the cycle starts as soon as it is loaded
                details["without_kw"][: min(length, STEPS)] += profile[:STEPS]
            details["in_plan"][device_id] = "cycle"
        elif device.kind == DeviceKind.DEHUMIDIFIER:
            coef = np.array(params["coefficients"])
            temp_now = latest(known.series["indoor_temperature"], start)
            rh_now = latest(known.series["indoor_humidity"], start)
            temp_ref = np.array(
                [
                    v if (v := known.series["indoor_temperature"].get(t - timedelta(days=1))) is not None else temp_now
                    for t in hours
                ]
            )
            top = rule(known.rules, "humidity_max", device_id)
            high = (top["percent"] if top else HUMIDITY_HIGH) + AWAY_HUMIDITY * away
            problem.dehumidifier = opt.Dehumidifier(
                coef,
                np.full(problem.hours, params["on_kw"]),
                float(w_from(rh_now, temp_now)),
                w_from(rh_out, t_out),
                occupancy_terms(occupied, sin_h, cos_h).dot(coef[4:]),
                w_from(high, temp_ref),
                w_from(HUMIDITY_LIMIT, temp_ref),
                w_from(HUMIDITY_LOW, temp_ref),
                bool(state.get(f"on:{device_id}", False)),
            )
            hp_steps = per_step(known, "heat_pump") if heat_pump is not None else [0.0] * STEPS
            if any(v is None for v in hp_steps):
                hp_steps = past_mean(known.series.get(f"device:{heat_pump.id}", {}), times)
            hp_steps = np.r_[np.full(offset, hp_steps[0]), np.asarray(hp_steps, dtype=float)]
            problem.hp_forecast = np.array([hp_steps[4 * i : 4 * i + 4].mean() for i in range(problem.hours)])
            details["in_plan"][device_id] = "humidity"
        elif device.kind == DeviceKind.HEAT_PUMP:
            coef, slopes = np.array(params["coefficients"]), np.array(params["slopes"])
            season = "cool" if cooling else "heat"
            band = rule(known.rules, f"comfort_{season}", device_id) or {"min_c": 20.0, "max_c": 22.0}
            low, high = np.full(problem.hours, band["min_c"]), np.full(problem.hours, band["max_c"])
            for w in rules_of(known.rules, "temperature_window", device_id):  # a band for some hours (D-80)
                at = np.array([window(w, t.astimezone(tz)) for t in hours])
                low[at], high[at] = w["min_c"], w["max_c"]
            widen = rule(known.rules, "away_widen", device_id)
            wider = (widen["degrees"] if widen else AWAY_WIDEN_C) * away  # the home empty: a wider band
            min_on = rule(known.rules, "heat_pump_min_on", device_id)
            temp_now = latest(known.series["indoor_temperature"], start)
            on_hours = int(state.get(f"on_hours:{device_id}", 0))
            problem.heat_pump = opt.HeatPump(
                coef,
                hp_effect(coef, slopes, cooling, t_out),
                t_out,
                sun,
                occupancy_terms(occupied, sin_h, cos_h).dot(coef[5:]),
                low - wider,
                high + wider,
                float(temp_now),
                params["max_kw"],
                params["compressor_kw"],
                params["standby_kw"],
                params["min_kw"],
                params["rise_kw"],
                int(min_on["hours"]) if min_on else 2,
                BACKUP_BELOW_C,
                float(state.get(f"held:{device_id}", params["standby_kw"])),
                on_hours > 0,
                on_hours,
            )
            details["in_plan"][device_id] = "heat_pump"
    if problem.heat_pump is not None and problem.dehumidifier is None:  # a dehumidifier left alone still warms
        dehumidifier = next((d for d in config.devices if d.kind == DeviceKind.DEHUMIDIFIER), None)
        usual = past_mean(known.series.get(f"device:{dehumidifier.id}", {}), times) if dehumidifier else np.zeros(STEPS)
        usual = np.r_[np.full(offset, usual[0]), usual]
        problem.dehum_forecast = np.array([usual[4 * i : 4 * i + 4].mean() for i in range(problem.hours)])
    return problem, details


def check(plan, problem):
    """Limits the plan breaks, if any: it must be empty for the plan to be used (RNF-07)."""
    problems = []
    b = problem.battery
    if b is not None:
        if np.any(plan.charge < -TOLERANCE) or np.any(plan.charge > b.max_charge_kw + TOLERANCE):
            problems.append("charge power")
        if np.any(plan.discharge < -TOLERANCE) or np.any(plan.discharge > b.max_discharge_kw + TOLERANCE):
            problems.append("discharge power")
        if np.any(plan.soc < b.soc_min - TOLERANCE) or np.any(plan.soc > b.soc_max + TOLERANCE):
            problems.append("state of charge")
    t = problem.tank
    if t is not None:
        if np.any(plan.wh < -TOLERANCE) or np.any(plan.wh > t.kw + TOLERANCE):
            problems.append("water heater power")
        if np.any(plan.heat < -TOLERANCE) or np.any(plan.heat > t.e_max + TOLERANCE):
            problems.append("tank heat")
    hp = problem.heat_pump
    if hp is not None and (np.any(plan.hp < -TOLERANCE) or np.any(plan.hp > hp.max_kw + TOLERANCE)):
        problems.append("heat pump power")
    for c in problem.cycles:
        if plan.starts.get(c.key) not in set(c.options.tolist()):
            problems.append("cycle start")
    return problems


def cost_eur(grid_kw, buy, sell):
    grid = np.asarray(grid_kw, dtype=float)
    return float(np.sum(buy * np.maximum(grid, 0) - sell * np.maximum(-grid, 0)) * STEP_H)


def battery_only(known, details, reason, began):
    """The safe second plan: the battery alone on the program of D-50 (hourly), every device on its own controller."""
    config = known.config
    battery = next((d for d in config.devices if d.kind == DeviceKind.BATTERY), None)
    times, buy, sell = details["times"], details["buy_eur"], details["sell_eur"]
    reserve = rule(known.rules, "battery_reserve")
    safe = plan_battery(
        details["consumption"].reshape(-1, 4).mean(axis=1).tolist(),
        details["pv"].reshape(-1, 4).mean(axis=1).tolist(),
        buy.reshape(-1, 4).mean(axis=1).tolist(),
        config.tariff.sell_eur_kwh,
        battery,
        known.state.get("soc_kwh", battery.capacity_kwh / 2 if battery else 0.0),
        config.tariff.contracted_kw,
        (reserve["percent"] / 100) if reserve else RESERVE,
    )
    charge, discharge = np.repeat(safe.charge_kw, 4), np.repeat(safe.discharge_kw, 4)
    grid = details["without_kw"] + charge - discharge
    without = cost_eur(details["without_kw"], buy, sell)
    return HomePlan(
        times,
        charge.tolist(),
        discharge.tolist(),
        np.repeat(safe.soc_kwh, 4).tolist(),
        grid.tolist(),
        without if safe.fallback else without - safe.saving_eur,
        without,
        True,
        reason + ("" if safe.fallback else "; the battery follows the battery-only plan"),
        left_alone={**details["left_alone"], **{d: reason for d in details["in_plan"]}},
        solve_s=time.perf_counter() - began,
        without_kw=details["without_kw"].tolist(),
    )


def idle(known, reason):
    """No forecasts: no plan, the battery stays as it is and every device keeps its own controller (D-50)."""
    times = [known.start + k * STEP for k in range(STEPS)]
    soc = known.state.get("soc_kwh", 0.0)
    left = {d.id: reason for d in known.config.devices if d.kind != DeviceKind.BATTERY}
    zero = [0.0] * STEPS
    return HomePlan(times, zero, zero, [soc] * STEPS, zero, 0.0, 0.0, True, reason, left_alone=left)


def plan_home(known, attempts=opt.ATTEMPTS):
    """The plan of the home from ``known.start``: the optimizer, or the safe plans when it cannot be trusted."""
    began = time.perf_counter()
    problem, details = build(known)
    if problem is None:
        return idle(known, details)
    found = opt.solve(problem, attempts)
    if not found.found:
        return battery_only(known, details, f"no plan within the time limit ({found.status})", began)
    broken = check(found, problem)
    if broken:
        plan = battery_only(known, details, "limiti violati: " + ", ".join(broken), began)
        plan.violations = broken
        return plan
    buy, sell = details["buy_eur"], details["sell_eur"]
    b = problem.battery
    stored = (found.soc[-1] - b.soc0) * EFFICIENCY * details["mean_buy"] if b is not None else 0.0
    devices = {}
    for device_id, kind in details["in_plan"].items():
        if kind == "tank":
            devices[device_id] = {"kind": kind, "kw": (found.wh + found.res).tolist(), "heat": found.heat.tolist()}
        elif kind == "cycle":
            profile = np.array(known.models[device_id]["params"]["profile_kw"])
            starts = {r["id"]: found.starts[r["id"]] for r in known.requests if r["device"] == device_id}
            kw = np.zeros(STEPS)
            for k in starts.values():
                kw[k : k + len(profile)] += profile[: STEPS - k]
            options = {c.key: c.options.tolist() for c in problem.cycles if c.key in starts}
            devices[device_id] = {
                "kind": kind,
                "kw": kw.tolist(),
                "starts": starts,
                "length": len(profile),
                "profile": profile.tolist(),
                "options": options,
            }
        elif kind == "humidity":
            on = np.repeat(found.dehum_on, 4)[problem.offset : problem.offset + STEPS]
            kw = on * problem.dehumidifier.on_kw[0]
            devices[device_id] = {"kind": kind, "kw": kw.tolist(), "on": found.dehum_on.tolist()}
        elif kind == "heat_pump":
            kw = np.repeat(found.hp, 4)[problem.offset : problem.offset + STEPS]
            devices[device_id] = {
                "kind": kind,
                "kw": kw.tolist(),
                "hourly_kw": found.hp.tolist(),
                "running": found.hp_running.tolist(),
                "temp": found.temp.tolist(),  # the setpoint for the end of each hour
                "low": problem.heat_pump.low.tolist(),
                "high": problem.heat_pump.high.tolist(),
            }
    return HomePlan(
        details["times"],
        found.charge.tolist(),
        found.discharge.tolist(),
        found.soc.tolist(),
        found.grid.tolist(),
        cost_eur(found.grid, buy, sell) - stored,
        cost_eur(details["without_kw"], buy, sell),
        False,
        devices=devices,
        left_alone=details["left_alone"],
        solve_s=time.perf_counter() - began,
        without_kw=details["without_kw"].tolist(),
    )
