"""Closed-loop simulation: forecast, plan, act on what really happens, and again the next hour.

This is the test at system level (not only of the model): every hour the forecaster forecasts the next 24
hours with what it knows, the planner plans the battery, the first hour of the plan is carried out against
the real consumption and production, and the battery state that follows is the starting point of the next
plan. It answers the questions the requirements ask: how much the bill goes down against the home without
HouseMind, whether any limit was ever broken, and how much better perfect forecasts would do.

Run on a dataset with ``python -m housemind.simulation`` (see --help); the tests run it on a synthetic home.

``simulate_home`` does the same for every device (HOUSE-106): the planner of the service, with its own events and
database, on a home whose physics is known; the tests run it on a synthetic home with every device, and on this
machine the NIST replay of the study notebook checks the same on the real house.
"""

import argparse
import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.request import urlopen

import numpy as np

from housemind.common.config import load_config
from housemind.common.times import floor
from housemind.connector.monitoring import get, post
from housemind.forecaster.baseline import LEADS, baseline_forecast
from housemind.forecaster.data import Home, build_inputs, weather_from_dict
from housemind.forecaster.features import HOUR, table
from housemind.forecaster.metrics import pinball
from housemind.forecaster.model import ISSUE_EVERY, fit_parts, predict_parts, spec_for
from housemind.planner.battery import EFFICIENCY, RESERVE, plan_battery
from housemind.planner.job import battery_of
from housemind.planner.tariff import buy_price

METHODS = ("baseline", "model", "perfect")


@dataclass
class Result:
    method: str
    hours: int
    cost_eur: float
    cost_without_eur: float
    limit_breaks: int
    over_contract_hours: int
    fallback_hours: int
    forecast_pinball: float | None

    @property
    def saving(self):
        return 1 - self.cost_eur / self.cost_without_eur if self.cost_without_eur else 0.0


class Forecasts:
    """The 24-hour forecasts of one quantity at each hour, by method, from the data known so far.

    The model is the one the forecaster trains (same features, same parts), trained once on the data before
    ``train_until``. The inputs of every hour are computed on the whole series: they read only what has ended
    by their issue time (T3, checked in the tests).
    """

    def __init__(self, method, quantity, obs, home, train_until, weather=None):
        self.method, self.obs, self.home = method, obs, home
        self.model = None
        if method == "model":
            first = floor(min(obs), HOUR)
            self.inputs = build_inputs(
                home, {"target": obs}, weather_from_dict(weather or {}), first, max(obs) + 25 * HOUR, HOUR, 24
            )
            spec = spec_for(quantity, "24h", self.inputs.sources())
            every = ISSUE_EVERY // HOUR
            issues = np.arange(7 * 24, self.inputs.position(train_until) - 24, every)
            rows = table(spec.kind, "24h", self.inputs, issues)
            known = {c: v[rows["target"] + 1 <= self.inputs.position(train_until)] for c, v in rows.items()}
            self.model = {"spec": spec, "parts": fit_parts(known, spec), "band": None}

    def __call__(self, issue):
        """(p10, p50, p90) per hour from ``issue``; None where there is no forecast."""
        starts = [issue + k * HOUR for k in range(LEADS)]
        if self.method == "perfect":
            return [(v, v, v) if (v := self.obs.get(t)) is not None else None for t in starts]
        if self.method == "baseline":
            found = {t: (p10, p50, p90) for t, p10, p50, p90 in baseline_forecast(self.obs, issue, self.home.tz)}
            return [found.get(t) for t in starts]
        spec = self.model["spec"]
        rows = table(spec.kind, "24h", self.inputs, np.array([self.inputs.position(issue)]), training=False)
        q = predict_parts(self.model, rows)
        return [None if np.isnan(values).any() else tuple(values) for values in q]


