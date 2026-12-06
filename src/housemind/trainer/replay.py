"""The last year of the home played again with HouseMind (HOUSE-151): what the bill would have been.

The PC makes it once, with the first study. Hour by hour over the last year (or the months the home has):

1. the consumption and the solar production of the next 24 hours are forecast by a model trained only on the data
   before that week, trained again every week as the home server does, with the fixed hyperparameters of the
   service: none is chosen on the year being played. The weather is the forecast issued before each hour, never
   the weather measured afterwards (T3);
2. a cycle loaded at that hour (washing machine, dishwasher) is moved, as a whole, to the cheapest start its rules
   allow, and the charge of the car is spread over the cheapest hours before it must be ready, judged on the
   forecasts of that hour; the battery is planned by the service's own optimizer on the same forecasts and runs on
   the rule of the home server (D-78): it stores the real surplus, covers the real deficit, and takes from the plan
   only the charges from the grid at a cheap hour (HOUSE-162);
3. only then the hour is settled with what really happened: the real consumption, with the moved devices where the
   plan put them, against the real solar production.

The home without HouseMind is the real one: every device when it really ran, the battery storing any surplus and
covering any deficit on its own. The same year with perfect forecasts is the upper bound. Presence, the night
button and the annotations of the family are left out: the result is the conservative estimate, and the page
says that they, and the weekly retraining, can raise the saving with use. Heat pump and water heater stay as they
ran: their saving is not counted here.

A battery the administrator wants to try (control page) is played too, in the replay only: the same year with that
battery planned by HouseMind, against the same battery on its own and against the home without it.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from housemind.common.config import HouseConfig
from housemind.common.rules import default_rules
from housemind.common.times import floor
from housemind.forecaster.features import table
from housemind.forecaster.model import ISSUE_EVERY, PARAMS, fit_parts, predict_parts, spec_for
from housemind.planner.battery import EFFICIENCY, RESERVE, plan_battery
from housemind.planner.home import battery_rule
from housemind.planner.job import battery_of
from housemind.planner.tariff import buy_price
from housemind.trainer.study import unpack

log = logging.getLogger(__name__)
HOUR = timedelta(hours=1)
LEADS = 24
YEAR = timedelta(days=365)
MIN_TRAIN = timedelta(days=28)  # the first weeks only train the first model
MIN_PLAYED = timedelta(days=14)
MIN_COVERAGE = 0.8  # share of the hours played that must have readings (HOUSE-158)
RETRAIN = timedelta(days=7)
RUNNING_KW = 0.05
METHODS = ("model", "perfect")


class WeeklyForecasts:
    """24-hour forecasts of one quantity at each hour: a model trained on the data before the week, again every
    week (method "model"), or the real values (method "perfect").

    The weeks before the first model studied on the home entered service use the default settings; the weeks
    after it, the settings of the study (HOUSE-168). The study chose them on the data before that day only."""

    def __init__(self, payload, method, home=None):
        unpacked = unpack(payload)
        if unpacked is None:
            raise ValueError(f"no data of {payload['quantity']}")
        self.inputs, _, _, _ = unpacked
        self.method, self.quantity = method, payload["quantity"]
        self.obs = {datetime.fromisoformat(t): v for t, v in payload["observations"] if v is not None}
        self.spec = spec_for(self.quantity, "24h", self.inputs.sources())
        self.model, self.trained_for = None, None
        self.home = home if home and method == "model" else None
        self.since = datetime.fromisoformat(home["since"]) if self.home else None

    def train(self, until):
        """The model of the week that starts at ``until``: rows whose target ended before it."""
        every = int(ISSUE_EVERY / self.inputs.step)
        first = int(timedelta(days=7) / self.inputs.step)
        studied = self.since is not None and until >= self.since
        days = self.home.get("window_days") if studied else None
        if days:  # the window the study chose, counted back from this week
            first = max(first, self.inputs.position(until - timedelta(days=days)))
        issues = np.arange(first, self.inputs.position(until) - LEADS, every)
        rows = table(self.spec.kind, "24h", self.inputs, issues)
        known = {c: v[rows["target"] + 1 <= self.inputs.position(until)] for c, v in rows.items()}
        if studied:
            trees = self.home.get("trees")
            trees = trees if trees and len(trees) == len(self.spec.groups) else None
            parts = fit_parts(known, self.spec, {**PARAMS, **(self.home.get("params") or {})}, trees=trees)
        else:
            parts = fit_parts(known, self.spec)
        self.model = {"spec": self.spec, "parts": parts, "band": None}
        self.trained_for = until

    def __call__(self, issue):
        """P50 in kW for the 24 hours from ``issue``; None where there is no forecast."""
        starts = [issue + k * HOUR for k in range(LEADS)]
        if self.method == "perfect":
            return [self.obs.get(t) for t in starts]
        if self.trained_for is None or issue - self.trained_for >= RETRAIN:
            self.train(issue)
        rows = table(self.spec.kind, "24h", self.inputs, np.array([self.inputs.position(issue)]), training=False)
        q = predict_parts(self.model, rows)
        return [None if np.isnan(values).any() else float(values[1]) for values in q]


def sessions(series, kind):
    """[(start hour, [kW per hour])] of a device's own power: the hours it ran in a row."""
    found, current = [], None
    for t in sorted(series):
        kw = series[t]
        if kw is not None and kw > RUNNING_KW:
            if current is not None and t == current[0] + len(current[1]) * HOUR:
                current[1].append(kw)
            else:
                current = (t, [kw])
                found.append(current)
        elif kind == "shiftable_cycle":
            current = None
    return [(start, profile) for start, profile in found if sum(profile) > RUNNING_KW]


