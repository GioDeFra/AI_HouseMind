"""The study of the notebooks, repeated on the data of one home (HOUSE-93, D-54, D-57, D-58).

The same path as the NIST study, with the same feature module and the same model (D-55):

1. time folds: each fold is forecast by a model trained only on what had ended before it starts;
2. the model against the baseline rule on the same folds;
3. the training window chosen by the folds among 180 days, 365 days, all the history and, after a change in
   the home, only the days since the change (D-58);
4. Optuna on the notebooks' search space, with early stopping, on the days before the last fold; the tuned
   hyperparameters are kept only if they do better than the fixed ones on that last fold (D-57: no AutoML);
5. the P10-P90 band calibrated on the folds, per lead and local hour;
6. the final model on the chosen window, and a report: folds, window, tuning, band, data hash, seed, versions,
   days with weather, and a drift report made with Evidently when it is installed (D-56).

The Optuna trials are kept in the trainer's state folder, so a study stopped because the PC was switched off
starts again from the trials already done (D-59). Nothing here runs on the home server.
"""

import hashlib
import json
import logging
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

import housemind
from housemind.common.times import floor
from housemind.forecaster import features as feature_lists
from housemind.forecaster.data import KIND, Home, build_inputs, weather_arrays
from housemind.forecaster.features import (
    DRIFT_FEATURES,
    FEATURES_VERSION,
    HORIZONS,
    HOUR,
    LEVEL_FEATURE,
    table,
)
from housemind.trainer.station import processors
from housemind.forecaster.metrics import reference, scores
from housemind.forecaster.model import (
    PARAMS,
    ROUNDS,
    baseline_grid,
    baseline_on,
    calibrated_band,
    fit_parts,
    predict_parts,
    spec_for,
    subset,
    to_json,
)

log = logging.getLogger(__name__)

FOLDS = 6
FOLD_MIN_DAYS = 14
TRAIN_ONLY = 0.4  # the first part of the history only trains, as February in the notebooks
MIN_TRAIN_DAYS = 28
WINDOWS = {"180 days": 180, "365 days": 365, "all": None}
MAX_TREES, EARLY_STOPPING = 3000, 50
TRIALS = 30
ISSUE_EVERY = {"24h": 2 * HOUR, "2h": HOUR}  # a forecast every two hours keeps a year of rows small enough
# the drift report (HOUSE-159): the last two weeks against the same two weeks a year before, or the two weeks before
# when there is no year yet; the calendar is left out (it changes by itself), and the data have changed only when
# at least DRIFT_SHARE of the other features did
RECENT = timedelta(days=14)
YEAR_AGO = timedelta(days=364)  # 52 weeks: the same weekdays
DRIFT_SHARE = 0.3
MIN_DRIFT_ROWS = 50
# the features that only read the clock and the holidays: never compared, they change by themselves
CALENDAR = {
    f.name
    for value in vars(feature_lists).values()
    if isinstance(value, list)
    for f in value
    if isinstance(f, feature_lists.Feature) and f.needs <= {"calendar", "holidays"}
}


def search_space(trial):
    """The notebooks' search space (section 12)."""
    return {
        "max_depth": trial.suggest_int("max_depth", 4, 12),
        "learning_rate": trial.suggest_float("learning_rate", 0.01, 0.2, log=True),
        "subsample": trial.suggest_float("subsample", 0.5, 1.0),
        "colsample_bytree": trial.suggest_float("colsample_bytree", 0.3, 1.0),
        "min_child_weight": trial.suggest_float("min_child_weight", 1, 500, log=True),
        "reg_lambda": trial.suggest_float("reg_lambda", 1e-3, 10, log=True),
    }


SEARCHED = ["max_depth", "learning_rate", "subsample", "colsample_bytree", "min_child_weight", "reg_lambda"]


def data_hash(payload):
    """Fingerprint of the data a study saw: the same data give the same hash, on any machine."""
    data = {k: payload.get(k) for k in ("quantity", "horizon", "observations", "weather", "extra", "excluded")}
    if payload.get("presence") is not None:  # only homes with a source of home empty hash it (HOUSE-104)
        data["presence"] = payload["presence"]
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def code_version():
    commit = os.environ.get("HOUSEMIND_COMMIT")
    return f"{housemind.__version__}+{commit}" if commit else housemind.__version__