def simulate(config, load, pv, start, end, method, weather=None):
    """Closed loop from ``start`` to ``end`` (UTC hours); ``load`` and ``pv`` are {start: kW}."""
    home = Home.of(config)
    tz = home.tz
    battery = battery_of(config)
    contracted = config.tariff.contracted_kw
    sell = config.tariff.sell_eur_kwh
    load_fc = Forecasts(method, "consumption", load, home, start, weather)
    pv_fc = Forecasts(method, "pv", pv, home, start, weather) if pv else None
    soc = battery.capacity_kwh / 2 if battery else 0.0
    soc_min = RESERVE * battery.capacity_kwh if battery else 0.0
    cost = cost_without = 0.0
    breaks = over = fallbacks = hours = 0
    errors = []
    t = start
    while t < end:
        if load.get(t) is None:
            t += HOUR
            continue
        starts = [t + k * HOUR for k in range(LEADS)]
        buy = [buy_price(config.tariff, s.astimezone(tz)) for s in starts]
        load_q = load_fc(t)
        pv_q = pv_fc(t) if pv_fc else [(0.0, 0.0, 0.0)] * LEADS
        plan = plan_battery(
            [q[1] if q else None for q in load_q],
            [q[1] if q else None for q in pv_q],
            buy,
            sell,
            battery,
            soc,
            contracted,
        )
        fallbacks += plan.fallback
        breaks += len(plan.violations)
        # carry out the first hour against what really happens; the battery itself never leaves its limits
        actual_load, actual_pv = load[t], pv.get(t, 0.0) if pv else 0.0
        if battery:
            charge = min(plan.charge_kw[0], (battery.capacity_kwh - soc) / EFFICIENCY)
            discharge = min(plan.discharge_kw[0], (soc - soc_min) * EFFICIENCY)
            soc += charge * EFFICIENCY - discharge / EFFICIENCY
            if soc < soc_min - 1e-6 or soc > battery.capacity_kwh + 1e-6:
                breaks += 1
        else:
            charge = discharge = 0.0
        grid = actual_load - actual_pv + charge - discharge
        price = buy[0]
        cost += price * max(grid, 0) - sell * max(-grid, 0)
        net = actual_load - actual_pv
        cost_without += price * max(net, 0) - sell * max(-net, 0)
        if contracted and grid > contracted + 1e-6 and net <= contracted:
            over += 1
        if load_q[0] is not None:
            errors.append((actual_load, load_q[0]))
        hours += 1
        t += HOUR
    score = None
    if errors:
        y = np.array([e[0] for e in errors])
        q = np.array([e[1] for e in errors])
        score = pinball(y, q)
    return Result(method, hours, cost, cost_without, breaks, over, fallbacks, score)


# --- the whole home (HOUSE-106) ----------------------------------------------------------------------------------
#
# The same check for every device: each hour the planner of the service (its own database, its own events) plans
# the next 24 hours, the first hour is carried out on a home whose physics is known, and what really happened is
# what the next plan starts from. The devices' own safety acts whatever the plan says, as in optimizer/01: the
# water heater at full power with the tank empty, the dehumidifier on above 60 %, the heat pump at full power more
# than 1 °C outside its band. The same home with every device on its own controller, and the battery in its
# default mode, is the baseline the saving is measured against.

SAFETY_C = 1.0
THERMOSTAT_BAND_C = 1.0  # a heat pump in automatic: full power this far from its setpoint
DEHUMIDIFIER_ON, DEHUMIDIFIER_OFF = 60.0, 40.0
STEP_H = 0.25
TOLERANCE = 1e-4


@dataclass
class World:
    """What really happens in a closed-loop run of the whole home, every 15 minutes (``*_kw``, ``draw_kwh``) or
    every hour (weather, occupants) from ``start``, a full hour in UTC."""

    start: datetime
    load_kw: np.ndarray  # consumption of everything the plan does not move
    pv_kw: np.ndarray
    t_out: np.ndarray
    sun: np.ndarray  # kW/m²
    rh_out: np.ndarray
    occupied: np.ndarray
    draw_kwh: np.ndarray  # hot water heat drawn
    tank: dict | None = None  # the water heater's true tank (device_models.fit_water_heater's parameters)
    thermal: np.ndarray | None = None  # true thermal coefficients (device_models.THERMAL_TERMS)
    humidity: np.ndarray | None = None  # true humidity coefficients (device_models.HUMIDITY_TERMS)
    dehumidifier_kw: float = 0.3
    profiles: dict = field(default_factory=dict)  # cycle device -> true profile, kW per step
    cycles: list = field(default_factory=list)  # (hour loaded, device, hours it may wait)
    temp0: float = 22.0
    rh0: float = 50.0
    noise: float = 0.1  # relative error of the consumption and solar forecasts
    seed: int = 0
    # the battery's charge and the tank's temperature read by sensors, with their noise, and every
    # ``stale_every`` hours a reading two hours old (HOUSE-108); without sensors the planner only estimates
    measured: bool = False
    soc_noise_kwh: float = 0.1
    tank_noise_c: float = 0.5
    stale_every: int = 0
    tank_setpoint_c: float = 55.0


