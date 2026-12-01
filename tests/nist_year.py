"""The whole NIST year with the planner of the service in the notebook's replay (HOUSE-128).

The house that reacts is the one of notebooks/optimizer/01, run as the notebook runs it: its measured consumption,
solar production, hot water drawn and cycles loaded, its thermal model with slopes and its humidity model with their
measured residuals, its hybrid water heater, its safety rules, and the battery on its own rule (D-78). Only the
decisions change: where the notebook calls its own ``plan``, the planner of the service decides, with its own
events and database, as in a home:

- readings every 15 minutes (the devices' own power, indoor temperature and humidity, the battery's charge and the
  tank's temperature) and the weather forecast of the hour (HRRR, as stored with the data);
- the forecasts of ``tests/nist_forecasts.py``: XGBoost retrained every week on the past only, 24 hours ahead every
  hour and 2 hours ahead every 15 minutes, for the consumption without the devices (D-42) and for solar production;
- the device models fitted every week by the forecaster's own functions on the data before;
- a plan every hour, and again when a cycle is loaded;
- the rules of the notebook, written as the setup writes them.

The home without HouseMind is the notebook's own "Rules + battery" on the same replay. After the forecasts:

    PYTHONPATH=src python tests/nist_year.py --out year.json   # about two hours
    PYTHONPATH=src python tests/nist_year.py --days 7          # a first week, to try

Never in CI: the data stay on this machine (D-08).
"""

import argparse
import json
import os
import pickle
import sys
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from nist_forecasts import OUT as FORECASTS  # noqa: E402
from nist_reference import flexible_humidity, optimizer_thermal  # noqa: E402

from housemind.common.config import load_config  # noqa: E402
from housemind.common.events import (  # noqa: E402
    CycleRequested,
    DevicesUpdated,
    DeviceState,
    ForecastStep,
    ForecastsUpdated,
    SeriesPoint,
    SeriesUpdated,
    StateUpdated,
    WeatherHour,
    WeatherUpdated,
)
from housemind.common.rules import default_rules  # noqa: E402
from housemind.connector.presence import Presence, keep_choice  # noqa: E402
from housemind.connector.schema import MIGRATIONS as CONNECTOR  # noqa: E402
from housemind.common.store import open_store  # noqa: E402
from housemind.forecaster.baseline import baseline_forecast  # noqa: E402
from housemind.planner.device_models import (  # noqa: E402
    BACKUP_BELOW_C,
    TANK_BELOW_C,
    fit_cycle,
    fit_humidity,
    fit_thermal,
    fit_water_heater,
    rh_from,
)
from housemind.planner.job import Planner  # noqa: E402
from housemind.planner.schema import MIGRATIONS  # noqa: E402

DATA_ROOT = Path(os.environ.get("DATA_DIR", ROOT / "data"))
NOTEBOOK = ROOT / "notebooks" / "optimizer" / "01_optimizer.ipynb"
NOTEBOOK_EUR = {"Optimizer v3": 130.7, "Rules + battery": 279.3}  # its saved year, run optimizer-2224f0328764
HOURS = DATA_ROOT / "NIST" / "runs" / "year-hours.pkl"  # the replay of both homes, every 15 minutes, outside Git
TANK_LITRES = 189  # the tank the notebook assumes (Flexible-devices.json)
SETPOINT_C = 55.0
QUARTER = timedelta(minutes=15)
WEEK = 7 * 96
KEYS = [
    "cost €",
    "°C·h outside comfort, occupied",
    "hot water heat missing kWh",
    "h above 60 %",
    "h above 55 % occupied",
    "heat pump starts",
    "self-sufficiency %",
]


class Bus:
    def __init__(self, deliver=None):
        self.events = []
        self.deliver = deliver

    def publish(self, topic, event, retain=False):
        self.events.append((topic, event))
        if self.deliver is not None:
            self.deliver(event)


ALARM = "alarm_control_panel.nist"
PRESENCE = {  # the alarm as the only source of home empty; no night, the notebook has none
    "away": {"sources": [{"kind": "alarm", "entities": [ALARM], "name": "Allarme", "personal": False,
                          "enabled": True, "consent": False}], "people": "all"},
    "night": {"sources": [], "schedule": {d: {"sleep": "00:00", "wake": "00:00"} for d in ("weekday", "weekend")}},
}  # fmt: skip


