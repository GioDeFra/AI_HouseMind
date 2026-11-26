"""Quantile XGBoost for the hourly forecasts (D-16), its versions and the decision to use it.

Each training produces a new version in the registry (the ``models`` table plus a file in /data/models).
A version becomes champion only if it beats both the baseline rule and the current champion on the same
validation days; otherwise it is kept as retired, and the champion stays. The previous champion is kept
too, so a bad version can be rolled back. If MLFLOW_TRACKING_URI is set (development), every training is
also logged to MLflow, as in the study.
"""

import json
import logging
import os
from datetime import timedelta

import numpy as np
import xgboost as xgb

from housemind.common.times import floor, utc_text
from housemind.forecaster.baseline import baseline_forecast
from housemind.forecaster.data import observations, weather_forecasts
from housemind.forecaster.features import DRIFT_FEATURES, FEATURES, HOUR, SIGNATURE, dataset, rows_for
from housemind.forecaster.metrics import QUANTILES, reference, scores

log = logging.getLogger(__name__)

MIN_DAYS = 28  # below four weeks only the baseline rule is used (D-43)
VALIDATION = timedelta(days=7)
ISSUE_EVERY = 3 * HOUR  # training issues: every third hour keeps a year of data small
# Fixed hyperparameters (D-30); the trainer on a home PC can replace them with a heavier search (D-43).
# The native API is used rather than the scikit-learn one, so the image does not need scikit-learn.
PARAMS = {
    "objective": "reg:quantileerror",
    "quantile_alpha": QUANTILES.tolist(),
    "tree_method": "hist",
    "learning_rate": 0.05,
    "max_depth": 5,
    "min_child_weight": 5,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
    "seed": 0,
    "nthread": 2,  # a modest home server (RNF-03)
}
ROUNDS = 300
# What a PC may change, and within which bounds (D-54): anything else it sends is ignored.
SEARCH_SPACE = {
    "learning_rate": (0.01, 0.3),
    "max_depth": (2, 10),
    "min_child_weight": (1, 50),
    "subsample": (0.5, 1.0),
    "colsample_bytree": (0.5, 1.0),
    "reg_lambda": (0.0, 20.0),
    "rounds": (50, 1500),
}
INTEGER = {"max_depth", "rounds"}


def clean_params(proposed):
    """Keep only known hyperparameters, inside their bounds; return (params, rounds)."""
    params, rounds = dict(PARAMS), ROUNDS
    for name, (low, high) in SEARCH_SPACE.items():
        if name not in proposed:
            continue
        value = float(proposed[name])
        if not np.isfinite(value):
            raise ValueError(f"{name} is not a number")
        value = min(max(value, low), high)
        value = int(round(value)) if name in INTEGER else value
        if name == "rounds":
            rounds = value
        else:
            params[name] = value
    return params, rounds


def fit(x, y, params=None, rounds=None):
    return xgb.train(params or PARAMS, xgb.DMatrix(x, label=y), num_boost_round=rounds or ROUNDS)


def predict(model, x):
    """P10, P50, P90 per row, never crossing and never negative (power drawn or produced)."""
    q = np.asarray(model.predict(xgb.DMatrix(x)), dtype=float).reshape(len(x), len(QUANTILES))
    return np.maximum(np.sort(q, axis=1), 0.0)


def load(path):
    model = xgb.Booster()
    model.load_model(path)
    return model


def champion(db, quantity):
    return db.execute(
        "SELECT * FROM models WHERE quantity = ? AND status = 'champion' ORDER BY version DESC LIMIT 1", (quantity,)
    ).fetchone()


def usable(row):
    """True for a version trained with the inputs the code computes now (HOUSE-82)."""
    return row is not None and row["features"] is not None and json.loads(row["features"]) == SIGNATURE


def ever_trained(db, quantity):
    """True once a version has been trained with today's inputs, champion or not."""
    found = db.execute(
        "SELECT 1 FROM models WHERE quantity = ? AND features = ? LIMIT 1", (quantity, json.dumps(SIGNATURE))
    ).fetchone()
    return found is not None


def promote(db, model_id):
    row = db.execute("SELECT quantity FROM models WHERE id = ?", (model_id,)).fetchone()
    with db:
        db.execute(
            "UPDATE models SET status = 'retired', active = 0 WHERE quantity = ? AND status = 'champion'",
            (row["quantity"],),
        )
        db.execute("UPDATE models SET status = 'champion', active = 1 WHERE id = ?", (model_id,))


def rollback(db, quantity):
    """Put back the previous champion; return its version, or None if there is none (baseline only)."""
    current = champion(db, quantity)
    if current is None:
        return None
    previous = db.execute(
        "SELECT id, version FROM models WHERE quantity = ? AND status = 'retired' AND version < ?"
        " AND error IS NOT NULL ORDER BY version DESC LIMIT 1",
        (quantity, current["version"]),
    ).fetchone()
    with db:
        # clearing the error marks a rolled-back version, so it is never chosen again by a later rollback
        db.execute("UPDATE models SET status = 'retired', active = 0, error = NULL WHERE id = ?", (current["id"],))
        if previous is not None:
            db.execute("UPDATE models SET status = 'champion', active = 1 WHERE id = ?", (previous["id"],))
    return previous["version"] if previous else None


def issues_between(start, end):
    issues, t = [], floor(start, ISSUE_EVERY)
    while t < end:
        issues.append(t)
        t += ISSUE_EVERY
    return issues


def baseline_on(obs, tz, issues, x_issued, starts):
    """Baseline P10-P90 for the same rows as the model, keyed by (issue, start)."""
    by_issue = {
        issue: {t: (p10, p50, p90) for t, p10, p50, p90 in baseline_forecast(obs, issue, tz)} for issue in issues
    }
    return [by_issue[i].get(t) for i, t in zip(x_issued, starts, strict=True)]


