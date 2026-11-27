"""The study of the trainer against the NIST notebooks (HOUSE-99): same data, same folds, same scores.

The trainer's cross-validation (trainer/study.py) is run on the NIST year with the folds of the notebooks: two
months each for the non-controllable consumption, one month each for PV and heat pump, from March 2015. Its
nMAE and its calibrated P10-P90 coverage are compared with the values the notebooks saved in their run
folders (``results.json``, or the notebook's own output where the run folder does not have them). Nothing is
trained again in the notebooks.

Only on a machine with the licensed NIST tables, never in CI:
    python -m housemind.trainer.nist --data ./data
"""

import argparse
import json
import os
import re
import time
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from housemind.forecaster.features import Inputs, table
from housemind.forecaster.metrics import scores
from housemind.forecaster.model import PARAMS, calibrated_band, spec_for, subset
from housemind.trainer.study import apply, cross_validate

TIMEZONE = "America/New_York"
LATITUDE, LONGITUDE = 39.135, -77.216
NIST_HOLIDAYS = [
    "2015-02-16",
    "2015-05-25",
    "2015-07-03",
    "2015-07-04",
    "2015-09-07",
    "2015-11-26",
    "2015-11-27",
    "2015-12-24",
    "2015-12-25",
    "2016-01-01",
    "2016-01-18",
]
REMOVED = [
    "Load_ClothesWasherPowerWithStandby",
    "Load_DryerPowerTotal",
    "Elec_PowerDishwasher",
    "DHW_HeatPumpWaterHeaterPowerTotal",
    "HVAC_HeatPumpIndoorUnitPower",
    "HVAC_HeatPumpOutdoorUnitPower",
    "HVAC_DehumidifierPower",
]
UNITS = ["HVAC_HeatPumpIndoorUnitPower", "HVAC_HeatPumpOutdoorUnitPower"]
ROOMS = [
    "IndEnv_RoomTempKitchenTemp",
    "IndEnv_RoomTempDRTemp",
    "IndEnv_RoomTempLRTemp",
    "IndEnv_RoomTempBR4Temp",
    "IndEnv_RoomTempBA1Temp",
    "IndEnv_RoomTempWDTemp",
    "IndEnv_RoomTempMBATemp",
    "IndEnv_RoomTempMBRTemp",
    "IndEnv_RoomTempBR2Temp",
    "IndEnv_RoomTempBR3Temp",
    "IndEnv_RoomTempBA2Temp",
]
HUMIDITY = [
    "IndEnv_KitchenRH",
    "IndEnv_LivingRmRH",
    "IndEnv_MastBedRmRH",
    "IndEnv_Bedroom3RH",
    "IndEnv_Bedroom2RH",
    "IndEnv_MBARH",
]
THERMOSTAT = "IndEnv_RoomTempLRTemp"
SENSORS = [
    *[c for c in ROOMS if c != THERMOSTAT],
    "IndEnv_RoomTempHallLowest",
    "IndEnv_RoomTempHallLowerMid",
    "IndEnv_RoomTempHallMiddle",
    "IndEnv_RoomTempHallUpperMid",
    "IndEnv_RoomTempHallUpper",
    "IndEnv_RoomTempBasementMean",
    *HUMIDITY,
]
EVENTS = [
    ("2015-02-05 17:59", "2015-02-06 12:00"),
    ("2015-05-30 12:00", "2015-06-01 18:00"),
    ("2016-01-25 20:59", "2016-01-26 12:04"),
]
TEMPERATURE = "OutEnv_OutdoorAmbTemp"
# Run folder of each notebook, the version its figures are compared with, and where its band was measured.
NOTEBOOK = {
    ("consumption", "24h"): (
        "nc24h-final-",
        "Local clock",
        "notebooks/non_controllable/01_non_controllable_forecast_24h.ipynb",
    ),
    ("consumption", "2h"): (
        "nc2h-final-",
        "Local clock",
        "notebooks/non_controllable/02_non_controllable_forecast_2h.ipynb",
    ),
    ("pv", "24h"): ("pv24h-", "All together", "notebooks/pv/03_pv_forecast_24h.ipynb"),
    ("pv", "2h"): ("pv2h-", "All together", "notebooks/pv/04_pv_forecast_2h.ipynb"),
    ("heat_pump", "24h"): ("hp24h-final-", "All together", "notebooks/heat_pump/02_heat_pump_forecast_24h.ipynb"),
    ("heat_pump", "2h"): ("hp2h-final-", "All together", "notebooks/heat_pump/03_heat_pump_forecast_2h.ipynb"),
}
NMAE_TOLERANCE = 0.05  # relative
COVERAGE_TOLERANCE = 3.0  # points