def rule_of(rules, kind, device):
    return next((r["params"] for r in rules if r["type"] == kind and r.get("device") == device), None)


def minutes(text):
    hour, minute = (int(p) for p in text.split(":"))
    return 60 * hour + minute


def quiet(local, params):
    """True when ``local`` falls inside the quiet hours of a cycle."""
    if not params:
        return False
    now, a, b = 60 * local.hour + local.minute, minutes(params["from"]), minutes(params["to"])
    return a <= now < b if a <= b else now >= a or now < b


def ready_by(start_local, params):
    """The time the car must be ready after a charge that starts at ``start_local``."""
    params = params or {"weekday": "07:30", "weekend": "09:00"}
    day = start_local
    for _ in range(3):
        at = params["weekend" if day.weekday() >= 5 else "weekday"]
        found = day.replace(hour=minutes(at) // 60, minute=minutes(at) % 60, second=0, microsecond=0)
        if found > start_local:
            return found
        day = (day + timedelta(days=1)).replace(hour=0, minute=0)
    return start_local + timedelta(hours=12)


@dataclass
class Played:
    method: str
    hours: int = 0
    with_eur: float = 0.0
    without_eur: float = 0.0
    import_kwh: float = 0.0
    import_without_kwh: float = 0.0
    export_kwh: float = 0.0
    export_without_kwh: float = 0.0
    pv_kwh: float = 0.0
    months: dict = field(default_factory=dict)  # "YYYY-MM" -> [with, without]
    moved: int = 0


def settle(played, month, price, sell, grid, grid_without):
    cost = price * max(grid, 0.0) - sell * max(-grid, 0.0)
    without = price * max(grid_without, 0.0) - sell * max(-grid_without, 0.0)
    played.with_eur += cost
    played.without_eur += without
    played.import_kwh += max(grid, 0.0)
    played.import_without_kwh += max(grid_without, 0.0)
    played.export_kwh += max(-grid, 0.0)
    played.export_without_kwh += max(-grid_without, 0.0)
    totals = played.months.setdefault(month, [0.0, 0.0])
    totals[0] += cost
    totals[1] += without


def run_battery(battery, soc, soc_min, net_kw, grid_charge_kw):
    """(charge, discharge, state of charge after) of one hour, within what the battery can take or give."""
    if not battery:
        return 0.0, 0.0, soc
    charge, discharge = battery_rule(net_kw, grid_charge_kw)
    charge = min(charge, battery.max_charge_kw or battery.capacity_kwh / 2, (battery.capacity_kwh - soc) / EFFICIENCY)
    discharge = min(
        discharge, battery.max_discharge_kw or battery.capacity_kwh / 2, max(soc - soc_min, 0.0) * EFFICIENCY
    )
    return charge, discharge, soc + charge * EFFICIENCY - discharge / EFFICIENCY


def play(config, rules, load, pv, devices, start, end, load_fc, pv_fc, method):
    """The hours from ``start`` to ``end`` played again with HouseMind and settled with what really happened."""
    tz = ZoneInfo(config.home.timezone)
    battery = battery_of(config)
    sell, contracted = config.tariff.sell_eur_kwh, config.tariff.contracted_kw
    reserve = (rule_of(rules, "battery_reserve", battery.id) or {}).get("percent") if battery else None
    reserve = reserve / 100 if reserve is not None else RESERVE
    soc = soc_without = battery.capacity_kwh / 2 if battery else 0.0
    soc_min = reserve * battery.capacity_kwh if battery else 0.0
    kinds = {d.id: str(d.kind) for d in config.devices}
    limits = {d.id: d.max_kw for d in config.devices}
    loaded = {}  # hour -> [(device, profile)] the sessions that begin then: known only from that hour
    for device, series in devices.items():
        for begin, profile in sessions(series, kinds[device]):
            loaded.setdefault(begin, []).append((device, profile))
    moved_kw = {}  # hour -> kW the plan put there
    played = Played(method)
    t = start
    while t < end:
        if load.get(t) is None:
            t += HOUR
            continue
        starts = [t + k * HOUR for k in range(LEADS)]
        local = [s.astimezone(tz) for s in starts]
        buy = [buy_price(config.tariff, s) for s in local]
        load_q, pv_q = load_fc(t), pv_fc(t) if pv_fc else [0.0] * LEADS
        planned = [moved_kw.get(s, 0.0) for s in starts]
        net = [None if a is None or b is None else a - b + c for a, b, c in zip(load_q, pv_q, planned, strict=True)]
        for device, profile in loaded.get(t, []):  # a cycle loaded, a car plugged in, now
            price = [buy[k] if (net[k] or 0.0) > 0 else sell for k in range(LEADS)]
            if len(profile) >= LEADS:  # longer than the plan sees: left where it ran
                place = dict(enumerate(profile))
            elif kinds[device] == "ev_charger":
                last = ready_by(local[0], rule_of(rules, "ev_ready_by", device))
                hours = min(LEADS, max(len(profile), int((last - local[0]) / HOUR)))
                top = max(limits.get(device) or 0.0, max(profile))
                need, place = sum(profile), {}
                for k in sorted(range(hours), key=lambda k: (price[k], k)):
                    if need <= 1e-9:
                        break
                    place[k] = min(top, need)
                    need -= place[k]
            else:
                wait = (rule_of(rules, "max_delay", device) or {}).get("hours", 0.0)
                silent = rule_of(rules, "quiet_hours", device)
                choices = [
                    k
                    for k in range(min(int(wait), LEADS - len(profile)) + 1)
                    if k == 0 or not any(quiet(local[k + j], silent) for j in range(len(profile)))
                ]
                best = min(choices, key=lambda k: (sum(price[k + j] * kw for j, kw in enumerate(profile)), k))
                place = {best + j: kw for j, kw in enumerate(profile)}
            played.moved += place != dict(enumerate(profile))
            for k, kw in place.items():
                moved_kw[t + k * HOUR] = moved_kw.get(t + k * HOUR, 0.0) + kw
                if k < LEADS and net[k] is not None:
                    net[k] += kw
        plan = plan_battery(
            [None if n is None else n + p for n, p in zip(net, pv_q, strict=True)],
            pv_q,
            buy,
            sell,
            battery,
            soc,
            contracted,
            reserve,
        )
        own = sum(devices[d].get(t) or 0.0 for d in devices)  # the moved devices, where they really ran
        actual_load, actual_pv = load[t], (pv or {}).get(t) or 0.0
        house = actual_load - own + moved_kw.pop(t, 0.0)
        # the battery on the rule of the home server (D-78), with and without HouseMind: what really happened decides,
        # the plan only adds a charge from the grid at a cheap hour; following the planned power blindly lets every
        # forecast error through (HOUSE-162)
        grid_charge = 0.0
        if battery and net[0] is not None:
            grid_charge = max(plan.charge_kw[0] - max(-net[0], 0.0), 0.0)
        charge, discharge, soc = run_battery(battery, soc, soc_min, house - actual_pv, grid_charge)
        charge_w, discharge_w, soc_without = run_battery(battery, soc_without, soc_min, actual_load - actual_pv, 0.0)
        settle(
            played,
            local[0].strftime("%Y-%m"),
            buy[0],
            sell,
            house - actual_pv + charge - discharge,
            actual_load - actual_pv + charge_w - discharge_w,
        )
        played.pv_kwh += actual_pv
        played.hours += 1
        t += HOUR
    return played


def figures(played):
    saving = played.without_eur - played.with_eur
    used = lambda export: 1 - export / played.pv_kwh if played.pv_kwh else None  # noqa: E731 - two uses
    return {
        "with_eur": round(played.with_eur, 2),
        "without_eur": round(played.without_eur, 2),
        "saving_eur": round(saving, 2),
        "saving_share": round(saving / played.without_eur, 4) if played.without_eur > 0 else None,
        "import_kwh": round(played.import_kwh, 1),
        "import_without_kwh": round(played.import_without_kwh, 1),
        "solar_used_share": None if used(played.export_kwh) is None else round(used(played.export_kwh), 4),
        "solar_used_without_share": None
        if used(played.export_without_kwh) is None
        else round(used(played.export_without_kwh), 4),
        "moved": played.moved,
        "months": [
            {"month": m, "with_eur": round(w, 2), "without_eur": round(wo, 2)}
            for m, (w, wo) in sorted(played.months.items())
        ],
    }


def run_replay(payload, clock=time.monotonic):
    """{"from", "to", "days", "currency", "conservative": figures, "perfect": figures, ...}, or None when the home
    has too little history to play a fortnight after the first four weeks."""
    started = clock()
    config = HouseConfig.model_validate(payload["config"])
    rules = payload.get("rules") or default_rules(config.devices)
    now = floor(datetime.fromisoformat(payload["now"]), HOUR)
    load = {datetime.fromisoformat(t): v for t, v in payload["consumption"]["observations"] if v is not None}
    if not load:
        return None
    pv = {datetime.fromisoformat(t): v for t, v in payload["pv"]["observations"]} if payload.get("pv") else None
    devices = {d: {datetime.fromisoformat(t): v for t, v in values} for d, values in payload["devices"].items()}
    devices = {d: s for d, s in devices.items() if s}
    end = min(now - 24 * HOUR, max(load) + HOUR)
    start = max(floor(min(load), HOUR) + MIN_TRAIN, end - YEAR)
    if end - start < MIN_PLAYED:
        return None
    # a history with holes (an import not all in, months of a sensor off) would play a few weeks as if a year:
    # the replay waits for one with at least 80 % of its hours (HOUSE-158)
    hours = (end - start) / HOUR
    coverage = sum(1 for t in load if start <= t < end) / hours if hours else 0.0
    if coverage < MIN_COVERAGE:
        log.info(
            "replay: %.0f %% of the hours have readings, at least %.0f %% are needed",
            100 * coverage,
            100 * MIN_COVERAGE,
        )
        return None
    found = {}
    # the months after the first model of the home played with its settings (HOUSE-168)
    homes = {q: m for q, m in (payload.get("home_models") or {}).items() if m and m.get("since")}
    since = min((datetime.fromisoformat(m["since"]) for m in homes.values()), default=None)
    tried = payload.get("tried_battery")
    if tried and battery_of(config) is None:  # a battery to try, in the replay only (HOUSE-151)
        raw = config.model_dump(mode="json", by_alias=True, exclude_none=True)
        raw["devices"].append({"id": "tried_battery", "kind": "battery", "capacity_kwh": tried["capacity_kwh"],
                               "max_charge_kw": tried["power_kw"], "max_discharge_kw": tried["power_kw"]})  # fmt: skip
        with_battery = HouseConfig.model_validate(raw)
        load_fc = WeeklyForecasts(payload["consumption"], "model", homes.get("consumption"))  # no leakage
        pv_fc = WeeklyForecasts(payload["pv"], "model", homes.get("pv")) if payload.get("pv") else None
        played = play(with_battery, rules, load, pv, devices, start, end, load_fc, pv_fc, "model")
        found["tried_battery"] = {**tried, **figures(played)}
        log.info("replay with the battery tried: %.2f against %.2f", played.with_eur, played.without_eur)
    for method in METHODS:
        load_fc = WeeklyForecasts(payload["consumption"], method, homes.get("consumption"))
        pv_fc = WeeklyForecasts(payload["pv"], method, homes.get("pv")) if payload.get("pv") else None
        played = play(config, rules, load, pv, devices, start, end, load_fc, pv_fc, method)
        found["conservative" if method == "model" else "perfect"] = figures(played)
        log.info("replay with %s forecasts: %.2f against %.2f", method, played.with_eur, played.without_eur)
    if "tried_battery" in found:  # against the home as it was, without any battery
        found["tried_battery"]["without_battery_eur"] = found["conservative"]["without_eur"]
    return {
        "tried": tried,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "days": round((end - start) / timedelta(days=1)),
        "currency": config.home.currency,
        "devices_moved": sorted(devices),
        "battery": battery_of(config) is not None,
        "weather": payload["consumption"].get("use_weather", True),
        "coverage": round(coverage, 3),  # HOUSE-158  # without weather: a lower bound (HOUSE-157)
        "minutes": round((clock() - started) / 60, 1),
        "home_model_since": since.isoformat() if since is not None and start <= since < end else None,
        **found,
    }
