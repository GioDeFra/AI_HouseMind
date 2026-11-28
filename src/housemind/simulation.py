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
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from housemind.common.config import load_config
from housemind.common.times import floor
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


def simulate_home(config, world, models, hours, planned=True, rules=None):
    """Closed loop of the whole home for ``hours`` hours: the planner of the service, or (``planned`` false) every
    device on its own controller and the battery in its default mode."""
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
    from housemind.planner.job import Planner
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
            dehum_on = (dehum_on or rh_now >= DEHUMIDIFIER_ON) and rh_now > DEHUMIDIFIER_OFF
        if hp_device is not None and world.thermal is not None:
            top = models.get(hp_device.id, {}).get("params", {}).get("max_kw", hp_device.max_kw or 2.0)
            if hp_device.id in devices:
                held_hp = devices[hp_device.id]["hourly_kw"][0]
            else:  # its thermostat: full power below (heating) or above (cooling) the band, off inside
                held_hp = top if (temp < low if season == "heat" else temp > high) else 0.0
            if (season == "cool" and temp > high + SAFETY_C) or (season == "heat" and temp < low - SAFETY_C):
                held_hp = top
            if held_hp > top + TOLERANCE:
                breaks.append(f"heat pump {held_hp:.2f} kW at hour {h}")
        for k in range(4):
            t = step0 + k
            for i, (loaded, device) in enumerate(list(waiting)):
                planned_starts = devices.get(device, {}).get("starts", {})
                start = None
                if not planned or device not in devices or not planned_starts:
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
                if tank_device.id in devices:
                    p_wh = devices[tank_device.id]["kw"][k]
                else:
                    on_wh = heat < tank["e_set_kwh"] - 1.5 * tank["heat_per_c_kwh"] or (
                        on_wh and heat < tank["e_set_kwh"]
                    )
                    p_wh = tank["heat_pump_kw"] if on_wh else 0.0
                if heat <= 0.05:
                    p_wh = tank["heat_pump_kw"]
                heat_next = (
                    heat + tank["cop"] * p_wh * STEP_H - world.draw_kwh[t] - tank["standing_loss_kwh_per_day"] / 96
                )
                if heat_next > tank["e_max_kwh"]:
                    p_wh -= (heat_next - tank["e_max_kwh"]) / (tank["cop"] * STEP_H)
                    heat_next = tank["e_max_kwh"]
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
            elif plan is not None:
                charge, discharge = plan.charge[k], plan.discharge[k]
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
    return HomeResult(hours, cost, breaks, comfort, humid, cold, solve_s, fallbacks, starts, measured, error)


class _Bus:
    def __init__(self):
        self.sent = []

    def publish(self, topic, event, retain=False):
        self.sent.append(topic)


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