def unpack(payload):
    """The home's data from the server, as the forecaster's own code reads them."""
    horizon = payload.get("horizon", "24h")
    step = timedelta(hours=1) / HORIZONS[horizon]
    presence = payload.get("presence")
    home = Home(
        ZoneInfo(payload["timezone"]),
        payload.get("latitude"),
        payload.get("longitude"),
        payload.get("holidays"),
        presence=presence is not None,
        weather=payload.get("use_weather", True),
    )
    now = datetime.fromisoformat(payload["now"])
    obs = {datetime.fromisoformat(t): kw for t, kw in payload["observations"]}
    extra = {
        name: {datetime.fromisoformat(t): v for t, v in values} for name, values in (payload.get("extra") or {}).items()
    }
    weather = weather_arrays([(row[1], row[0], row[2], row[3]) for row in payload["weather"]]) if home.weather else None
    known = [t for t, v in obs.items() if v is not None]
    if not known:
        return None
    excluded = [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in payload.get("excluded") or []]
    start = floor(min(known), HOUR)
    inputs = build_inputs(
        home,
        {"target": obs, **extra},
        weather,
        start,
        floor(now, HOUR) + 25 * HOUR,
        step,
        24 * HORIZONS[horizon],
        excluded,
        [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in presence or []],
    )
    change = payload.get("since_change")
    return inputs, home, now, datetime.fromisoformat(change) if change else None


def length_of(spec):
    """Intervals one target covers: an hour of consumption, one interval otherwise."""
    return HORIZONS[spec.horizon] if spec.kind == "consumption" else 1