@dataclass
class HomeResult:
    hours: int
    cost_eur: float
    breaks: list  # limits the home went beyond: must stay empty
    comfort_ch: float  # °C·h outside the comfort band with someone at home
    humid_h: int  # hours above the humidity limit
    cold_kwh: float  # hot water heat missing
    solve_s: list
    fallbacks: int
    starts: dict  # (device, hour loaded) -> step it started
    measured: int = 0  # plans that started from the battery's measured charge
    soc_error_kwh: float = 0.0  # mean gap between the charge a plan started from and the true one
    commands: list = field(default_factory=list)  # with a simulated Home Assistant: the planner's log (HOUSE-121)
    modes: dict = field(default_factory=dict)
    notifications: list = field(default_factory=list)


def simulate_home(config, world, models, hours, planned=True, rules=None, home_assistant=None):
    """Closed loop of the whole home for ``hours`` hours: the planner of the service, or (``planned`` false) every
    device on its own controller and the battery in its default mode.

    With ``home_assistant`` (a SimulatedHomeAssistant, or a HomeAssistantLink to the test home, HOUSE-121) the
    devices it names are in automatic mode: the planner's commands go through the connector's own Commander to the
    entities, which drive the devices, and are read back at the end of each hour."""
    from zoneinfo import ZoneInfo

    from housemind.common.events import (
        CycleRequested,
        DeviceState,
        DevicesUpdated,
        ForecastStep,
        ForecastsUpdated,
        SeriesPoint,
        SeriesUpdated,
        StateUpdated,
        WeatherHour,
        WeatherUpdated,
    )
    from housemind.common.rules import default_rules
    from housemind.common.store import open_store
    from housemind.planner.device_models import TANK_BELOW_C, WARM_C, rh_from, w_from
    from housemind.planner.home import battery_rule
    from housemind.planner.job import Planner
    from housemind.planner.modes import modes
    from housemind.planner.schema import MIGRATIONS

    tz = ZoneInfo(config.home.timezone)
    rng = np.random.default_rng(world.seed)
    rules = rules if rules is not None else default_rules(config.devices)
    kinds = {d.kind: d for d in config.devices}
    battery, tank_device = kinds.get("battery"), kinds.get("water_heater")
    hp_device, dehum_device = kinds.get("heat_pump"), kinds.get("dehumidifier")
    clock = [world.start]
    planner = Planner(clock=lambda: clock[0])
    service = SimpleNamespace(name="planner", db=open_store(":memory:", MIGRATIONS), config=config, bus=_Bus())
    planner.on_rules(service, SimpleNamespace(rules=rules, profile="balanced", presence=None, changed_by=None,
                                              comfort_level="balanced"))  # fmt: skip
    planner.on_devices(service, DevicesUpdated(source="forecaster", models=models))
    ha = home_assistant
    if ha is not None:
        from housemind.connector.commands import Commander
        from housemind.connector.schema import MIGRATIONS as CONNECTOR

        with service.db:
            service.db.executemany(
                "INSERT INTO device_modes (device, mode) VALUES (?, 'automatic')", [(d,) for d in ha.automatic]
            )
        commander = Commander(ha, lambda: clock[0], opener=ha)  # its address and token, and its answers
        connector = SimpleNamespace(name="connector", db=open_store(":memory:", CONNECTOR), config=config, bus=_Bus())
        controls = {d.id: d.control for d in config.devices}
    soc = battery.capacity_kwh / 2 if battery else 0.0
    reserve = next((r["params"]["percent"] for r in rules if r["type"] == "battery_reserve"), 10.0) / 100
    tank = dict(world.tank or {})
    heat = tank.get("e_set_kwh", 0.0)
    temp, w = world.temp0, float(w_from(world.rh0, world.temp0))
    history = {d.id: {} for d in config.devices if d.kind != "battery"}  # each device's own power, every 15 minutes
    committed = np.zeros(len(world.load_kw) + 400)
    waiting, starts = [], {}
    cost = comfort = cold = 0.0
    humid = fallbacks = 0
    breaks, solve_s, soc_errors = [], [], []
    measured = 0
    on_wh = dehum_on = False
    held_hp = 0.0
    pressed = {  # cycle in automatic -> the last press of its button seen, from before the run
        d.id: ha.state(d.control) for d in config.devices if ha is not None and d.id in ha.automatic and d.control
    }

    def band(h):
        season = "cool" if np.mean(world.t_out[max(0, h - 23) : h + 1]) > WARM_C else "heat"
        found = next((r["params"] for r in rules if r["type"] == f"comfort_{season}"), {"min_c": 20.0, "max_c": 22.0})
        return found["min_c"], found["max_c"], season

    for h in range(hours):
        t0 = world.start + h * HOUR
        clock[0] = t0
        step0 = 4 * h
        for loaded, device, wait in world.cycles:
            if loaded == h:
                waiting.append((h, device))
                if planned:
                    planner.on_request(
                        service, CycleRequested(source="connector", device=device, finish_by=t0 + wait * HOUR)
                    )
        if ha is not None:  # a change made by hand before the hour's plan, seen as the connector reads back
            ha.by_hand(h)
            commander.check(connector, t0)
            for event in connector.bus.take("housemind/commands/result"):
                planner.on_result(service, event)
        plan = None
        if planned:
            quarters = [t0 + k * timedelta(minutes=15) for k in range(96)]
            usual = np.zeros(96)
            for series in history.values():
                usual += [np.mean([series.get(t - timedelta(days=d), 0.0) for d in range(1, 8)]) for t in quarters]
            load = world.load_kw[step0 : step0 + 96] * (1 + world.noise * rng.normal(0, 1, 96)) + usual
            pv = world.pv_kw[step0 : step0 + 96] * (1 + world.noise * rng.normal(0, 1, 96))
            sent_at = t0
            weather = WeatherUpdated(
                source="connector",
                issued_at=sent_at,
                hours=[
                    WeatherHour(
                        valid_at=world.start + i * HOUR,
                        temperature_c=float(world.t_out[i]),
                        irradiance_w_m2=1000 * float(world.sun[i]),
                        humidity=float(world.rh_out[i]),
                    )
                    for i in range(max(0, h - 24), min(h + 26, len(world.t_out)))
                ],
            )
            planner.on_weather(service, weather)
            if world.measured:  # what the sensors read: the true state with noise, sometimes stale
                stale = world.stale_every and h % world.stale_every == world.stale_every - 1
                at = t0 - (2 * HOUR if stale else timedelta(minutes=5))
                states = []
                if battery is not None:
                    value = min(max(soc + rng.normal(0, world.soc_noise_kwh), 0.0), battery.capacity_kwh)
                    states.append(DeviceState(device=battery.id, quantity="soc_kwh", value=value, measured_at=at))
                if tank_device is not None and tank:
                    temp_c = world.tank_setpoint_c - TANK_BELOW_C + heat / tank["heat_per_c_kwh"]
                    temp_c += rng.normal(0, world.tank_noise_c)
                    states.append(DeviceState(device=tank_device.id, quantity="tank_c", value=temp_c, measured_at=at))
                planner.on_state(service, StateUpdated(source="connector", states=states))
            for device, series in history.items():  # the devices' own power of the hour just gone
                points = [
                    SeriesPoint(start=t, kw=series.get(t, 0.0))
                    for t in (t0 - HOUR + k * timedelta(minutes=15) for k in range(4))
                ]
                planner.on_series(service, SeriesUpdated(source="connector", quantity="device", resolution="15min",
                                                         points=points, device=device))  # fmt: skip
            readings = {"indoor_temperature": temp, "indoor_humidity": float(rh_from(w, temp))}
            for quantity, value in readings.items():
                point = SeriesPoint(start=t0 - timedelta(minutes=15), kw=value)
                planner.on_series(service, SeriesUpdated(source="connector", quantity=quantity, resolution="15min",
                                                         points=[point]))  # fmt: skip
            for quantity, horizon_values in (("consumption", load), ("pv", np.maximum(pv, 0.0))):
                hourly = np.asarray(horizon_values).reshape(-1, 4).mean(axis=1)
                steps = [ForecastStep(valid_at=t0 + i * HOUR, p10=v, p50=v, p90=v) for i, v in enumerate(hourly)]
                event = ForecastsUpdated(
                    source="forecaster", issued_at=t0, quantity=quantity, method="sim", steps=steps
                )
                planner.on_forecast(service, event)
            plan = planner.last_plan
            if ha is not None:  # the commands of this hour to the simulated Home Assistant
                for event in service.bus.take("housemind/commands/request"):
                    commander.on_command(connector, event)
                for event in connector.bus.take("housemind/commands/result"):
                    planner.on_result(service, event)
            if battery is not None:
                measured += planner.state_source.get(battery.id, {}).get("source") == "measured"
                soc_errors.append(abs(planner.last_start["soc_kwh"] - soc))
            solve_s.append(plan.solve_s)
            fallbacks += plan.fallback
            breaks += plan.violations
        low, high, season = band(h)
        devices = plan.devices if plan is not None else {}
        # hourly devices: the plan or their own controller, then their safety
        rh_now = float(rh_from(w, temp))
        if dehum_device is not None:
            dehum_on = (
                bool(devices[dehum_device.id]["on"][0])
                if dehum_device.id in devices
                else rh_now >= 55.0 or (dehum_on and rh_now > 53.0)
            )
            if ha is not None and dehum_device.id in ha.automatic:  # what its switch says, not the plan
                dehum_on = ha.state(controls[dehum_device.id]) == "on"
            dehum_on = (dehum_on or rh_now >= DEHUMIDIFIER_ON) and rh_now > DEHUMIDIFIER_OFF
        if hp_device is not None and world.thermal is not None:
            top = models.get(hp_device.id, {}).get("params", {}).get("max_kw", hp_device.max_kw or 2.0)
            if hp_device.id in devices:
                held_hp = devices[hp_device.id]["hourly_kw"][0]
            else:  # its thermostat: full power below (heating) or above (cooling) the band, off inside
                held_hp = top if (temp < low if season == "heat" else temp > high) else 0.0
            if ha is not None and hp_device.id in ha.automatic:  # its own thermostat at the setpoint sent
                target = ha.attribute(controls[hp_device.id], "temperature")
                if target is not None:
                    gap = target - temp if season == "heat" else temp - target
                    held_hp = float(np.clip(top * gap / THERMOSTAT_BAND_C, 0.0, top))
            if (season == "cool" and temp > high + SAFETY_C) or (season == "heat" and temp < low - SAFETY_C):
                held_hp = top
            if held_hp > top + TOLERANCE:
                breaks.append(f"heat pump {held_hp:.2f} kW at hour {h}")
        for k in range(4):
            t = step0 + k
            for i, (loaded, device) in enumerate(list(waiting)):
                planned_starts = devices.get(device, {}).get("starts", {})
                start = None
                if ha is not None and device in ha.automatic:  # started when its button is pressed
                    if k == 0 and ha.state(controls[device]) not in (None, "unknown", pressed.get(device)):
                        pressed[device] = ha.state(controls[device])
                        start = t
                elif not planned or device not in devices or not planned_starts:
                    start = t  # started when loaded
                elif min(planned_starts.values()) == k:
                    start = t
                if start is not None:
                    profile = world.profiles[device]
                    committed[t : t + len(profile)] += profile
                    starts[(device, loaded)] = t
                    waiting.remove((loaded, device))
                    for j, kw in enumerate(profile):
                        history[device][world.start + (t + j) * timedelta(minutes=15)] = float(kw)
            p_wh = 0.0
            if tank_device is not None and tank:
                if ha is not None and tank_device.id in ha.automatic:
                    # its own thermostat at the setpoint HouseMind sent
                    target = ha.attribute(controls[tank_device.id], "temperature")
                    if target is not None:
                        target_heat = (target - world.tank_setpoint_c + TANK_BELOW_C) * tank["heat_per_c_kwh"]
                        on_wh = heat < target_heat - 0.5 * tank["heat_per_c_kwh"] or (on_wh and heat < target_heat)
                    p_wh = tank["heat_pump_kw"] if on_wh else 0.0
                elif tank_device.id in devices:
                    p_wh = devices[tank_device.id]["kw"][k]
                else:
                    on_wh = heat < tank["e_set_kwh"] - 1.5 * tank["heat_per_c_kwh"] or (
                        on_wh and heat < tank["e_set_kwh"]
                    )
                    p_wh = tank["heat_pump_kw"] if on_wh else 0.0
                if heat <= 0.05:
                    p_wh = tank["heat_pump_kw"]
                # a hybrid heater's own resistance (heat = electricity) when the tank is nearly empty, as at NIST;
                # the planner does not plan it
                backup = tank.get("resistance_kw", 0.0) if heat < 0.25 * tank["e_set_kwh"] else 0.0
                heat_next = (
                    heat
                    + (tank["cop"] * p_wh + backup) * STEP_H
                    - world.draw_kwh[t]
                    - tank["standing_loss_kwh_per_day"] / 96
                )
                if heat_next > tank["e_max_kwh"]:
                    p_wh -= (heat_next - tank["e_max_kwh"]) / (tank["cop"] * STEP_H)
                    heat_next = tank["e_max_kwh"]
                p_wh += backup
                cold += max(-heat_next, 0.0)
                heat = max(heat_next, 0.0)
                history[tank_device.id][world.start + t * timedelta(minutes=15)] = p_wh
            p_dehum = world.dehumidifier_kw if dehum_device is not None and dehum_on else 0.0
            if dehum_device is not None:
                history[dehum_device.id][world.start + t * timedelta(minutes=15)] = p_dehum
            p_hp = held_hp if hp_device is not None and world.thermal is not None else 0.0
            if hp_device is not None:
                history[hp_device.id][world.start + t * timedelta(minutes=15)] = p_hp
            load = world.load_kw[t] + committed[t] + p_wh + p_dehum + p_hp
            net = load - world.pv_kw[t]
            if battery is None:
                charge = discharge = 0.0
            elif ha is not None and battery.id in ha.automatic and ha.state(controls[battery.id]) is not None:
                kw = float(ha.state(controls[battery.id]))  # the power its inverter was set to
                charge, discharge = max(kw, 0.0), max(-kw, 0.0)
            elif plan is not None:  # its own rule, charging from the grid when the plan wants to (D-78)
                charge, discharge = battery_rule(net, float(plan.grid_charge_kw[k]))
            else:  # the default mode of a home battery: store any surplus, cover any deficit
                charge, discharge = max(-net, 0.0), max(net, 0.0)
            if battery is not None:
                charge = min(
                    charge, battery.max_charge_kw or charge, (battery.capacity_kwh - soc) / (EFFICIENCY * STEP_H)
                )
                discharge = min(
                    discharge,
                    battery.max_discharge_kw or discharge,
                    max(soc - reserve * battery.capacity_kwh, 0.0) * EFFICIENCY / STEP_H,
                )
                soc += EFFICIENCY * charge * STEP_H - discharge * STEP_H / EFFICIENCY
                if soc < reserve * battery.capacity_kwh - TOLERANCE or soc > battery.capacity_kwh + TOLERANCE:
                    breaks.append(f"battery {soc:.2f} kWh at step {t}")
            grid = net + charge - discharge
            price = buy_price(config.tariff, (world.start + t * timedelta(minutes=15)).astimezone(tz))
            cost += (price * max(grid, 0.0) - config.tariff.sell_eur_kwh * max(-grid, 0.0)) * STEP_H
        if tank and heat > tank["e_max_kwh"] + TOLERANCE:
            breaks.append(f"tank {heat:.2f} kWh at hour {h}")
        if ha is not None:  # read back at the end of the hour: followed, not followed, changed by hand
            clock[0] = t0 + HOUR
            commander.check(connector, t0 + HOUR)
            for event in connector.bus.take("housemind/commands/result"):
                planner.on_result(service, event)
        # the hour is over: the house moves with its true physics
        sin_h, cos_h = np.sin(2 * np.pi * t0.astimezone(tz).hour / 24), np.cos(2 * np.pi * t0.astimezone(tz).hour / 24)
        occ = float(world.occupied[h])
        cool, heat_kw = (held_hp, 0.0) if season == "cool" else (0.0, held_hp)
        p_dehum = world.dehumidifier_kw if dehum_on else 0.0
        if world.thermal is not None:
            x = [
                world.t_out[h] - temp,
                world.sun[h],
                cool,
                heat_kw,
                p_dehum,
                occ,
                occ * sin_h,
                occ * cos_h,
                sin_h,
                cos_h,
                1,
            ]
            temp = temp + float(np.dot(world.thermal, x)) + rng.normal(0, 0.05)
        if world.humidity is not None:
            w_out = float(w_from(world.rh_out[h], world.t_out[h]))
            y = [w_out - w, p_dehum, cool, heat_kw, occ, occ * sin_h, occ * cos_h, sin_h, cos_h, 1]
            w = max(w + float(np.dot(world.humidity, y)) + rng.normal(0, 0.03), 1.0)
        if occ and hp_device is not None and world.thermal is not None:
            comfort += max(low - temp, 0.0) + max(temp - high, 0.0)
        humid += int(rh_from(w, temp) > DEHUMIDIFIER_ON)
    error = float(np.mean(soc_errors)) if soc_errors else 0.0
    result = HomeResult(hours, cost, breaks, comfort, humid, cold, solve_s, fallbacks, starts, measured, error)
    if ha is not None:
        result.commands = [dict(r) for r in service.db.execute("SELECT * FROM commands ORDER BY id")]
        result.modes = {d: m["mode"] for d, m in modes(service.db, config, clock[0]).items()}
        result.notifications = [e for topic, e in service.bus.events if topic == "housemind/notifications/send"]
    return result