class Alarm:
    """Home Assistant as the connector sees it: the NIST alarm, away when armed with nobody home (the notebook's
    band rule), night when armed with people in."""

    def __init__(self):
        self.state = "disarmed"

    def call(self, kind, **payload):
        return [{"entity_id": ALARM, "state": self.state}]


def notebook_space():
    """The notebook's data, models, replay and scores, run as they are (as tests/test_optimizer.py does)."""
    for name in ("HOUSE_RULES_FILE", "OPTIMIZER_PERIOD", "OPTIMIZER_SCENARIOS", "OPTIMIZER_RUN_DIR"):
        os.environ.pop(name, None)
    os.environ["DATA_DIR"] = str(DATA_ROOT)
    os.chdir(NOTEBOOK.parent)
    cells = json.loads(NOTEBOOK.read_text())["cells"]
    space = {"__name__": "replay"}
    for cell in cells[:20]:
        if cell["cell_type"] == "code":
            exec("".join(cell["source"]), space)  # noqa: S102 - the study notebook, run as it is
    exec("".join(cells[21]["source"]).split("\n\ndef run_scenario")[0], space)  # noqa: S102 - its scenarios
    exec("".join(cells[23]["source"]).split("\n\n\ndef measured_frame")[0], space)  # noqa: S102 - its scores
    return space


def rules_of_the_notebook(config):
    """The notebook's rules (HOUSE_RULES) as the setup writes them: the base rules, without the ones it lacks."""
    kept = [r for r in default_rules(config.devices) if r["type"] != "hot_water_ready"]
    return [r for r in kept if not (r["type"] == "quiet_hours" and r["device"] != "dishwasher")]


def rename(quantity):
    return "non_controllable" if quantity == "consumption" else quantity  # the study's consumption has no devices


class Forecasts:
    """The walk-forward forecasts of one quantity and horizon, by issue."""

    def __init__(self, quantity, horizon):
        found = np.load(FORECASTS / f"{quantity}-{horizon}.npz")
        self.quantity, self.horizon = rename(quantity), horizon
        self.step = timedelta(seconds=int(found["step_s"][0]))
        self.by_issue = {}
        for issue, target, q in zip(found["issue"], found["target"], found["q"], strict=True):
            self.by_issue.setdefault(int(issue), []).append((int(target), q))

    def event(self, grid_start, at):
        """The forecast issued at ``at``, or None where the walk forward has none."""
        rows = sorted(self.by_issue.get(int((at - grid_start) / self.step), []), key=lambda r: r[0])
        if not rows:
            return None
        steps = [
            ForecastStep(
                valid_at=grid_start + target * self.step,
                p10=float(min(q[0], q[1])),
                p50=max(float(q[1]), 0.0),
                p90=float(max(q[2], q[1])),
            )
            for target, q in rows
        ]
        return ForecastsUpdated(
            source="forecaster", issued_at=at, quantity=self.quantity, horizon=self.horizon, method="model", steps=steps
        )


