"""Turns the optimizer's runs into the JSON files the demo page reads.

Run from the repository after notebooks/optimizer/01_optimizer.ipynb: python demo/build_demo_data.py
  week-<season>.json   the four weeks of the page (summer, spring, autumn, winter): the demo's own replays with the
                       house rules of the page (DATA_DIR/NIST/runs/demo/<season>/), else cut from the full-year run
  year.json            March 2015 - January 2016, month by month, from the full-year run
"""

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent.parent
load_dotenv(REPO / ".env")
DATA_ROOT = (REPO / os.getenv("DATA_DIR", "data")).resolve()
PROCESSED = DATA_ROOT / "NIST/processed"
RUNS = DATA_ROOT / "NIST/runs"
STATIC = Path(__file__).resolve().parent / "static"
FULL_PERIOD = ["2015-03-01", "2016-01-31"]
# Local Monday to Monday. Winter holds the blizzard of 22-23 January 2016.
WEEKS = {
    "summer": ("2015-07-13", "2015-07-20"),
    "spring": ("2015-04-13", "2015-04-20"),
    "autumn": ("2015-10-12", "2015-10-19"),
    "winter": ("2016-01-18", "2016-01-25"),
}
LOCAL = "America/New_York"

# The page's two switches: battery (b) and heat pump managed by HouseMind (c).
SCENARIOS = {
    "b0c0": "Optimizer v3, heat pump as measured, no battery",
    "b1c0": "Optimizer v3, heat pump as measured",
    "b0c1": "Optimizer v3, no battery",
    "b1c1": "Optimizer v3",
}
SERIES = ["import", "export", "load", "hp", "wh", "dehum", "cycles", "charge", "discharge", "soc", "temp", "rh"]


def file_name(scenario):
    return scenario.replace(", ", "_").replace(" ", "_").lower()


def year_run():
    # The newest run folder of the optimizer over the whole period with every scenario the page needs.
    found = []
    for folder in RUNS.glob("optimizer-*"):
        settings_file = folder / "settings.json"
        if folder.name.startswith(("optimizer-v1-", "optimizer-v2-")) or not settings_file.is_file():
            continue
        settings = json.loads(settings_file.read_text())
        complete = all((folder / f"steps_{file_name(s)}.parquet").is_file() for s in SCENARIOS.values())
        if settings.get("period") == FULL_PERIOD and complete:
            found.append(folder)
    if not found:
        raise SystemExit(
            "No full-year run of the optimizer: run notebooks/optimizer/01_optimizer.ipynb with QUICK = False"
        )
    return max(found, key=lambda folder: folder.stat().st_mtime)


def local_text(values):
    return pd.DatetimeIndex(pd.to_datetime(values, utc=True)).tz_convert(LOCAL).strftime("%Y-%m-%dT%H:%M").tolist()


def rounded(values, digits=3):
    return [round(float(v), digits) for v in values]


def weather_at(times):
    # Cloud cover, rain and snow at each step: HRRR one hour ahead, the closest thing to an observation we have.
    hrrr = pd.read_parquet(DATA_ROOT / "NIST/hrrr/HRRR-NIST-point.parquet")
    hrrr = hrrr[(hrrr["lead_h"] == 1) & hrrr["error"].isna()].set_index("valid_utc").sort_index()
    hourly = hrrr[["cloud_pct", "precip_mm", "snow_now", "snow_depth_m"]]
    hourly = hourly[~hourly.index.duplicated()]
    steps = hourly.reindex(hourly.index.union(times)).interpolate(limit=4).reindex(times)
    return {
        "cloud_pct": rounded(steps["cloud_pct"].fillna(0), 0),
        "rain_mm_h": rounded(steps["precip_mm"].fillna(0), 2),
        "snowing": [bool(v > 0.5) for v in steps["snow_now"].fillna(0)],
        "snow_cm": rounded(100 * steps["snow_depth_m"].fillna(0), 1),
    }


def nist_imports(times, battery, runs):
    # Energy the real NIST house bought at each step, without and with the same simulated battery on its simple rule.
    measured = pd.read_parquet(runs / "steps_measured.parquet").reindex(times)
    net = (measured["import"] - measured["export"]).fillna(0).to_numpy()
    eta = battery["round_trip_efficiency"] ** 0.5
    low, high = battery["soc_min"] * battery["capacity_kwh"], battery["soc_max"] * battery["capacity_kwh"]
    soc, with_battery, exported = battery["soc_start"] * battery["capacity_kwh"], [], []
    for n in net:
        charge = min(max(-n, 0), battery["max_charge_kw"], (high - soc) / (eta * 0.25))
        discharge = min(max(n, 0), battery["max_discharge_kw"], (soc - low) * eta / 0.25)
        soc += eta * charge * 0.25 - discharge * 0.25 / eta
        with_battery.append(max(n + charge - discharge, 0))
        exported.append(max(-(n + charge - discharge), 0))
    return {
        "without_battery": rounded(measured["import"].fillna(0)),
        "without_battery_export": rounded(measured["export"].fillna(0)),
        "with_battery": rounded(with_battery),
        "with_battery_export": rounded(exported),
    }


