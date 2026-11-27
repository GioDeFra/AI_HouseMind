"""Closed-loop simulation: forecast, plan, act on what really happens, and again the next hour.

This is the test at system level (not only of the model): every hour the forecaster forecasts the next 24
hours with what it knows, the planner plans the battery, the first hour of the plan is carried out against
the real consumption and production, and the battery state that follows is the starting point of the next
plan. It answers the questions the requirements ask: how much the bill goes down against the home without
HouseMind, whether any limit was ever broken, and how much better perfect forecasts would do.

Run on a dataset with ``python -m housemind.simulation`` (see --help); the tests run it on a synthetic home.
"""

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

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