def split_data(obs, weather, tz, now):
    """Training and validation rows, the same on the server and on a PC; None if the data are too few."""
    seen = sorted(t for t, v in obs.items() if v is not None and t + HOUR <= now)
    if not seen or seen[-1] - seen[0] < timedelta(days=MIN_DAYS):
        return None
    split = floor(now, HOUR) - VALIDATION - 24 * HOUR
    first = seen[0] + timedelta(days=7)  # a week of history for the lags
    x_train, y_train, _ = dataset(obs, weather, tz, issues_between(first, split))
    valid_issues = issues_between(split, floor(now, HOUR) - 24 * HOUR)
    x_valid, y_valid, valid_issued = dataset(obs, weather, tz, valid_issues)
    if len(y_train) < 200 or len(y_valid) < 24:
        return None
    return x_train, y_train, x_valid, y_valid, valid_issues, valid_issued


def latest_received(db, quantity):
    """Hyperparameters most recently sent by a PC of the home for ``quantity``, or None."""
    row = db.execute(
        "SELECT params FROM hyperparameters WHERE quantity = ? ORDER BY id DESC LIMIT 1", (quantity,)
    ).fetchone()
    return clean_params(json.loads(row["params"])) if row else None


def train(db, quantity, tz, now, model_dir):
    """Train a new version if there is enough data; return (model id or None, a short report).

    The fixed hyperparameters and, if a PC of the home sent some, its own are both tried; the version keeps
    the ones that score better on the validation days (D-54).
    """
    obs = observations(db, quantity)
    data = split_data(obs, weather_forecasts(db), tz, now)
    if data is None:
        return None, "not enough data yet"
    x_train, y_train, x_valid, y_valid, valid_issues, valid_issued = data
    starts = [i + int(lead) * HOUR for i, lead in zip(valid_issued, x_valid[:, 0], strict=True)]
    q_base = baseline_on(obs, tz, valid_issues, valid_issued, starts)
    keep = [k for k, b in enumerate(q_base) if b is not None]
    base_scores = scores(y_valid[keep], np.array([q_base[k] for k in keep]))

    candidates = [("fixed", PARAMS, ROUNDS)]
    received = latest_received(db, quantity)
    if received is not None:
        candidates.append(("home PC", *received))
    tried = []
    for source, params, rounds in candidates:
        candidate = fit(x_train, y_train, params, rounds)
        tried.append((scores(y_valid[keep], predict(candidate, x_valid)[keep]), source, candidate))
    model_scores, params_from, model = min(tried, key=lambda t: t[0]["pinball"])

    current = champion(db, quantity)
    current_pinball = None
    if usable(current):
        current_pinball = scores(y_valid[keep], predict(load(current["file"]), x_valid[keep]))["pinball"]

    version = (db.execute("SELECT MAX(version) FROM models WHERE quantity = ?", (quantity,)).fetchone()[0] or 0) + 1
    os.makedirs(model_dir, exist_ok=True)
    path = os.path.join(model_dir, f"{quantity}-v{version}.json")
    model.save_model(path)
    columns = {name: x_train[:, FEATURES.index(name)] for name in DRIFT_FEATURES}
    ref = {name: reference(values) for name, values in columns.items()}
    better = model_scores["pinball"] < base_scores["pinball"] and (
        current_pinball is None or model_scores["pinball"] < current_pinball
    )
    with db:
        model_id = db.execute(
            "INSERT INTO models (quantity, horizon, version, trained_at, error, baseline_error, coverage, reference,"
            " file, status, params_from, features) VALUES (?, '24h', ?, ?, ?, ?, ?, ?, ?, 'retired', ?, ?)",
            (
                quantity,
                version,
                utc_text(now),
                model_scores["pinball"],
                base_scores["pinball"],
                model_scores["coverage"],
                json.dumps(ref),
                path,
                params_from,
                json.dumps(SIGNATURE),
            ),
        ).lastrowid
    if better:
        promote(db, model_id)
    log_to_mlflow(quantity, version, model_scores, base_scores, path)
    report = (
        f"{quantity} v{version}: pinball {model_scores['pinball']:.3f} vs baseline {base_scores['pinball']:.3f}"
        f", coverage {model_scores['coverage']:.2f}, hyperparameters {params_from},"
        f" {'champion' if better else 'kept aside'}"
    )
    return model_id, report


def model_forecast(db, quantity, issue, tz):
    """[(start, p10, p50, p90)] from the champion, or [] if there is none or its inputs are not today's."""
    row = champion(db, quantity)
    if not usable(row):
        return []
    rows, starts = rows_for(issue, observations(db, quantity), weather_forecasts(db), tz)
    q = predict(load(row["file"]), rows)
    return [(t, *map(float, values)) for t, values in zip(starts, q, strict=True)]


def log_to_mlflow(quantity, version, model_scores, base_scores, path):
    """Log the training to MLflow when a tracking server is configured (development only)."""
    if not os.environ.get("MLFLOW_TRACKING_URI"):
        return
    try:
        import mlflow

        mlflow.set_experiment(f"HouseMind-forecaster-{quantity}")
        with mlflow.start_run(run_name=f"{quantity}-v{version}"):
            mlflow.log_params({**{k: v for k, v in PARAMS.items() if k != "quantile_alpha"}, "rounds": ROUNDS})
            mlflow.log_metrics({f"model_{k}": v for k, v in model_scores.items()})
            mlflow.log_metrics({f"baseline_{k}": v for k, v in base_scores.items()})
            mlflow.log_artifact(path)
    except Exception:
        log.exception("MLflow logging failed; the model is saved anyway")