def alarm_at(times):
    # The simulated alarm and whether someone is home, hour by hour as the models and the optimizer see them.
    hourly = pd.read_parquet(PROCESSED / "Dehumidifier-inputs-hour.parquet", columns=["alarm_armed", "present"])
    steps = hourly.reindex(hourly.index.union(times)).ffill().reindex(times)
    return {
        "armed": [bool(v) for v in steps["alarm_armed"].fillna(0)],
        "home": [bool(v) for v in steps["present"].fillna(1)],
    }


def prices(times, tariff):
    # €/kWh to buy and to sell at each step, from the tariff the run used (Italian bands on the house's clock).
    if not tariff:
        return None
    local = pd.DatetimeIndex(times).tz_convert(LOCAL)
    day, hour = local.day_of_week, local.hour
    f1 = (day < 5) & (hour >= 8) & (hour < 19)
    f2 = ((day < 5) & ((hour == 7) | ((hour >= 19) & (hour < 23)))) | ((day == 5) & (hour >= 7) & (hour < 23))
    buy = pd.Series(np.where(f1, tariff["f1"], np.where(f2, tariff["f2"], tariff["f3"])), index=times)
    return buy, pd.Series(tariff["export"], index=times)


def cost(imports, exports, price):
    if price is None:
        return None
    bought = (pd.Series(imports, index=price[0].index) * price[0]).sum()
    sold = (pd.Series(exports, index=price[0].index) * price[1]).sum()
    return float((bought - sold) * 0.25)


def to_minutes(text):
    return int(text[:2]) * 60 + int(text[3:5])


def comfort_gap(frame, rules):
    # °C·h outside the comfort band with someone home, as the optimizer notebook counts it (hour by hour).
    comfort = {"cool": (22.0, 24.0), "heat": (20.0, 22.0)}
    away, windows = 1.5, []
    for rule in rules:
        if rule["type"] == "comfort":
            comfort[rule["season"]] = (rule["min_c"], rule["max_c"])
        elif rule["type"] == "away_widen":
            away = rule["degrees"]
        elif rule["type"] == "temperature_window":
            windows.append((to_minutes(rule["from"]), to_minutes(rule["to"]), rule["min_c"], rule["max_c"]))
    hourly = pd.read_parquet(PROCESSED / "Dehumidifier-inputs-hour.parquet", columns=["alarm_armed", "present"])
    outdoor = pd.read_parquet(PROCESSED / "Consumption-hour-observations.parquet", columns=["OutEnv_OutdoorAmbTemp"])
    warm = outdoor["OutEnv_OutdoorAmbTemp"].interpolate(limit_direction="both").rolling(24, min_periods=1).mean() > 15
    gap = 0.0
    for when, t in frame["temp"].iloc[::4].items():
        if not hourly["present"].get(when, 1):
            continue
        low, high = comfort["cool" if warm.get(when, True) else "heat"]
        minute = when.tz_convert(LOCAL).hour * 60
        for a, b, w_low, w_high in windows:
            if (a <= minute < b) if a < b else (minute >= a or minute < b):
                low, high = w_low, w_high
        if hourly["alarm_armed"].get(when, 0) and not hourly["present"].get(when, 1):
            low, high = low - away, high + away
        gap += max(low - t, 0) + max(t - high, 0)
    return gap