class _Bus:
    def __init__(self):
        self.sent, self.events, self.waiting = [], [], []

    def publish(self, topic, event, retain=False):
        self.sent.append(topic)
        self.events.append((topic, event))
        self.waiting.append((topic, event))

    def take(self, topic):
        """The events of ``topic`` published since the last take, oldest first."""
        found = [e for t, e in self.waiting if t == topic]
        self.waiting = [(t, e) for t, e in self.waiting if t != topic]
        return found


class SimulatedHomeAssistant:
    """The entities of the devices in automatic mode, as Home Assistant's REST API (HOUSE-121).

    A service call changes the entity, unless the device is ``deaf`` (it does not answer); ``manual`` changes an
    entity by hand at the start of an hour, as a person would."""

    ha_url, ha_token = "http://home-assistant", "simulated"  # noqa: S105 - no real Home Assistant

    def __init__(self, automatic, deaf=(), manual=None):
        self.automatic = set(automatic)
        self.deaf = set(deaf)
        self.manual = manual or {}  # hour -> (entity, state)
        self.states = {}
        self.calls = []

    def state(self, entity):
        return (self.states.get(entity) or {}).get("state")

    def attribute(self, entity, name):
        return ((self.states.get(entity) or {}).get("attributes") or {}).get(name)

    def by_hand(self, hour):
        if hour in self.manual:
            entity, state = self.manual[hour]
            self.states[entity] = {"state": str(state), "attributes": {}}

    def __call__(self, request, timeout):
        path = request.full_url.split("/api/", 1)[1]
        if request.get_method() == "POST":
            body = json.loads(request.data)
            self.calls.append((path, body))
            entity = body["entity_id"]
            if entity not in self.deaf:
                service = path.rsplit("/", 1)[1]
                current = self.states.setdefault(entity, {"state": "unknown", "attributes": {}})
                if service == "set_value":
                    current["state"] = str(body["value"])
                elif service == "select_option":
                    current["state"] = body["option"]
                elif service == "set_temperature":
                    current["attributes"] = {**current["attributes"], "temperature": body["temperature"]}
                elif service in ("turn_on", "turn_off"):
                    current["state"] = service.split("_")[1]
                elif service == "press":  # a button's state is the time of its last press
                    current["state"] = f"press {len(self.calls)}"
            return _Answer(b"[]")
        return _Answer(json.dumps(self.states.get(path.split("/", 1)[1])).encode())


