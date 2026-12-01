"""The forecasts of the NIST year as the forecaster makes them, retrained every week on the past only (HOUSE-128).

For each quantity the plan reads (consumption without the devices, solar production) and for the heat pump, 24
hours ahead every hour and 2 hours ahead every 15 minutes: the features of the shared module, the parameters of the
notebooks (``model.PARAMS``), a new model every week trained on everything before it, and the calibrated band
learned on the weeks before. The models learn from the hours whose value is known; they forecast every hour, as the
service does, also where the true value will be missing. The inputs of each issue are what was known at that time,
so making them all at once gives the same numbers as making them one at a time in the service. Their nMAE over the
year, on the hours with a known value, is compared with the study's parity with the notebooks (README, M5).

    PYTHONPATH=src python tests/nist_forecasts.py              # about two hours, in the background
    PYTHONPATH=src python tests/nist_forecasts.py --only pv:24h

The forecasts are written to DATA_DIR/NIST/runs/year-forecasts/, outside Git, for tests/nist_year.py.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from housemind.forecaster.features import table
from housemind.forecaster.model import PARAMS, calibrated_band, fit_parts, predict_parts, spec_for, subset
from housemind.trainer.nist import load
from housemind.trainer.study import apply, train_rows

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data")) / "NIST"
OUT = DATA / "runs" / "year-forecasts"
PERIOD = ("2015-03-01", "2016-01-31")
LOCAL = "America/New_York"
PARITY = {"consumption": (7.64, 6.20), "pv": (25.42, 21.62), "heat_pump": (33.60, 32.71)}  # 24 h, 2 h (README)
WANTED = [(q, h) for q in ("consumption", "pv", "heat_pump") for h in ("24h", "2h")]


def walk_forward(quantity, horizon):
    import pandas as pd

    began = time.perf_counter()
    inputs, grid = load(DATA / "processed", quantity, horizon)
    spec = spec_for(quantity, horizon, inputs.sources())
    per_hour = 1 if horizon == "24h" else 4
    start = int(grid.searchsorted(pd.Timestamp(PERIOD[0], tz=LOCAL)))
    end = int(grid.searchsorted(pd.Timestamp(PERIOD[1], tz=LOCAL)))
    week = 168 * per_hour
    folds = [(cut, min(cut + week, end)) for cut in range(start, end, week)]
    first = (15 * 24 if quantity == "pv" else 168) * per_hour  # as the study: the history a forecast reads back
    known = table(spec.kind, horizon, inputs, np.arange(first, end))  # rows with a true value, to learn and score
    every = table(spec.kind, horizon, inputs, np.arange(start, end), training=False)  # what the service forecasts
    params = {**PARAMS, "nthread": os.cpu_count() or 2}
    q_known = np.full((len(known["y"]), 3), np.nan)
    q_every = np.full((len(every["y"]), 3), np.nan)
    for cut, until in folds:
        model = {"spec": spec, "parts": fit_parts(train_rows(known, spec, cut, 0), spec, params, None, inputs.step)}
        earlier = np.isfinite(q_known[:, 1])  # the weeks already forecast: the band of this week (as the study)
        band = calibrated_band(subset(known, earlier), q_known[earlier], spec) if earlier.any() else None
        for rows, q in ((known, q_known), (every, q_every)):  # the band is learned on the raw quantiles of before
            week = (rows["issue"] >= cut) & (rows["issue"] < until)
            if week.any():
                q[week] = predict_parts(model, subset(rows, week))
                if rows is every and band is not None:
                    q[week] = apply(band, subset(rows, week), q[week], spec)
    tested = np.isfinite(q_known[:, 1]) & (known["issue"] >= start)
    y = known["y"]
    nmae = 100 * np.abs(y[tested] - q_known[tested, 1]).sum() / y[tested].sum()
    made = np.isfinite(q_every[:, 1])
    np.savez_compressed(
        OUT / f"{quantity}-{horizon}.npz",
        issue=every["issue"][made],
        target=every["target"][made],
        q=q_every[made],
        start=np.array([grid[0].value]),
        step_s=np.array([3600 // per_hour]),
    )
    return {
        "nmae": round(float(nmae), 2),
        "parity_nmae": PARITY[quantity][0 if horizon == "24h" else 1],
        "weeks": len(folds),
        "rows": int(tested.sum()),
        "forecast_issues": int(len(np.unique(every["issue"][made]))),
        "minutes": round((time.perf_counter() - began) / 60, 1),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", help="comma-separated, e.g. consumption:24h,pv:2h")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    report = OUT / "nmae.json"
    found = json.loads(report.read_text()) if report.exists() else {}
    for quantity, horizon in WANTED:
        name = f"{quantity}:{horizon}"
        if args.only and name not in args.only.split(","):
            continue
        found[name] = walk_forward(quantity, horizon)
        print(name, json.dumps(found[name]), flush=True)
        report.write_text(json.dumps(found, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