def build_week(runs, start, end, settings):
    # The page's data for one week of a run: every scenario, the real NIST house, weather, alarm.
    first = pd.read_parquet(runs / f"steps_{file_name(SCENARIOS['b1c1'])}.parquet")
    local = first.index.tz_convert(LOCAL)
    times = first.index[(local >= pd.Timestamp(start, tz=LOCAL)) & (local < pd.Timestamp(end, tz=LOCAL))]
    measured = pd.read_parquet(runs / "steps_measured.parquet").reindex(times)
    nist = nist_imports(times, settings["battery"], runs)
    load = float(measured["load"].sum() * 0.25)
    baseline = {
        "Measured": {"import": sum(nist["without_battery"]) * 0.25},
        "Measured + battery": {"import": sum(nist["with_battery"]) * 0.25},
    }
    for value in baseline.values():
        value["self_sufficiency"] = 100 * (1 - value["import"] / load)
    price = prices(times, settings.get("tariff"))
    baseline["Measured"]["cost"] = cost(nist["without_battery"], measured["export"].fillna(0).to_numpy(), price)
    baseline["Measured + battery"]["cost"] = cost(nist["with_battery"], nist["with_battery_export"], price)
    rules = settings.get("rules") or []
    data = {
        "meta": {
            "period": [str(pd.Timestamp(start).date()), str(pd.Timestamp(end).date())],
            "tariff": settings.get("tariff"),
            "forecasts": {row["source"]: row["status"] for row in settings["forecasts"]},
            "battery": settings["battery"],
            "rules": {"applied": rules, "modified": settings.get("rules_modified")},
        },
        "times": local_text(times),
        "pv": rounded(pv.reindex(times).fillna(0)),
        "scenarios": {},
        "baseline": baseline,
        "devices": devices,
        "weather": weather_at(times),
        "nist_import": nist,
        "alarm": alarm_at(times),
    }
    for key, scenario in SCENARIOS.items():
        frame = pd.read_parquet(runs / f"steps_{file_name(scenario)}.parquet").reindex(times)
        frame["base"] = (frame["load"] - frame[["hp", "wh", "dehum", "cycles"]].sum(axis=1)).clip(lower=0)
        starts = pd.read_csv(runs / f"starts_{file_name(scenario)}.csv")
        starts = starts[pd.to_datetime(starts["end_utc"], utc=True).between(times[0], times[-1] + pd.Timedelta(days=1))]
        imp, exp, use = (frame[c].sum() * 0.25 for c in ("import", "export", "load"))
        data["scenarios"][key] = {
            "series": {name: rounded(frame[name].fillna(0)) for name in [*SERIES, "base"]},
            "summary": {
                "import": float(imp),
                "export": float(exp),
                "load": float(use),
                "self_sufficiency": float(100 * (1 - imp / use)),
                "cost": cost(frame["import"].fillna(0).to_numpy(), frame["export"].fillna(0).to_numpy(), price),
                "comfort_gap": float(comfort_gap(frame, rules)),
                "hot_water_missing": float(frame["cold"].sum()),
            },
            "starts": [
                {"device": row.device, "release": r, "start": a, "end": b}
                for row, r, a, b in zip(
                    starts.itertuples(),
                    local_text(starts["release_utc"]),
                    local_text(starts["start_utc"]),
                    local_text(starts["end_utc"]),
                )
            ],
        }
    return data


def build_year(runs, settings):
    # Energy bought month by month: the real NIST house with the battery on its rule, and HouseMind (with and without
    # the heat pump in the plan).
    measured = pd.read_parquet(runs / "steps_measured.parquet")
    nist = nist_imports(measured.index, settings["battery"], runs)
    steps = {key: pd.read_parquet(runs / f"steps_{file_name(SCENARIOS[key])}.parquet") for key in ("b1c1", "b1c0")}
    columns = {
        "nist_battery": pd.Series(nist["with_battery"], index=measured.index),
        "nist": measured["import"],
        "housemind": steps["b1c1"]["import"],
        "housemind_no_climate": steps["b1c0"]["import"],
    }
    table = pd.DataFrame(columns).reindex(measured.index).fillna(0) * 0.25
    price = prices(measured.index, settings.get("tariff"))
    if price is not None:  # net bill in €: bought at the band price, sold at the export price
        exports = {
            "nist_battery": pd.Series(nist["with_battery_export"], index=measured.index),
            "housemind": steps["b1c1"]["export"],
        }
        for key, export in exports.items():
            table[f"{key}_eur"] = table[key] * price[0] - export.reindex(measured.index).fillna(0) * 0.25 * price[1]
    month = table.index.tz_convert(LOCAL).strftime("%Y-%m")
    monthly = table.groupby(month).sum()
    months = [{"month": m, **{k: round(float(v), 2) for k, v in row.items()}} for m, row in monthly.iterrows()]
    totals = {k: round(float(v), 2) for k, v in table.sum().items()}
    return {
        "months": months,
        "totals": totals,
        "period": [months[0]["month"], months[-1]["month"]],
        "tariff": settings.get("tariff"),
    }


pv = pd.read_parquet(PROCESSED / "PV-15min.parquet")["pv_kw"]
devices = json.loads((PROCESSED / "Flexible-devices.json").read_text())
STATIC.mkdir(exist_ok=True)
year = year_run()
year_settings = json.loads((year / "settings.json").read_text())
for week, (start, end) in WEEKS.items():
    # The demo's own replay of the week (it follows the house rules of the page); otherwise cut from the full year.
    runs = RUNS / "demo" / week
    if not (runs / "settings.json").is_file():
        runs = year
    file = STATIC / f"week-{week}.json"
    week_data = build_week(runs, start, end, json.loads((runs / "settings.json").read_text()))
    file.write_text(json.dumps(week_data, separators=(",", ":")))
    print(f"Saved {file.relative_to(REPO)} from {runs.relative_to(DATA_ROOT)}, {file.stat().st_size / 1e3:.0f} kB")
(STATIC / "year.json").write_text(json.dumps(build_year(year, year_settings), separators=(",", ":")))
print(f"Saved {(STATIC / 'year.json').relative_to(REPO)} from {year.relative_to(DATA_ROOT)}")