def load(processed, quantity, horizon):
    """Inputs of one quantity on the NIST grid, as the notebooks read them."""
    import pandas as pd

    name = "hour" if horizon == "24h" else "15min"
    h = 1 if horizon == "24h" else 4
    columns = ["available_consumption_W", "is_complete_interval", TEMPERATURE, *REMOVED, *ROOMS, *SENSORS]
    frame = pd.read_parquet(
        processed / f"Consumption-{name}-observations.parquet", columns=list(dict.fromkeys(columns))
    )
    grid = pd.DatetimeIndex(frame.index.tz_convert("UTC"), freq=None)
    start, step = grid[0].to_pydatetime(), timedelta(minutes=60 // h)
    weather = pd.read_parquet(processed / f"Weather-{name}.parquet")
    sun, temp = weather["insolation"].to_numpy(dtype=float), frame[TEMPERATURE].to_numpy(dtype=float)
    stored = pd.read_parquet(processed / f"Weather-forecast-{name}.parquet")
    leads = 24 if h == 1 else 8
    issued = grid.get_indexer(pd.to_datetime(stored["issue_utc"], utc=True))
    about = grid.get_indexer(pd.to_datetime(stored["target_utc"], utc=True))
    usable = (issued >= 0) & (about >= 0) & (about - issued >= 0) & (about - issued < leads)
    forecast = {}
    for ours, theirs in (("temperature", "temp_forecast"), ("irradiance", "sun_forecast")):
        values = np.full((len(grid), leads), np.nan)
        values[issued[usable], (about - issued)[usable]] = stored[theirs].to_numpy(dtype=float)[usable]
        forecast[ours] = values
    tz = ZoneInfo(TIMEZONE)
    if quantity == "consumption":
        complete = frame["is_complete_interval"].to_numpy()
        whole = np.where(complete, frame["available_consumption_W"].to_numpy() / 1000, np.nan)
        y = np.where(complete, np.clip(whole - frame[REMOVED].to_numpy().sum(axis=1) / 1000, 0, None), np.nan)
        holidays = set(pd.to_datetime(NIST_HOLIDAYS).date)
        return Inputs(start, step, tz, {"target": y}, holidays=holidays), grid
    if quantity == "pv":
        pv = pd.read_parquet(processed / f"PV-{name}.parquet")["pv_kw"].to_numpy(dtype=float)
        series = {"target": pv, "irradiance": sun, "outdoor_temperature": temp}
        return Inputs(start, step, tz, series, forecast, latitude=LATITUDE, longitude=LONGITUDE), grid
    in_event = np.zeros(len(grid), dtype=bool)
    for a, b in EVENTS:
        in_event |= (grid >= pd.Timestamp(a, tz=TIMEZONE)) & (grid <= pd.Timestamp(b, tz=TIMEZONE))
    heat = ((frame[UNITS[0]] + frame[UNITS[1]]) / 1000).to_numpy()

    def masked(values):
        return np.where(in_event, np.nan, values)

    series = {
        "target": masked(heat),
        "outdoor_temperature": temp,
        "irradiance": sun,
        "indoor_temperature": masked(frame[THERMOSTAT].to_numpy(dtype=float)),
        "rooms": masked(frame[ROOMS].mean(axis=1).to_numpy()),
        "indoor_humidity": masked(frame[HUMIDITY].mean(axis=1).to_numpy() * 100),
        **{f"indoor:{s}": masked(frame[s].to_numpy(dtype=float)) for s in SENSORS},
    }
    return Inputs(start, step, tz, series, forecast, excluded=in_event), grid


def folds_of(grid, months):
    """(start, end) positions of the notebooks' folds: local months from March 2015."""
    import pandas as pd

    key = pd.Series(grid.tz_convert(TIMEZONE).strftime("%Y-%m"))
    first = dict(zip(key.drop_duplicates(), key.drop_duplicates().index, strict=True))
    starts = [first[m] for m in months]
    return [(s, starts[k + 1] if k + 1 < len(starts) else len(grid)) for k, s in enumerate(starts)]


def notebook_values(runs, root, quantity, horizon):
    """nMAE (%) and calibrated coverage (%) the notebook saved for its version."""
    prefix, version, notebook = NOTEBOOK[(quantity, horizon)]
    folders = sorted(p for p in runs.glob(f"{prefix}*") if (p / "results.json").exists())
    results = json.loads((folders[-1] / "results.json").read_text())
    nmae = results["overall"][version]["nMAE %"]
    band = results["band"]
    coverage = band.get("calibrated coverage %") or band.get("calibrated inside %")
    if coverage is None:  # the heat pump notebooks print it only
        nb = json.loads((root / notebook).read_text())
        outputs = [o for c in nb["cells"] for o in c.get("outputs", [])]
        text = "".join("".join(o.get("text", "")) + "".join(o.get("data", {}).get("text/plain", "")) for o in outputs)
        coverage = float(re.search(r"calibrated inside %\s+([\d.]+)", text).group(1))
    return nmae, coverage, version, folders[-1].name


def calibrated(rows, q, fold_of, spec):
    """The band learned on the folds before each one, as in the notebooks."""
    found = q.copy()
    for k in sorted(set(fold_of[fold_of >= 1])):
        earlier = (fold_of >= 0) & (fold_of < k)
        band = calibrated_band(subset(rows, earlier), q[earlier], spec)
        now = fold_of == k
        found[now] = apply(band, subset(rows, now), q[now], spec)
    return found


def compare(data_dir, root, quantity, horizon):
    started = time.perf_counter()
    processed = Path(data_dir) / "NIST" / "processed"
    inputs, grid = load(processed, quantity, horizon)
    spec = spec_for(quantity, horizon, inputs.sources())
    if quantity == "consumption":
        months = ["2015-03", "2015-05", "2015-07", "2015-09", "2015-11", "2016-01"]
        first = 168 * (1 if horizon == "24h" else 4)
    else:
        months = [f"2015-{m:02d}" for m in range(3, 13)] + ["2016-01"]
        first = (15 * 24 if quantity == "pv" else 168) * (1 if horizon == "24h" else 4)
    folds = folds_of(grid, months)
    rows = table(spec.kind, horizon, inputs, np.arange(first, folds[-1][1] - 24 * (1 if horizon == "24h" else 4)))
    params = {**PARAMS, "nthread": os.cpu_count() or 2}
    q, fold_of = cross_validate(rows, spec, folds, inputs, None, None, params)
    tested = (fold_of >= 0) & np.isfinite(q[:, 1])
    y = rows["y"]
    nmae = 100 * np.abs(y[tested] - q[tested, 1]).sum() / y[tested].sum()
    if quantity == "consumption":  # band learned on earlier folds, measured on folds 2 to 6
        band = calibrated(rows, q, fold_of, spec)
        period = tested & (fold_of >= 1)
    else:  # PV and heat pump: the band works on two-month groups and is measured from July
        band = calibrated(rows, q, np.where(fold_of >= 0, fold_of // 2, -1), spec)
        period = tested & (fold_of >= 4)
        if quantity == "pv":  # daylight only: measured irradiance above 0.01 kW/m² at the target
            sun = inputs.series["irradiance"]
            period &= np.nan_to_num(sun[np.clip(rows["target"], 0, len(sun) - 1)]) > 0.01
    inside = (y[period] >= band[period, 0]) & (y[period] <= band[period, 2])
    ours = {
        "pinball": scores(y[tested], q[tested])["pinball"],
        "nmae": float(nmae),
        "coverage": float(100 * inside.mean()),
        "rows": int(tested.sum()),
        "minutes": round((time.perf_counter() - started) / 60, 1),
    }
    theirs_nmae, theirs_coverage, version, folder = notebook_values(
        Path(data_dir) / "NIST" / "runs", root, quantity, horizon
    )
    ours |= {
        "notebook_nmae": theirs_nmae,
        "notebook_coverage": theirs_coverage,
        "notebook_version": version,
        "run_folder": folder,
        "nmae_ok": abs(ours["nmae"] - theirs_nmae) <= NMAE_TOLERANCE * theirs_nmae,
        "coverage_ok": abs(ours["coverage"] - theirs_coverage) <= COVERAGE_TOLERANCE,
    }
    return ours


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", default=os.environ.get("DATA_DIR", "data"), help="folder with NIST/processed")
    parser.add_argument("--only", help="comma-separated, e.g. pv:24h,heat_pump:2h")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    out = Path(args.data) / "NIST" / "runs" / "study_vs_notebooks.json"
    found = json.loads(out.read_text()) if out.exists() else {}
    for quantity, horizon in NOTEBOOK:
        name = f"{quantity}:{horizon}"
        if args.only and name not in args.only.split(","):
            continue
        found[name] = compare(args.data, root, quantity, horizon)
        print(name, json.dumps(found[name]), flush=True)
        out.write_text(json.dumps(found, indent=2))  # kept outside Git with the other runs
    print(f"written {out}")


if __name__ == "__main__":
    main()