class HomeAssistantLink:
    """A real Home Assistant in place of the simulated one, such as the test home of deploy/test-home.yaml
    (HOUSE-121): commands, read-backs and changes made by hand go through its REST API.

    A ``deaf`` entity is a device that does not answer: its service calls are dropped before they reach Home
    Assistant. ``manual`` changes an entity by hand at the start of an hour, through Home Assistant, as a person
    would from its pages."""

    BY_HAND = {"input_number": ("set_value", "value"), "number": ("set_value", "value"),
               "climate": ("set_temperature", "temperature"), "water_heater": ("set_temperature", "temperature")}  # fmt: skip

    def __init__(self, ha_url, ha_token, automatic, deaf=(), manual=None, opener=urlopen):
        self.ha_url, self.ha_token = ha_url, ha_token
        self.automatic = set(automatic)
        self.deaf = set(deaf)
        self.manual = manual or {}  # hour -> (entity, value)
        self.opener = opener
        self.calls = []

    def read(self, entity):
        try:
            return get(self.ha_url, self.ha_token, f"states/{entity}", opener=self.opener)
        except (OSError, ValueError):
            return None

    def state(self, entity):
        return (self.read(entity) or {}).get("state")

    def attribute(self, entity, name):
        return ((self.read(entity) or {}).get("attributes") or {}).get(name)

    def set(self, entity, value):
        """Set an entity through its own service, as its page in Home Assistant does."""
        domain = entity.split(".", 1)[0]
        if domain in self.BY_HAND:
            service, field_name = self.BY_HAND[domain]
            body = {"entity_id": entity, field_name: value}
        else:
            service, body = ("turn_on" if value else "turn_off"), {"entity_id": entity}
        post(self.ha_url, self.ha_token, f"services/{domain}/{service}", body, opener=self.opener)

    def by_hand(self, hour):
        if hour in self.manual:
            self.set(*self.manual[hour])

    def __call__(self, request, timeout):
        if request.get_method() == "POST":
            body = json.loads(request.data)
            self.calls.append((request.full_url.split("/api/", 1)[1], body))
            if body.get("entity_id") in self.deaf:
                return _Answer(b"[]")
        return self.opener(request, timeout=timeout)