class ProductPlan:
    """Stands in for the notebook's ``plan``: the planner of the service decides."""

    def __init__(self, space, config, presence=True):
        self.s = space
        self.config = config
        self.start = space["grid"][0].to_pydatetime()
        self.clock = [self.start]
        self.planner = Planner(clock=lambda: self.clock[0])
        self.service = SimpleNamespace(name="planner", db=open_store(":memory:", MIGRATIONS), config=config, bus=Bus())
        rules = SimpleNamespace(
            rules=rules_of_the_notebook(config), profile="balanced", presence=PRESENCE if presence else None,
            changed_by=None, comfort_level="balanced",
        )  # fmt: skip
        self.planner.on_rules(self.service, rules)
        self.connector = None
        if presence:  # the connector reads the alarm and tells the planner, as in a home (HOUSE-104)
            deliver = lambda event: self.planner.on_presence(self.service, event)  # noqa: E731
            self.connector = SimpleNamespace(
                name="connector", db=open_store(":memory:", CONNECTOR), config=config, bus=Bus(deliver)
            )
            keep_choice(self.connector.db, PRESENCE)
            self.presence, self.alarm = Presence(), Alarm()
        self.forecasts = {(q, h): Forecasts(q, h) for q in ("consumption", "pv") for h in ("24h", "2h")}
        processed = DATA_ROOT / "NIST" / "processed"
        self.thermal = optimizer_thermal(processed)[3]
        self.humidity = flexible_humidity(processed)[2]
        self.power = {
            d.id: sum(space["kw"](p) for p in ([d.power] if isinstance(d.power, str) else d.power))
            for d in config.devices
            if d.power
        }
        self.local_hour = np.asarray(space["grid"].tz_convert(space["LOCAL"]).hour, dtype=float)
        size = len(space["grid"]) + 400
        self.cycles = {d.id: np.zeros(size) for d in config.devices if d.kind == "shiftable_cycle"}
        self.hp = np.zeros(size)
        self.counted, self.requested = set(), {}
        hours = [self.at(4 * k) for k in range(len(space["grid"]) // 4)]
        self.measured = {  # hourly, as the connector sends them: what the baseline rule reads
            q: dict(zip(hours, values.reshape(-1, 4).mean(axis=1).tolist(), strict=True))
            for q, values in (("consumption", space["base_true"]), ("pv", space["pv_true"]))
        }
        self.tz = ZoneInfo(space["LOCAL"])
        self.fed_until = self.refitted = None
        self.compressor = []  # (first step, the heat pump's compressor limit of the model sent then)
        self.used = {
            "away_h": 0,
            "plans": 0,
            "fallback": 0,
            "solve_s": [],
            "events": 0,
            "baseline": {"consumption": 0, "pv": 0},
        }

    def at(self, step):
        return self.start + step * QUARTER

    def refit(self, t0):
        """What the forecaster fits and sends every week (D-69), on the data before ``t0``."""
        h, a, b = t0 // 4, self.thermal, self.humidity
        hp = self.config.device("heat_pump")
        models = {
            "heat_pump": fit_thermal(
                a["temp"][:h], a["t_out"][:h], a["sun"][:h], a["hp_kw"][:h], a["dehum_kw"][:h], a["occupied"][:h],
                a["local_hour"][:h], hp.max_kw, a["excluded"][:h],
            ),
            "dehumidifier": fit_humidity(
                b["temp"][:h], b["rh"][:h], b["w_out"][:h], b["warm"][:h], b["dehum_kw"][:h], b["hp_kw"][:h],
                b["occupied"][:h], b["local_hour"][:h],
            ),
        }  # fmt: skip
        for device in self.config.devices:
            if device.kind == "water_heater":
                models[device.id] = fit_water_heater(
                    self.power[device.id][:t0], self.local_hour[:t0], device.tank_litres, device.max_kw, device.cop
                )
            elif device.kind == "shiftable_cycle":
                models[device.id] = fit_cycle(self.power[device.id][:t0])
        self.compressor.append((t0, models["heat_pump"].params.get("compressor_kw", np.nan)))
        sent = {d: m.to_dict() for d, m in models.items()}
        self.planner.on_devices(self.service, DevicesUpdated(source="forecaster", models=sent))
        self.refitted = t0

    def feed(self, t0, state):
        """The readings since the last call and the state now, as the connector sends them."""
        for j, device in self.requested.items():  # the cycles the replay has started
            if j not in self.counted and j in state["ends"]:
                end = state["ends"][j]
                profile = self.s["profile_kw"][device]
                self.cycles[device][end - len(profile) : end] += profile
                self.counted.add(j)
        if self.fed_until is not None and t0 % 4 == 0:
            self.hp[self.fed_until : t0] = state["held_hp"]  # the heat pump held over the hour just gone
        quarters = range(max(t0 - 4 if self.fed_until is None else self.fed_until, 0), t0)
        if quarters:
            series = {"water_heater": state["wh_kw"], "dehumidifier": state["dehum_kw"], "heat_pump": self.hp}
            for device, values in {**series, **self.cycles}.items():
                points = [SeriesPoint(start=self.at(k), kw=float(values[k])) for k in quarters]
                event = SeriesUpdated(
                    source="connector", quantity="device", resolution="15min", points=points, device=device
                )
                self.planner.on_series(self.service, event)
        self.fed_until = t0
        rh = float(self.s["rh_from"](state["w"], state["temp"]))
        for quantity, value in (("indoor_temperature", state["temp"]), ("indoor_humidity", rh)):
            point = SeriesPoint(start=self.at(t0) - QUARTER, kw=float(value))
            event = SeriesUpdated(source="connector", quantity=quantity, resolution="15min", points=[point])
            self.planner.on_series(self.service, event)
        heat_per_c = TANK_LITRES * 4.186 / 3600
        tank_c = SETPOINT_C - TANK_BELOW_C + float(state["heat"]) / heat_per_c
        states = [
            DeviceState(device="battery", quantity="soc_kwh", value=float(state["soc"]), measured_at=self.at(t0)),
            DeviceState(device="water_heater", quantity="tank_c", value=tank_c, measured_at=self.at(t0)),
        ]
        self.planner.on_state(self.service, StateUpdated(source="connector", states=states))

    def weather(self, h):
        """Measured weather until now, then the HRRR forecast issued this hour; the outdoor humidity of the day
        before, as the notebook."""
        s = self.s
        t_out, sun = s["t_out_true"], s["sun_true"]
        rh_out = rh_from(s["w_out_true"], t_out)
        issued = s["HRRR"].get(h)
        hours = []
        for k in range(max(0, h - 24), min(h + 26, len(t_out))):
            temp, irr = float(t_out[k]), float(sun[k])
            if issued is not None and 0 <= k - h < 24:
                temp = temp if np.isnan(issued[0][k - h]) else float(issued[0][k - h])
                irr = irr if np.isnan(issued[1][k - h]) else float(issued[1][k - h])
            humidity = float(rh_out[k] if k < h else rh_out[max(k - 24, 0)])
            hours.append(WeatherHour(valid_at=self.at(4 * k), temperature_c=temp, irradiance_w_m2=1000 * irr,
                                     humidity=humidity))  # fmt: skip
        return WeatherUpdated(source="connector", issued_at=self.at(4 * h), hours=hours)

    def forecast(self, quantity, horizon, t0):
        at = self.at(t0)
        event = self.forecasts[(quantity, horizon)].event(self.start, at)
        if event is None and horizon == "24h":  # no model forecast for this hour: the baseline rule, as the forecaster
            steps = [
                ForecastStep(valid_at=t, p10=p10, p50=p50, p90=p90)
                for t, p10, p50, p90 in baseline_forecast(self.measured[quantity], at, self.tz)
            ]
            if len(steps) == 24:
                event = ForecastsUpdated(
                    source="forecaster", issued_at=at, quantity=rename(quantity), method="baseline", steps=steps
                )
                self.used["baseline"][quantity] += 1
        if event is not None:
            self.planner.on_forecast(self.service, event)

    def __call__(self, t0, state, use_battery, perfect, fixed=frozenset()):
        jobs = self.s["jobs"]
        self.clock[0] = self.at(t0)
        if self.refitted is None or t0 - self.refitted >= WEEK:
            self.refit(t0)
        self.feed(t0, state)
        if self.connector is not None:
            h = t0 // 4
            armed, present = bool(self.s["armed_true"][h]), bool(self.s["present_true"][h])
            self.alarm.state = ("armed_night" if present else "armed_away") if armed else "disarmed"
            found = self.presence(self.connector, self.at(t0), self.alarm)
            self.used["away_h"] += int(found["away"] and t0 % 4 == 0)
        before = self.planner.last_plan
        hourly = t0 % 4 == 0
        for j in [j for j in state["waiting"] if j not in self.requested]:
            device = jobs.at[j, "device"]
            self.requested[j] = device
            finish_by = self.at(int(jobs.at[j, "latest"]) + int(jobs.at[j, "length"]))
            issued = self.planner.issued_at
            if hourly:  # the plan of the hour takes it: no plan before the new forecasts
                self.planner.issued_at = None
            self.planner.on_request(
                self.service, CycleRequested(source="connector", device=device, finish_by=finish_by)
            )
            self.planner.issued_at = issued
        for quantity in ("consumption", "pv"):
            self.forecast(quantity, "2h", t0)
        if hourly:
            self.planner.on_weather(self.service, self.weather(t0 // 4))
            for quantity in ("consumption", "pv"):
                self.forecast(quantity, "24h", t0)
        else:
            self.used["events"] += 1
        plan = self.planner.last_plan
        if plan is not None and plan is not before:
            self.used["plans"] += 1
            self.used["fallback"] += plan.fallback
            self.used["solve_s"].append(plan.solve_s)
        return self.decision(t0, state, plan)

    def decision(self, t0, state, plan):
        """The plan in the notebook's terms: what the replay reads from its own ``plan``."""
        s, jobs = self.s, self.s["jobs"]
        h = t0 // 4
        found = {"charge": np.zeros(4), "forecast_load": np.zeros(4), "starts": {}}
        devices, off, first = {}, 0, t0
        if plan is not None and int((self.at(t0) - plan.times[0]) / QUARTER) + 4 > len(plan.times):
            plan = None  # a day without a new plan: every device on its own controller
        if plan is not None:
            first = int((plan.times[0] - self.start) / QUARTER)
            off = t0 - first
            # the battery's rule (D-78) reads only the charge from the grid the plan wants
            found["charge"] = np.asarray(plan.grid_charge_kw[off : off + 4])
            devices = plan.devices
        tank = devices.get("water_heater")
        found["wh"] = None if tank is None else np.asarray(tank["kw"][off : off + 4])
        dehum = devices.get("dehumidifier")
        found["dehum_on"] = None if dehum is None else bool(dehum["kw"][off] > 0)
        hp = devices.get("heat_pump")
        if hp is None:  # left to its own thermostat: as measured
            found["hp"], found["setpoint"] = float(s["hp_hour"][h]), np.nan
            found["hp_running"] = bool(s["hp_hour"][h] > s["HP_RUNNING_KW"])
        else:
            hour = min(off // 4, len(hp["hourly_kw"]) - 1)
            found["hp"], found["hp_running"] = float(hp["hourly_kw"][hour]), bool(hp["running"][hour])
            found["setpoint"] = float(hp["temp"][hour])
        for j in state["waiting"]:
            device = jobs.at[j, "device"]
            cycle = devices.get(device)
            if cycle is None:  # not in the plan: started when loaded, the dryer after its washer
                found["starts"][j] = max(int(jobs.at[j, "release"]), state["ends"].get(jobs.at[j, "after"], 0))
            elif cycle["starts"]:
                found["starts"][j] = first + min(cycle["starts"].values())
            elif t0 >= int(jobs.at[j, "latest"]):  # its time is over and nobody asked again: started by hand
                found["starts"][j] = t0
        return found


def hourly(space, frame):
    """The hours of a replay on the notebook's grid."""
    return space["grid"].get_indexer(frame.index[::4]) // 4


def comfort_by_size(space, frame):
    """The hours outside the comfort band with someone home, by distance from the band, and the longest stretch."""
    hours, temp = hourly(space, frame), frame["temp"].to_numpy()[::4]
    out, stretch, longest = [], 0, 0
    for h, t in zip(hours, temp, strict=True):
        low, high = space["band"](h, space["warm"][h], space["armed_true"][h], space["present_true"][h])
        gap = max(low - t, 0.0) + max(t - high, 0.0) if space["present_true"][h] else 0.0
        stretch = stretch + 1 if gap > 0 else 0
        longest = max(longest, stretch)
        if gap > 0:
            out.append(gap)
    out = np.array(out)
    return {
        "h outside": len(out),
        "mean °C": float(out.mean()) if len(out) else 0.0,
        "max °C": float(out.max()) if len(out) else 0.0,
        "h < 0.5 °C": int((out < 0.5).sum()),
        "h 0.5–1 °C": int(((out >= 0.5) & (out < 1)).sum()),
        "h 1–2 °C": int(((out >= 1) & (out < 2)).sum()),
        "h > 2 °C": int((out >= 2).sum()),
        "longest stretch h": longest,
    }


def above_compressor(space, frame, limits):
    """Hours of the heat pump above the compressor limit of the model in use, and hours on its backup resistance:
    heating with the outdoor temperature below BACKUP_BELOW_C, where the plan may use it."""
    hours, hp = hourly(space, frame), frame["hp"].resample("h").mean().to_numpy()
    starts = np.array([t0 // 4 for t0, _ in limits])
    limit = np.array([kw for _, kw in limits])[np.maximum(np.searchsorted(starts, hours, side="right") - 1, 0)]
    above = hp > np.nan_to_num(limit, nan=np.inf) + 1e-6
    backup = above & ~space["warm"][hours] & (space["t_out_true"][hours] < BACKUP_BELOW_C)
    return {"h above the compressor limit": int((above & ~backup).sum()), "h on backup resistance": int(backup.sum())}


def hrrr(space):
    """The stored weather forecast of every issue hour: {hour: (temperature, irradiance)}, 24 leads."""
    import pandas as pd

    hours = space["grid"][::4]
    stored = pd.read_parquet(DATA_ROOT / "NIST" / "processed" / "Weather-forecast-hour.parquet")
    issued = hours.get_indexer(pd.to_datetime(stored["issue_utc"], utc=True))
    about = hours.get_indexer(pd.to_datetime(stored["target_utc"], utc=True))
    ok = (issued >= 0) & (about >= issued) & (about - issued < 24)
    temps, suns = stored["temp_forecast"].to_numpy()[ok], stored["sun_forecast"].to_numpy()[ok]
    found = {}
    for i, a, temp, sun in zip(issued[ok], about[ok], temps, suns, strict=True):
        entry = found.setdefault(int(i), (np.full(24, np.nan), np.full(24, np.nan)))
        entry[0][a - i], entry[1][a - i] = temp, sun
    return found


def nist_config():
    config = load_config(ROOT / "houses" / "nist.yaml")
    devices = []
    for d in config.devices:
        if d.kind == "heat_pump":  # the notebook's Optimizer v3 plans the heat pump
            d = d.model_copy(update={"mode": "managed"})
        elif d.kind == "water_heater":
            d = d.model_copy(update={"tank_litres": TANK_LITRES})
        devices.append(d)
    return config.model_copy(update={"devices": devices})


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--days", type=int, help="only the first days of the period")
    parser.add_argument("--out", type=Path, help="also write the result as JSON")
    parser.add_argument("--no-presence", action="store_true", help="the plan without the alarm: home never empty")
    args = parser.parse_args()
    out = args.out.resolve() if args.out else None
    began = time.monotonic()
    space = notebook_space()
    space["HRRR"] = hrrr(space)
    start, end = space["FULL_PERIOD"]
    if args.days:
        import pandas as pd

        end = str((pd.Timestamp(start) + pd.Timedelta(days=args.days)).date())
    product = ProductPlan(space, nist_config(), presence=not args.no_presence)
    space["plan"] = product
    ours = space["replay"]("Optimizer v3", start, end)
    minutes = (time.monotonic() - began) / 60
    without = space["replay"]("Rules + battery", start, end)
    frames = {"HouseMind (services)": ours, "Without (notebook rules)": without}
    scores = {name: space["summary"](frame) for name, frame in frames.items()}
    details = {
        name: {**comfort_by_size(space, frame), **above_compressor(space, frame, product.compressor)}
        for name, frame in frames.items()
    }
    with HOURS.open("wb") as f:  # for a look hour by hour
        pickle.dump(frames, f)
    print(f"{start} – {end}\n{'':28}" + "".join(f"{k[:16]:>18}" for k in KEYS))
    for name, found in scores.items():
        print(f"{name:28}" + "".join(f"{found[k]:18.1f}" for k in KEYS))
    for name, eur in NOTEBOOK_EUR.items():
        print(f"{'Notebook, ' + name:28}{eur:18.1f}")
    for name, found in details.items():
        print(
            f"{name:28}" + ", ".join(f"{k} {v:.2f}" if isinstance(v, float) else f"{k} {v}" for k, v in found.items())
        )
    used, solve = product.used, product.used["solve_s"]
    print(
        f"\n{used['plans']} plans ({used['events']} calls on a cycle loaded), {used['fallback']} fallback; solve "
        f"median {np.median(solve):.2f} s, worst {max(solve):.1f} s; {len(product.requested)} cycles; baseline forecasts {used['baseline']}; {minutes:.0f} min"
    )
    hours = hourly(space, ours)
    empty = int((~space["present_true"][hours].astype(bool)).sum())
    print(f"hours with nobody home {empty}, of which the plan was told away (alarm armed) {used['away_h']}")
    nmae = json.loads((FORECASTS / "nmae.json").read_text())
    print("Forecast nMAE (%), walk forward / parity:", {k: (v["nmae"], v["parity_nmae"]) for k, v in nmae.items()})
    if out:
        result = {
            "period": [start, end],
            "scores": {n: {k: float(v) for k, v in f.items()} for n, f in scores.items()},
            "comfort_and_heat_pump": details,
            "notebook": NOTEBOOK_EUR,
            "plans": used["plans"],
            "fallback_plans": used["fallback"],
            "solve_median_s": float(np.median(solve)),
            "solve_worst_s": float(max(solve)),
            "cycles": len(product.requested),
            "hours_home_empty": empty,
            "hours_the_plan_saw_away": used["away_h"],
            "baseline_forecasts": used["baseline"],
            "forecast_nmae": nmae,
            "minutes": round(minutes, 1),
        }
        out.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