def make_folds(inputs, rows, now):
    """(start, end) positions of the tested folds: the first part of the history only trains."""
    if not len(rows["issue"]):
        return []
    first, last = int(rows["issue"].min()), inputs.position(floor(now, HOUR) - 24 * HOUR)
    day = int(timedelta(days=1) / inputs.step)
    start = first + max(int((last - first) * TRAIN_ONLY), MIN_TRAIN_DAYS * day)
    if last - start < FOLD_MIN_DAYS * day:
        return []
    length = max(FOLD_MIN_DAYS * day, (last - start) // FOLDS)
    cuts = list(range(start, last, length))
    if len(cuts) > 1 and last - cuts[-1] < FOLD_MIN_DAYS * day:  # a short last piece joins the fold before
        cuts.pop()
    return [(cut, cuts[k + 1] if k + 1 < len(cuts) else last) for k, cut in enumerate(cuts)]


def window_start(cut, window, inputs, since_change):
    """First position a model trained at ``cut`` may read, for a window in days ("since" = the last change)."""
    if window == "since":
        return inputs.position(since_change)
    if window is None:
        return 0
    return cut - int(timedelta(days=window) / inputs.step)


def train_rows(rows, spec, cut, begin):
    """Rows whose target ended before ``cut`` and starts in the window."""
    return subset(rows, (rows["target"] + length_of(spec) <= cut) & (rows["target"] >= begin))


def cross_validate(rows, spec, folds, inputs, window, since_change, params, rounds=None, trees=None):
    """Out-of-fold P10-P90 of every tested row (NaN elsewhere) and the fold of each row (-1 if none)."""
    q = np.full((len(rows["y"]), 3), np.nan)
    fold_of = np.full(len(rows["y"]), -1)
    for k, (cut, end) in enumerate(folds):
        known = train_rows(rows, spec, cut, max(window_start(cut, window, inputs, since_change), 0))
        test = (rows["issue"] >= cut) & (rows["issue"] < end)
        if not test.any() or len(known["y"]) < 200:
            continue
        if not (known["target"] + length_of(spec) <= cut).all() or not (rows["issue"][test] >= cut).all():
            raise RuntimeError("a fold would train on its own days")  # as the notebooks' assertions
        model = {"spec": spec, "parts": fit_parts(known, spec, params, rounds, inputs.step, trees=trees)}
        q[test] = predict_parts(model, subset(rows, test))
        fold_of[test] = k
    return q, fold_of


def scored(rows, q, mask):
    ok = mask & np.isfinite(q[:, 1])
    return scores(rows["y"][ok], q[ok]) if ok.any() else None


def choose_window(rows, spec, folds, inputs, now, since_change, params):
    """Pinball on the folds of every window that fits the history; the lowest wins (D-58)."""
    history_days = (now - inputs.time(int(rows["target"].min()))) / timedelta(days=1)
    windows = {name: days for name, days in WINDOWS.items() if days is None or days < history_days}
    if since_change is not None and inputs.position(since_change) > 0:
        windows["since the change"] = "since"
    results = {}
    for name, window in windows.items():
        q, fold_of = cross_validate(rows, spec, folds, inputs, window, since_change, params)
        result = scored(rows, q, fold_of >= 0)
        if result is not None:
            results[name] = result["pinball"]
    if not results:  # no fold has a day to score: the history ends long before now (HOUSE-155)
        return None
    best = min(results, key=results.get)
    return best, windows[best], results


def tune(rows, spec, folds, inputs, window, since_change, storage, name, trials, deadline, seed):
    """Optuna on the days before the last fold, with early stopping; the trials stay in ``storage`` (D-59)."""
    import optuna  # only on the PC

    evaluation = folds[-1][0]
    validation = folds[-2][0] if len(folds) > 1 else evaluation - (evaluation - int(rows["issue"].min())) // 5
    begin = max(window_start(validation, window, inputs, since_change), 0)
    fit_on = train_rows(rows, spec, validation, begin)
    check = subset(rows, (rows["issue"] >= validation) & (rows["target"] + length_of(spec) <= evaluation))

    def objective(trial):
        params = {**PARAMS, **search_space(trial), "nthread": processors(), "seed": seed}
        parts = fit_parts(fit_on, spec, params, MAX_TREES, inputs.step, valid=check, early_stopping=EARLY_STOPPING)
        trial.set_user_attr("trees", [part["trees"] for part in parts])
        q = predict_parts({"spec": spec, "parts": parts}, check)
        result = scored(check, q, np.ones(len(check["y"]), dtype=bool))
        return result["pinball"] if result else float("inf")

    optuna.logging.set_verbosity(optuna.logging.WARNING)
    study = optuna.create_study(
        direction="minimize",
        study_name=name,
        storage=storage,
        load_if_exists=True,
        sampler=optuna.samplers.TPESampler(seed=seed),
    )
    if not study.trials:
        study.enqueue_trial({k: PARAMS[k] for k in SEARCHED})  # the fixed parameters are the first trial
    done = sum(t.state == optuna.trial.TrialState.COMPLETE for t in study.trials)
    left = max(0, trials - done)
    if left:
        study.optimize(objective, n_trials=left, timeout=max(1.0, deadline - time.monotonic()), catch=(ValueError,))
    complete = [t for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE]
    fixed = complete[0]
    best = min(complete, key=lambda t: t.value)
    return {
        "trials": len(complete),
        "fixed": {"params": {k: PARAMS[k] for k in SEARCHED}, "trees": fixed.user_attrs["trees"], "value": fixed.value},
        "best": {"params": best.params, "trees": best.user_attrs["trees"], "value": best.value},
        "evaluation": evaluation,
        "begin": begin,
    }


def compare_on_last_fold(rows, spec, inputs, tuning, window, since_change, seed):
    """Fixed and tuned hyperparameters, each trained up to the last fold with its trees, judged on that fold."""
    evaluation = tuning["evaluation"]
    begin = max(window_start(evaluation, window, inputs, since_change), 0)
    known = train_rows(rows, spec, evaluation, begin)
    test = rows["issue"] >= evaluation
    found = {}
    for name in ("fixed", "best"):
        params = {**PARAMS, **tuning[name]["params"], "nthread": processors(), "seed": seed}
        trees = [{k: v or ROUNDS for k, v in t.items()} for t in tuning[name]["trees"]]
        model = {"spec": spec, "parts": fit_parts(known, spec, params, ROUNDS, inputs.step, trees=trees)}
        tested = subset(rows, test)
        found[name] = scored(tested, predict_parts(model, tested), np.ones(int(test.sum()), dtype=bool))
    return found


def extra_columns(rows, name):
    return [c for c in rows if c.startswith(f"x_{name}_")]


def choose_extras(rows, spec, folds, inputs, window, since_change, params, quantity, seed=0):
    """The extra sensors worth keeping (HOUSE-109), and what the report says of them.

    On the same folds: the model without extras, the permutation importance of each extra on the validation fold
    (its inputs shuffled together, the pinball rise), and the model with the extras that matter. These are kept only
    if they lower the pinball of the folds against the model without any."""
    extras = sorted(s.split(":", 1)[1] for s in inputs.sources() if s.startswith("extra:"))
    if not extras:
        return [], None
    others = [s for s in inputs.sources() if not s.startswith("extra:")]
    without = spec_for(quantity, spec.horizon, others)

    def folds_pinball(chosen):
        q, fold_of = cross_validate(rows, chosen, folds, inputs, window, since_change, params)
        result = scored(rows, q, fold_of >= 0)
        return result["pinball"] if result else float("inf")

    base = folds_pinball(without)
    validation = folds[-1][0]
    begin = max(window_start(validation, window, inputs, since_change), 0)
    known = train_rows(rows, spec, validation, begin)
    test = rows["issue"] >= validation
    tested = subset(rows, test)
    model = {"spec": spec, "parts": fit_parts(known, spec, params, None, inputs.step)}
    everything = np.ones(int(test.sum()), dtype=bool)
    reference_pinball = scored(tested, predict_parts(model, tested), everything)["pinball"]
    rng = np.random.default_rng(seed)
    importance = {}
    for name in extras:
        order = rng.permutation(int(test.sum()))
        shuffled = {**tested, **{c: tested[c][order] for c in extra_columns(tested, name)}}
        importance[name] = scored(shuffled, predict_parts(model, shuffled), everything)["pinball"] - reference_pinball
    useful = [name for name in extras if importance[name] > 1e-3 * reference_pinball]
    with_useful = base
    if useful:
        with_useful = folds_pinball(spec_for(quantity, spec.horizon, [*others, *(f"extra:{n}" for n in useful)]))
    kept = useful if with_useful < base else []
    report = {
        "declared": extras,
        "importance": importance,
        "kept": kept,
        "pinball_without": base,
        "pinball_with_kept": with_useful if kept else base,
        "gain": (base - with_useful) / base if kept and base else 0.0,
    }
    return kept, report


def band_coverage(rows, q, fold_of, spec):
    """Coverage of the raw band and of the band calibrated on earlier folds only, folds 2 onwards."""
    later = fold_of >= 1
    calibrated = q.copy()
    for k in sorted(set(fold_of[later])):
        earlier = (fold_of >= 0) & (fold_of < k)
        band = calibrated_band(subset(rows, earlier), q[earlier], spec)
        now = fold_of == k
        calibrated[now] = apply(band, subset(rows, now), q[now], spec)
    raw = scored(rows, q, later)
    cal = scored(rows, calibrated, later)
    return (raw["coverage"] if raw else None), (cal["coverage"] if cal else None)


def apply(band, rows, q, spec):
    from housemind.forecaster.model import apply_band

    return apply_band(band, rows, q, spec)


def days_with_weather(inputs, rows):
    """Days of the history whose forecasts had a weather forecast (D-62)."""
    values = inputs.forecast.get("temperature")
    if values is None:
        return 0, 0
    day = int(timedelta(days=1) / inputs.step)
    with_data = set((rows["issue"] // day).tolist())
    with_weather = {d for d in with_data if np.isfinite(values[d * day : (d + 1) * day, 0]).any()}
    return len(with_weather), len(with_data)


def frame(rows, names):
    import pandas as pd

    return pd.DataFrame({name: rows[name] for name in names if name in rows})


def drift_periods(rows, inputs, now):
    """(recent, reference, against): masks of the rows of the last two weeks and of the weeks they are compared
    with, the same ones a year before if the history has them, else the two weeks before."""
    end = floor(now, HOUR)
    issue = rows["issue"]
    recent = issue >= inputs.position(end - RECENT)
    year = (issue >= inputs.position(end - YEAR_AGO - RECENT)) & (issue < inputs.position(end - YEAR_AGO))
    if year.sum() >= MIN_DRIFT_ROWS:
        return recent, year, "the same two weeks a year ago"
    before = (issue >= inputs.position(end - 2 * RECENT)) & ~recent
    return recent, before, "the two weeks before"


def drift_report(rows, spec, inputs, now, path):
    """Evidently's data drift report (D-56, HOUSE-159): (path, verdict) or (None, None). The verdict says, in plain
    words for the page of the PC, whether the data of the home have changed."""
    os.environ.setdefault("DO_NOT_TRACK", "1")  # no usage statistics leave the PC
    try:
        from evidently import Dataset, DataDefinition, Report
        from evidently.presets import DataDriftPreset
    except ImportError:
        return None, None
    recent, base, against = drift_periods(rows, inputs, now)
    if recent.sum() < MIN_DRIFT_ROWS or base.sum() < MIN_DRIFT_ROWS:
        return None, None
    # the calendar changes by itself; a feature empty in either period cannot be compared
    names = [
        n
        for n in spec.features
        if n in rows and n not in CALENDAR and all(np.isfinite(rows[n][part]).any() for part in (recent, base))
    ]
    if not names:
        return None, None
    definition = DataDefinition(numerical_columns=names)
    current = Dataset.from_pandas(frame(subset(rows, recent), names), data_definition=definition)
    past = Dataset.from_pandas(frame(subset(rows, base), names), data_definition=definition)
    try:
        snapshot = Report([DataDriftPreset(drift_share=DRIFT_SHARE)]).run(current, past)
        snapshot.save_html(str(path))
        counted = next(m["value"] for m in snapshot.dict()["metrics"] if "DriftedColumnsCount" in m["metric_name"])
    except (ValueError, TypeError, ZeroDivisionError, KeyError, StopIteration) as e:  # an extra: never in the way
        log.warning("drift report not made: %s", e)
        return None, None
    share = float(counted["share"])
    verdict = {"share": round(share, 3), "columns": len(names), "changed": share >= DRIFT_SHARE, "against": against}
    return path, verdict


def log_to_mlflow(report, files):
    """The study as one MLflow run, when a tracking server is configured."""
    if not os.environ.get("MLFLOW_TRACKING_URI"):
        return None
    try:
        import mlflow

        mlflow.set_experiment(f"HouseMind-study-{report['quantity']}-{report['horizon']}")
        with mlflow.start_run(run_name=f"{report['quantity']}-{report['horizon']}-{report['data_hash'][:8]}") as run:
            mlflow.set_tags({"code_version": report["code_version"], "data_hash": report["data_hash"]})
            mlflow.log_params(
                {
                    "window": report["window"],
                    "features_version": report["features_version"],
                    "features": len(report["features"]),
                    "seed": report["seed"],
                    "trials": report["tuning"]["trials"],
                    "hyperparameters": report["tuning"]["chosen"],
                    "extras_kept": ",".join((report.get("extras") or {}).get("kept", [])) or "none",
                    **{f"param_{k}": v for k, v in report["params"].items()},
                }
            )
            mlflow.log_metrics(
                {
                    "cv_pinball": report["cv"]["model"]["pinball"],
                    "cv_baseline_pinball": report["cv"]["baseline"]["pinball"],
                    "cv_mae": report["cv"]["model"]["mae"],
                    "coverage_raw": report["coverage"]["raw"] or 0.0,
                    "coverage_calibrated": report["coverage"]["calibrated"] or 0.0,
                    "days_with_weather": report["days_with_weather"],
                    "extras_gain": (report.get("extras") or {}).get("gain", 0.0),
                }
            )
            for path in files:
                mlflow.log_artifact(str(path))
            return run.info.run_id
    except Exception:
        log.exception("MLflow logging failed; the study goes on")
        return None


def run_study(payload, state_dir, minutes=120, trials=TRIALS, seed=0, clock=time.monotonic):
    """The whole study on one quantity; return {"model", "report", "reference", "settings"} or None."""
    deadline = clock() + minutes * 60
    quantity, horizon = payload["quantity"], payload.get("horizon", "24h")
    unpacked = unpack(payload)
    if unpacked is None:
        return None
    inputs, home, now, since_change = unpacked
    spec = spec_for(quantity, horizon, inputs.sources())
    every = int(ISSUE_EVERY[horizon] / inputs.step)
    issues = np.arange(int(timedelta(days=7) / inputs.step), inputs.position(floor(now, HOUR) - 24 * HOUR), every)
    rows = table(KIND[quantity], horizon, inputs, issues)
    folds = make_folds(inputs, rows, now)
    if not folds:
        return None
    digest = data_hash(payload)
    fixed = {**PARAMS, "nthread": processors(), "seed": seed}

    chosen_window = choose_window(rows, spec, folds, inputs, now, since_change, fixed)
    if chosen_window is None:
        return None
    window_name, window, windows = chosen_window
    log.info("%s %s: window %s (%s)", quantity, horizon, window_name, {k: round(v, 4) for k, v in windows.items()})
    kept, extras = choose_extras(rows, spec, folds, inputs, window, since_change, fixed, quantity, seed)
    if extras is not None:  # from here on the model reads only the extra sensors that help (HOUSE-109)
        chosen = [s for s in inputs.sources() if not s.startswith("extra:") or s.split(":", 1)[1] in kept]
        spec = spec_for(quantity, horizon, chosen)
        log.info("%s %s: extra sensors kept %s of %s", quantity, horizon, kept, extras["declared"])
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    storage = f"sqlite:///{state_dir / 'optuna.db'}"
    tuning = tune(
        rows,
        spec,
        folds,
        inputs,
        window,
        since_change,
        storage,
        f"{quantity}-{horizon}-{digest[:16]}",
        trials,
        deadline,
        seed,
    )
    last_fold = compare_on_last_fold(rows, spec, inputs, tuning, window, since_change, seed)
    tuned_better = (
        last_fold["best"] and last_fold["fixed"] and last_fold["best"]["pinball"] < last_fold["fixed"]["pinball"]
    )
    chosen = "tuned" if tuned_better else "fixed"
    params = {**PARAMS, **tuning["best" if tuned_better else "fixed"]["params"], "nthread": 2, "seed": seed}
    trees = [{k: v or ROUNDS for k, v in t.items()} for t in tuning["best" if tuned_better else "fixed"]["trees"]]

    # every fold again with the chosen hyperparameters: the model's error and the band of the report
    q, fold_of = cross_validate(rows, spec, folds, inputs, window, since_change, params, ROUNDS, trees)
    tested = fold_of >= 0
    tested_rows = subset(rows, tested)
    q_base = (
        baseline_on(inputs, tested_rows, home.tz) if spec.horizon == "24h" else baseline_grid(inputs, tested_rows, spec)
    )
    both = np.isfinite(q[tested, 1]) & np.isfinite(q_base[:, 1])
    model_cv = scores(rows["y"][tested][both], q[tested][both])
    y_tested = rows["y"][tested][both]
    model_cv["nmae"] = float(np.abs(y_tested - q[tested][both][:, 1]).sum() / max(y_tested.sum(), 1e-9))
    base_cv = scores(rows["y"][tested][both], q_base[both])
    per_fold = []
    for k, (cut, end) in enumerate(folds):
        mask = (fold_of[tested] == k) & both
        if mask.any():
            entry = {
                "start": inputs.time(cut).isoformat(),
                "end": inputs.time(end).isoformat(),
                "rows": int(mask.sum()),
            }
            entry["model"] = scores(rows["y"][tested][mask], q[tested][mask])
            entry["baseline"] = scores(rows["y"][tested][mask], q_base[mask])
            per_fold.append(entry)
    raw_coverage, calibrated_coverage = band_coverage(rows, q, fold_of, spec)
    band = calibrated_band(subset(rows, tested), q[tested], spec)

    begin = max(window_start(inputs.position(floor(now, HOUR)), window, inputs, since_change), 0)
    final_rows = subset(rows, rows["target"] >= begin)
    model = {"spec": spec, "parts": fit_parts(final_rows, spec, params, ROUNDS, inputs.step, trees=trees), "band": band}
    names = [n for n in [*DRIFT_FEATURES[spec.kind], LEVEL_FEATURE[spec.kind]] if n in final_rows]
    ref = {name: reference(final_rows[name]) for name in dict.fromkeys(names)}
    with_weather, with_data = days_with_weather(inputs, rows)
    report = {
        "quantity": quantity,
        "horizon": horizon,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "code_version": code_version(),
        "features_version": FEATURES_VERSION,
        "features": spec.features,
        "data_hash": digest,
        "seed": seed,
        "rows": int(len(rows["y"])),
        "days": with_data,
        "days_with_weather": with_weather,
        "folds": per_fold,
        "cv": {"model": model_cv, "baseline": base_cv},
        "windows": windows,
        "window": window_name,
        "tuning": {
            "trials": tuning["trials"],
            "validation_pinball": {"fixed": tuning["fixed"]["value"], "tuned": tuning["best"]["value"]},
            "last_fold": last_fold,
            "chosen": chosen,
        },
        "params": {k: params[k] for k in SEARCHED},
        "trees": trees,
        "coverage": {"raw": raw_coverage, "calibrated": calibrated_coverage},
        "extras": extras,
    }
    files = []
    report_file = state_dir / f"report-{quantity}-{horizon}.json"
    drift, verdict = drift_report(rows, spec, inputs, now, state_dir / f"drift-{quantity}-{horizon}.html")
    report["drift_report"] = drift.name if drift else "Evidently not installed or too few rows"
    report["drift"] = verdict
    report_file.write_text(json.dumps(report, indent=2))
    files.append(report_file)
    if drift:
        files.append(drift)
    report["mlflow_run"] = log_to_mlflow(report, files)
    settings = {
        "params": report["params"],
        "trees": trees,
        "window": window_name,
        "window_days": window if isinstance(window, int) else None,
        "since": since_change.isoformat() if window == "since" else None,
        "extras": kept,
    }
    return {"model": to_json(model), "report": report, "reference": ref, "settings": settings}