class _Answer:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def read_series(path, time_column, load_column, pv_column=None):
    """Hourly series from a CSV with ISO times in UTC and values in kW."""
    load, pv = {}, {}
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row[time_column])
            load[t] = float(row[load_column]) if row[load_column] else None
            if pv_column:
                pv[t] = float(row[pv_column]) if row[pv_column] else None
    return load, pv


def read_nist(data_dir):
    """Hourly consumption and production of the NIST home, as the study notebooks prepare them."""
    import pandas as pd  # only for this reader: the services do not need pandas

    processed = Path(data_dir) / "NIST" / "processed"
    target = pd.read_parquet(processed / "Target-consumption-hour.parquet")
    pv = pd.read_parquet(processed / "PV-hour.parquet")["pv_kw"]
    load = target["available_consumption_W"].where(target["is_complete_interval"]) / 1000

    def series(values):
        return {t.to_pydatetime(): (None if pd.isna(v) else float(v)) for t, v in values.items()}

    return series(load), series(pv)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--house", required=True, help="home configuration, e.g. houses/nist.yaml")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv", help="hourly series: ISO time in UTC, kW")
    source.add_argument("--nist", metavar="DATA_DIR", help="the NIST home from the study's processed files")
    parser.add_argument("--time", default="time")
    parser.add_argument("--load", default="consumption_kw")
    parser.add_argument("--pv", default=None)
    parser.add_argument("--test-days", type=int, default=28, help="last days simulated; the rest trains the model")
    args = parser.parse_args()
    config = load_config(Path(args.house))
    load, pv = read_nist(args.nist) if args.nist else read_series(args.csv, args.time, args.load, args.pv)
    end = max(load) + HOUR
    start = end - timedelta(days=args.test_days)
    print(f"{'method':10} {'hours':>6} {'cost':>9} {'without':>9} {'saving':>7} {'breaks':>6} {'pinball':>8}")
    for method in METHODS:
        r = simulate(config, load, pv, start, end, method)
        score = f"{r.forecast_pinball:.3f}" if r.forecast_pinball is not None else "-"
        print(
            f"{r.method:10} {r.hours:6d} {r.cost_eur:9.2f} {r.cost_without_eur:9.2f} {r.saving:7.1%}"
            f" {r.limit_breaks:6d} {score:>8}"
        )


if __name__ == "__main__":
    main()
