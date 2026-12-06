"""Quantile XGBoost for the forecasts (D-16), built as in the study notebooks, its versions and the decision to use it.

A model is one or more parts, one per group of leads, as in the notebooks (D-55):

- consumption: one part that learns the consumption over the home's mean of the last 7 days (``scale``);
- PV: one part per group of leads, each learning the difference from the starting point (anchor) that erred
  least on its training rows; night intervals are forecast as zero;
- heat pump: as PV, in two stages: the probability of running and the power when it runs (HOUSE-95).

Each training produces a new version in the registry (the ``models`` table plus one JSON file in /data/models
that holds every part). A version becomes champion only if it beats both the baseline rule and the current
champion on the same validation days; otherwise it is kept as retired, and the champion stays. A version that
comes from the study on a PC enters as challenger (HOUSE-93). If MLFLOW_TRACKING_URI is set (development),
every training is also logged to MLflow, as in the study.
"""

import base64
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
import xgboost as xgb

from housemind.common.times import floor, utc_text
from housemind.forecaster.baseline import baseline_forecast
from housemind.forecaster.data import (
    KIND,
    Home,
    build_inputs,
    exceptional,
    kept_extras,
    observations,
    presence_periods,
    since_change,
    weather_table,
)
from housemind.forecaster.features import (
    DRIFT_FEATURES,
    HORIZONS,
    HOUR,
    LEAD_GROUPS,
    LEVEL_FEATURE,
    NIGHT_LEVEL,
    SEASON_INPUTS,
    anchors,
    leads_of,
    matrix,
    present,
    signature,
    table,
)
from housemind.forecaster.metrics import QUANTILES, reference, scores

log = logging.getLogger(__name__)

MIN_DAYS = 28  # below four weeks only the baseline rule is used (D-43)
VALIDATION = timedelta(days=7)
ISSUE_EVERY = 3 * HOUR  # training issues: every third hour keeps a year of data small
HISTORY = timedelta(days=35)  # what a forecast reads back: 4 weeks of routine and a margin
# Fixed hyperparameters, those of the notebooks (QUICK_PARAMS, D-30); the study on a PC can replace them (D-54).
# The native API is used rather than the scikit-learn one, so the image does not need scikit-learn.
PARAMS = {
    "objective": "reg:quantileerror",
    "quantile_alpha": QUANTILES.tolist(),
    "tree_method": "hist",
    "learning_rate": 0.05,
    "max_depth": 8,
    "min_child_weight": 50,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
    "reg_lambda": 1.0,
    "seed": 0,
    "nthread": 2,  # a modest home server (RNF-03)
}
ROUNDS = 300
# The search space of the notebooks (section 12): what a PC may change, and within which bounds (D-54).
SEARCH_SPACE = {
    "learning_rate": (0.01, 0.2),
    "max_depth": (4, 12),
    "min_child_weight": (1, 500),
    "subsample": (0.5, 1.0),
    "colsample_bytree": (0.3, 1.0),
    "reg_lambda": (1e-3, 10.0),
    "rounds": (20, 1500),
}
INTEGER = {"max_depth", "rounds"}
ON_KW = 0.1  # heat pump: at or above this it counts as running
MIN_CLASS_ROWS = 50  # with fewer running or stopped rows, a group does not fit that stage
MIN_YEARS_FOR_SEASON = 2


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


@dataclass
class Spec:
    """How a model of one kind is built for one home: features, groups of leads, starting points, stages."""

    kind: str
    horizon: str
    features: list
    groups: list
    anchors: list = field(default_factory=list)
    scale: bool = False
    two_stage: bool = False
    daylight: bool = False

    @property
    def signature(self):
        return signature(self.kind, self.horizon, self.features)


def spec_for(quantity, horizon, sources):
    kind = KIND[quantity]
    features = present(kind, horizon, sources)
    leads = leads_of(kind, horizon)
    if kind == "consumption":
        return Spec(kind, horizon, features, [(1, leads)], scale=True)
    return Spec(
        kind,
        horizon,
        features,
        LEAD_GROUPS[horizon],
        anchors(kind, sources, horizon),
        two_stage=kind == "heat_pump",
        daylight=kind == "pv",
    )


def daytime(rows):
    """PV rows worth a model: the clear sky of the past days says the sun is up (notebooks). Where it is not
    known, the sun's height; without the home's position, the production of the past days at that time."""
    n = len(rows["lead"])
    clear_sun = rows.get("clear_sun_target", np.full(n, np.nan))
    elevation = rows.get("sun_elevation", np.full(n, np.nan))
    fallback = np.where(np.isfinite(elevation), elevation > 0, np.nan_to_num(rows["clear_pv_target"]) > 0.01)
    return np.where(np.isfinite(clear_sun), clear_sun > NIGHT_LEVEL, fallback)


def anchor_values(rows, anchor, names):
    """A missing starting point falls back on the others, then on zero."""
    values = np.array(rows[anchor], dtype=float)
    for other in names:
        if other != anchor:
            values = np.where(np.isnan(values), rows[other], values)
    return np.nan_to_num(values)


def subset(rows, mask):
    return {c: v[mask] for c, v in rows.items()}


def booster_params(params, stage="power"):
    params = dict(params)
    if stage == "on":  # a logistic row weighs at most 0.25, against 1 for a quantile row
        params.pop("quantile_alpha", None)
        return {**params, "objective": "binary:logistic", "min_child_weight": params["min_child_weight"] / 10}
    return params


def train_booster(x, label, params, rounds, stage="power", valid=None, early_stopping=None):
    matrix_ = xgb.DMatrix(x, label=label)
    if valid is None or early_stopping is None:
        return xgb.train(booster_params(params, stage), matrix_, num_boost_round=int(rounds))
    return xgb.train(
        booster_params(params, stage),
        matrix_,
        num_boost_round=int(rounds),
        evals=[(xgb.DMatrix(valid[0], label=valid[1]), "valid")],
        early_stopping_rounds=early_stopping,
        verbose_eval=False,
    )


def stopped_at(model):
    best = getattr(model, "best_iteration", None)
    return int(best) + 1 if best is not None else None


def usable_inputs(spec, rows, step):
    """Month and day of the year enter only with two years of training rows, as in the notebooks."""
    if not len(rows["target"]):
        return spec.features
    years = (rows["target"].max() - rows["target"].min()) * step / timedelta(days=365.25)
    return spec.features if years >= MIN_YEARS_FOR_SEASON else [c for c in spec.features if c not in SEASON_INPUTS]


def fit_parts(rows, spec, params=None, rounds=None, step=HOUR, valid=None, early_stopping=None, trees=None):
    """One model per group of leads; ``valid`` stops each early, ``trees`` gives the trees found that way."""
    params, rounds = params or PARAMS, rounds or ROUNDS
    if spec.daylight:
        rows = subset(rows, daytime(rows))
        valid = None if valid is None else subset(valid, daytime(valid))
    features = usable_inputs(spec, rows, step)
    parts = []
    for index, (first, last) in enumerate(spec.groups):
        group = subset(rows, (rows["lead"] >= first) & (rows["lead"] <= last))
        checked = None if valid is None else subset(valid, (valid["lead"] >= first) & (valid["lead"] <= last))
        wanted = trees[index] if trees else {}
        part = {"first": first, "last": last, "features": features, "anchor": None, "off_level": None}
        part |= {"model": None, "on_model": None, "trees": {}}
        if not len(group["y"]):
            parts.append(part)
            continue
        power_rows, power_checked = group, checked
        if spec.two_stage:
            is_on = group["y"] >= ON_KW
            if int((~is_on).sum()) >= MIN_CLASS_ROWS:
                part["off_level"] = float(group["y"][~is_on].mean())
                if int(is_on.sum()) < MIN_CLASS_ROWS:  # nothing to learn yet: the group forecasts the off level
                    parts.append(part)
                    continue
                check = None
                if checked is not None and len(checked["y"]):
                    check = (matrix(checked, features), (checked["y"] >= ON_KW).astype(float))
                part["on_model"] = train_booster(
                    matrix(group, features),
                    is_on.astype(float),
                    params,
                    wanted.get("on") or rounds,
                    "on",
                    check,
                    early_stopping,
                )
                part["trees"]["on"] = stopped_at(part["on_model"])
                power_rows = subset(group, is_on)
                power_checked = None if checked is None else subset(checked, checked["y"] >= ON_KW)
        if spec.anchors:
            part["anchor"] = min(
                spec.anchors,
                key=lambda name: mean_error(power_rows, name),
            )
        check = None
        if power_checked is not None and len(power_checked["y"]):
            check = (matrix(power_checked, features), label_of(power_checked, spec, part["anchor"]))
        part["model"] = train_booster(
            matrix(power_rows, features),
            label_of(power_rows, spec, part["anchor"]),
            params,
            wanted.get("power") or rounds,
            "power",
            check,
            early_stopping,
        )
        part["trees"]["power"] = stopped_at(part["model"])
        parts.append(part)
    return parts


def mean_error(rows, anchor):
    """Mean absolute error of a starting point on the rows where it is known; infinite where it never is."""
    error = np.abs(rows["y"] - rows[anchor])
    return float(np.mean(error[np.isfinite(error)])) if np.isfinite(error).any() else np.inf


def label_of(rows, spec, anchor):
    if spec.scale:
        return rows["y_norm"]
    if anchor:
        return rows["y"] - anchor_values(rows, anchor, spec.anchors)
    return rows["y"]


def stage_predict(model, x):
    stop = stopped_at(model)
    data = xgb.DMatrix(x)
    return model.predict(data, iteration_range=(0, stop)) if stop else model.predict(data)


def mixture_quantiles(on_probability, on_quantiles, off_level):
    """Quantiles of "off with 1 - p, else the on distribution", interpolated between the three on quantiles."""
    result = np.empty_like(on_quantiles, dtype=float)
    p = np.maximum(on_probability, 1e-9)
    for k, level in enumerate(QUANTILES):
        inner = np.clip((level - (1 - p)) / p, QUANTILES[0], QUANTILES[-1])
        lower = on_quantiles[:, 0] + (on_quantiles[:, 1] - on_quantiles[:, 0]) * (inner - QUANTILES[0]) / (
            QUANTILES[1] - QUANTILES[0]
        )
        upper = on_quantiles[:, 1] + (on_quantiles[:, 2] - on_quantiles[:, 1]) * (inner - QUANTILES[1]) / (
            QUANTILES[2] - QUANTILES[1]
        )
        result[:, k] = np.where(p > 1 - level, np.where(inner <= QUANTILES[1], lower, upper), off_level)
    return result


# --- heat pump: the nearly-off hours, calibrated every day on the last 30 days (notebooks/heat_pump, 9b) -------------
CAL_DAYS, OFF_DAYS, MIN_CAL_ROWS, GUARD_DAYS = 30, 14, 500, 14
SHIFTS = np.linspace(-0.2, 0.2, 9)


def logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def log_loss(x, outcome, beta, prior):
    z = np.clip(x.dot(beta), -30, 30)
    return float(np.sum(np.logaddexp(0, z) - outcome * z) + 0.5 * np.sum((beta - prior) ** 2))


def platt(p, outcome):
    """Logistic regression of the outcome on logit(p), slightly pulled towards no change. Each Newton step is
    halved until the loss falls, so it cannot diverge; the slope stays positive."""
    x = np.column_stack([np.ones(len(p)), logit(p)])
    prior = np.array([0.0, 1.0])
    beta, loss = prior.copy(), log_loss(x, outcome, prior, prior)
    for _ in range(50):
        fitted = 1 / (1 + np.exp(-np.clip(x.dot(beta), -30, 30)))
        gradient = x.T.dot(fitted - outcome) + (beta - prior)
        hessian = (x * (fitted * (1 - fitted))[:, None]).T.dot(x) + np.eye(2)
        step, rate = np.linalg.solve(hessian, gradient), 1.0
        while rate > 1e-4 and log_loss(x, outcome, beta - rate * step, prior) > loss:
            rate /= 2
        if rate <= 1e-4:
            break
        beta = beta - rate * step
        loss = log_loss(x, outcome, beta, prior)
        if np.abs(rate * step).max() < 1e-6:
            break
    return np.clip(beta, [-5.0, 0.2], [5.0, 5.0])


def apply_platt(p, beta):
    return 1 / (1 + np.exp(-np.clip(beta[0] + beta[1] * logit(p), -30, 30)))


def calibration(model, rows, recent_off, guard_from):
    """Per group of leads: Platt coefficients, the shift of the decision and the recent off level (D-60).

    ``rows`` are the forecasts of the last 30 days whose target has ended; ``recent_off`` is the mean of the
    nearly-off values of the last 14 days (None with too few); a group is calibrated only if that did better
    than the plain forecast on those days, and also on the days from ``guard_from`` (the guard of the notebook).
    """
    plain_model = {**model, "calibration": None}
    q, extra = predict_parts(plain_model, rows, details=True)
    found = {}
    for part in model["parts"]:
        if part["on_model"] is None:
            continue
        past = (rows["lead"] >= part["first"]) & (rows["lead"] <= part["last"]) & np.isfinite(extra["p_on"])
        outcome = (rows["y"][past] >= ON_KW).astype(float)
        if past.sum() < MIN_CAL_ROWS or outcome.min() == outcome.max():
            continue
        p, on_q, y = extra["p_on"][past], extra["on"][past], rows["y"][past]
        off = recent_off if recent_off is not None else part["off_level"]
        beta = platt(p, outcome)
        calibrated = apply_platt(p, beta)
        errors = [np.abs(y - mixture_quantiles(np.clip(calibrated + s, 0, 1), on_q, off)[:, 1]).mean() for s in SHIFTS]
        plain = np.abs(y - q[past, 1]).mean()
        best = int(np.argmin(errors))
        if errors[best] >= plain:
            continue
        guard = rows["issue"][past] >= guard_from
        median = mixture_quantiles(np.clip(calibrated + SHIFTS[best], 0, 1), on_q, off)[:, 1]
        if guard.any() and np.abs(y - median)[guard].mean() >= np.abs(y - q[past, 1])[guard].mean():
            continue
        found[str(part["first"])] = {"beta": beta.tolist(), "shift": float(SHIFTS[best]), "off_level": float(off)}
    return found


def predict_parts(model, rows, details=False):
    """P10, P50, P90 in kW for every row (NaN where the model cannot forecast), never crossing, never negative.

    With ``details`` also the probability of running and the parts of the mixture, for the calibration of the
    heat pump.
    """
    spec = model["spec"]
    n = len(rows["lead"])
    q = np.full((n, 3), np.nan)
    extra = {"p_on": np.full(n, np.nan), "on": np.full((n, 3), np.nan), "off_level": np.full(n, np.nan)}
    day = daytime(rows) if spec.daylight else np.ones(n, dtype=bool)
    if spec.daylight:
        q[~day] = 0.0
    for part in model["parts"]:
        chosen = day & (rows["lead"] >= part["first"]) & (rows["lead"] <= part["last"])
        if not chosen.any():
            continue
        selected = subset(rows, chosen)
        if part["model"] is None:
            q[chosen] = part["off_level"] if part["off_level"] is not None else np.nan
            continue
        x = matrix(selected, part["features"])
        values = np.asarray(stage_predict(part["model"], x), dtype=float).reshape(len(x), 3)
        if spec.scale:
            values = values * selected["scale"][:, None]
        elif part["anchor"]:
            values = values + anchor_values(selected, part["anchor"], spec.anchors)[:, None]
        values = np.clip(np.sort(values, axis=1), 0, None)
        if part["on_model"] is not None:
            p = np.asarray(stage_predict(part["on_model"], x), dtype=float)
            extra["p_on"][chosen], extra["on"][chosen], extra["off_level"][chosen] = p, values, part["off_level"]
            fix = (model.get("calibration") or {}).get(str(part["first"]))
            if fix:  # the calibrated probability, the recent off level, and the shifted decision for the median
                calibrated = apply_platt(p, np.array(fix["beta"]))
                on = values
                values = np.sort(mixture_quantiles(calibrated, on, fix["off_level"]), axis=1)
                median = mixture_quantiles(np.clip(calibrated + fix["shift"], 0, 1), on, fix["off_level"])[:, 1]
                values[:, 1] = np.clip(median, values[:, 0], values[:, 2])
            else:
                values = np.sort(mixture_quantiles(p, values, part["off_level"]), axis=1)
        q[chosen] = values
    q = apply_band(model.get("band"), rows, q, spec)
    return (q, extra) if details else q


def apply_band(band, rows, q, spec):
    """Move P10 and P90 by the calibration learned in the study, per lead and local hour (notebooks, section 9)."""
    if not band:
        return q
    q = q.copy()
    keys = [
        f"{int(lead)}:{int(hour) % 24}" for lead, hour in zip(rows["lead"], np.nan_to_num(rows["hour"]), strict=True)
    ]
    below = np.array([band.get(k, (0.0, 0.0))[0] for k in keys])
    above = np.array([band.get(k, (0.0, 0.0))[1] for k in keys])
    unit = rows["scale"] if spec.scale else np.ones(len(keys))
    q[:, 0] = np.minimum(np.clip(q[:, 0] - below * unit, 0, None), q[:, 1])
    q[:, 2] = np.maximum(q[:, 2] + above * unit, q[:, 1])
    return q


def calibrated_band(rows, q, spec, level=0.9):
    """Shifts of P10 and P90 so that about 10 % of the values fall below and 10 % above, per lead and local hour."""
    unit = rows["scale"] if spec.scale else np.ones(len(rows["y"]))
    below = (q[:, 0] - rows["y"]) / unit
    above = (rows["y"] - q[:, 2]) / unit
    keys = [
        f"{int(lead)}:{int(hour) % 24}" for lead, hour in zip(rows["lead"], np.nan_to_num(rows["hour"]), strict=True)
    ]
    groups = {}
    for key, b, a in zip(keys, below, above, strict=True):
        if np.isfinite(b) and np.isfinite(a):
            groups.setdefault(key, []).append((b, a))
    return {
        key: tuple(float(v) for v in np.quantile(np.array(values), level, axis=0)) for key, values in groups.items()
    }


# --- model files: every part in one JSON file -------------------------------------------------------------------------


def to_json(model):
    """The model as a JSON-ready dict: the boosters as XGBoost's own JSON, base64."""

    def raw(booster):
        return None if booster is None else base64.b64encode(booster.save_raw("json")).decode()

    spec = model["spec"]
    return {
        "kind": spec.kind,
        "horizon": spec.horizon,
        "signature": spec.signature,
        "groups": spec.groups,
        "anchors": spec.anchors,
        "scale": spec.scale,
        "two_stage": spec.two_stage,
        "daylight": spec.daylight,
        "band": model.get("band"),
        "parts": [
            {
                **{k: part[k] for k in ("first", "last", "features", "anchor", "off_level")},
                "model": raw(part["model"]),
                "on_model": raw(part["on_model"]),
            }
            for part in model["parts"]
        ],
    }


def from_json(data):
    def booster(encoded):
        if encoded is None:
            return None
        found = xgb.Booster()
        found.load_model(bytearray(base64.b64decode(encoded)))
        return found

    names = data["signature"]["names"]
    spec = Spec(
        data["kind"],
        data["horizon"],
        names,
        [tuple(g) for g in data["groups"]],
        list(data["anchors"]),
        bool(data["scale"]),
        bool(data["two_stage"]),
        bool(data["daylight"]),
    )
    parts = []
    for part in data["parts"]:
        if not set(part["features"]) <= set(names) or (part["anchor"] and part["anchor"] not in spec.anchors):
            raise ValueError("a part reads inputs the model does not declare")
        parts.append({**part, "model": booster(part["model"]), "on_model": booster(part["on_model"])})
    return {"spec": spec, "parts": parts, "band": data.get("band")}


def save(model, path):
    with open(path, "w") as f:
        json.dump(to_json(model), f)


def load(path):
    with open(path) as f:
        return from_json(json.load(f))


# --- the registry -------------------------------------------------------------------------------------------------------


def champion(db, quantity, horizon="24h"):
    return db.execute(
        "SELECT * FROM models WHERE quantity = ? AND horizon = ? AND status = 'champion' ORDER BY version DESC LIMIT 1",
        (quantity, horizon),
    ).fetchone()


def usable(row, expected):
    """True for a version trained with the inputs the code computes now for this home (HOUSE-82, D-55)."""
    return row is not None and row["features"] is not None and json.loads(row["features"]) == expected.signature


def ever_trained(db, quantity, expected):
    """True once a version has been trained with today's inputs, champion or not."""
    found = db.execute(
        "SELECT 1 FROM models WHERE quantity = ? AND horizon = ? AND features = ? LIMIT 1",
        (quantity, expected.horizon, json.dumps(expected.signature)),
    ).fetchone()
    return found is not None


def reset(db, quantity):
    """Back to the baseline rule for ``quantity``, every horizon: its models were trained on another home."""
    with db:
        return db.execute(
            "UPDATE models SET status = 'retired', active = 0 WHERE quantity = ? AND status IN ('champion', 'challenger')",
            (quantity,),
        ).rowcount


def promote(db, model_id, now=None):
    row = db.execute("SELECT quantity, horizon FROM models WHERE id = ?", (model_id,)).fetchone()
    when = utc_text(now or datetime.now(UTC))  # when it entered service, for the replay (HOUSE-168)
    with db:
        db.execute(
            "UPDATE models SET status = 'retired', active = 0 WHERE quantity = ? AND horizon = ? AND status = 'champion'",
            (row["quantity"], row["horizon"]),
        )
        db.execute("UPDATE models SET status = 'champion', active = 1, promoted_at = ? WHERE id = ?", (when, model_id))


def rollback(db, quantity, horizon="24h"):
    """Put back the previous champion; return its version, or None if there is none (baseline only)."""
    current = champion(db, quantity, horizon)
    if current is None:
        return None
    previous = db.execute(
        "SELECT id, version FROM models WHERE quantity = ? AND horizon = ? AND status = 'retired' AND version < ?"
        " AND error IS NOT NULL ORDER BY version DESC LIMIT 1",
        (quantity, horizon, current["version"]),
    ).fetchone()
    with db:
        # clearing the error marks a rolled-back version, so it is never chosen again by a later rollback
        db.execute("UPDATE models SET status = 'retired', active = 0, error = NULL WHERE id = ?", (current["id"],))
        if previous is not None:
            db.execute("UPDATE models SET status = 'champion', active = 1 WHERE id = ?", (previous["id"],))
    return previous["version"] if previous else None


def issues_between(start, end, every=ISSUE_EVERY):
    issues, t = [], floor(start, every)
    while t < end:
        issues.append(t)
        t += every
    return issues


def home_inputs(db, quantity, home, start, end, horizon="24h", extra=None):
    """Inputs of ``quantity`` on [start, end): its observations, the weather and what else the home sends."""
    step = timedelta(hours=1) / HORIZONS[horizon]
    series = {"target": observations(db, quantity, step)}
    series |= {role: observations(db, role, step) for role in home.indoor}
    series |= {name: observations(db, name, step) for name in kept_extras(db, quantity, home, horizon)}
    series |= extra or {}
    leads = 24 * HORIZONS[horizon]
    presence = presence_periods(db) if home.presence else None
    weather = weather_table(db) if home.weather else None  # HOUSE-157
    return build_inputs(home, series, weather, start, end, step, leads, exceptional(db, quantity), presence)


def training_data(db, quantity, home, now, horizon="24h", since=None):
    """Training and validation tables, the same on the server and on a PC; None if the data are too few."""
    obs = observations(db, quantity, timedelta(hours=1) / HORIZONS[horizon])
    seen = sorted(t for t, v in obs.items() if v is not None and t + HOUR <= now)
    change = since_change(db, quantity)  # after a change in the home only the new home is learned (D-61)
    since = max(d for d in (since, change) if d is not None) if since or change else None
    if since is not None:
        seen = [t for t in seen if t >= since]
    if not seen or seen[-1] - seen[0] < timedelta(days=MIN_DAYS):
        return None
    inputs = home_inputs(db, quantity, home, floor(seen[0], HOUR), floor(now, HOUR) + 25 * HOUR, horizon)
    return split(inputs, quantity, horizon, now)


def split(inputs, quantity, horizon, now):
    spec = spec_for(quantity, horizon, inputs.sources())
    end = floor(now, HOUR)
    cut = end - VALIDATION - 24 * HOUR
    every = (ISSUE_EVERY if horizon == "24h" else HOUR) // inputs.step  # 2 hours: a forecast every hour
    first = int(timedelta(days=7) / inputs.step)  # a week of history for the routine
    issues = np.arange(first, inputs.position(end - 24 * HOUR), every)
    rows = table(spec.kind, horizon, inputs, issues)
    cut_position = inputs.position(cut)
    length = HORIZONS[horizon] if spec.kind == "consumption" else 1  # intervals in one target
    train_rows = subset(rows, rows["target"] + length <= cut_position)
    valid_rows = subset(rows, rows["issue"] >= cut_position)
    if len(train_rows["y"]) < 200 or len(valid_rows["y"]) < 24:
        return None
    return spec, inputs, train_rows, valid_rows


def baseline_grid(inputs, rows, spec, days=14, min_values=3):
    """The baseline rule on any grid: the same time of the last two weeks, read only if ended by the issue."""
    day = int(timedelta(days=1) / inputs.step)
    length = HORIZONS[spec.horizon] if spec.kind == "consumption" else 1
    y = inputs.series["target"]
    found = []
    for d in range(1, days + 1):
        start = rows["target"] - d * day
        values = np.stack(
            [np.where(start + k >= 0, y[np.clip(start + k, 0, len(y) - 1)], np.nan) for k in range(length)]
        )
        ended = start + length <= rows["issue"]
        found.append(np.where(ended, values.mean(axis=0), np.nan))
    found = np.stack(found)
    enough = np.isfinite(found).sum(axis=0) >= min_values
    with np.errstate(invalid="ignore"):
        q = np.nanpercentile(np.where(enough, found, 0.0), [10, 50, 90], axis=0).T
    q[~enough] = np.nan
    return q


def baseline_on(inputs, rows, tz):
    """Baseline P10-P90 for the same rows as the model, NaN where the rule has too little history."""
    obs = {inputs.time(k): (None if np.isnan(v) else float(v)) for k, v in enumerate(inputs.series["target"])}
    found = {}
    q = np.full((len(rows["issue"]), 3), np.nan)
    for k, (issue, target) in enumerate(zip(rows["issue"], rows["target"], strict=True)):
        if issue not in found:
            found[issue] = {t: v for t, *v in baseline_forecast(obs, inputs.time(issue), tz)}
        value = found[issue].get(inputs.time(target))
        if value is not None:
            q[k] = value
    return q


def latest_received(db, quantity):
    """Hyperparameters most recently sent by a PC of the home for ``quantity``, or None."""
    row = db.execute(
        "SELECT params FROM hyperparameters WHERE quantity = ? ORDER BY id DESC LIMIT 1", (quantity,)
    ).fetchone()
    return clean_params(json.loads(row["params"])) if row else None


def references(spec, rows):
    names = [n for n in [*DRIFT_FEATURES[spec.kind], LEVEL_FEATURE[spec.kind]] if n in rows]
    return {name: reference(rows[name]) for name in dict.fromkeys(names)}


def next_version(db, quantity, horizon):
    found = db.execute(
        "SELECT MAX(version) FROM models WHERE quantity = ? AND horizon = ?", (quantity, horizon)
    ).fetchone()[0]
    return (found or 0) + 1


def register(db, quantity, model, model_dir, now, scored, status, params_from, ref):
    """Store a version: its file and its row in the registry; return (row id, version, file)."""
    spec = model["spec"]
    version = next_version(db, quantity, spec.horizon)
    os.makedirs(model_dir, exist_ok=True)
    path = os.path.join(model_dir, f"{quantity}-{spec.horizon}-v{version}.json")
    save(model, path)
    with db:
        model_id = db.execute(
            "INSERT INTO models (quantity, horizon, version, trained_at, error, baseline_error, coverage, reference,"
            " file, status, params_from, features) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                quantity,
                spec.horizon,
                version,
                utc_text(now),
                scored["model"]["pinball"],
                scored["baseline"]["pinball"],
                scored["model"]["coverage"],
                json.dumps(ref),
                path,
                status,
                params_from,
                json.dumps(spec.signature),
            ),
        ).lastrowid
    return model_id, version, path


def train(
    db, quantity, home, now, model_dir, horizon="24h", since=None, params=None, rounds=None, band=None, trees=None
):
    """Train a new version if there is enough data; return (model id or None, a short report).

    The fixed hyperparameters and, if a PC of the home sent some, its own are both tried; the version keeps
    the ones that score better on the validation days (D-54). ``since`` limits the history (D-58).
    """
    home = Home.of(home)
    data = training_data(db, quantity, home, now, horizon, since)
    if data is None:
        return None, "not enough data yet"
    spec, inputs, train_rows, valid_rows = data
    q_base = baseline_on(inputs, valid_rows, home.tz) if horizon == "24h" else baseline_grid(inputs, valid_rows, spec)
    keep = np.isfinite(q_base[:, 1])
    candidates = [("study" if params else "fixed", params or PARAMS, rounds or ROUNDS)]
    received = latest_received(db, quantity) if params is None else None
    if received is not None:
        candidates.append(("home PC", *received))
    tried = []
    for source, candidate_params, candidate_rounds in candidates:
        found = trees if source == "study" and trees and len(trees) == len(spec.groups) else None
        parts = fit_parts(train_rows, spec, candidate_params, candidate_rounds, inputs.step, trees=found)
        model = {"spec": spec, "parts": parts, "band": band}
        q = predict_parts(model, valid_rows)
        ok = keep & np.isfinite(q[:, 1])
        tried.append((scores(valid_rows["y"][ok], q[ok]), source, model, ok))
    model_scores, params_from, model, ok = min(tried, key=lambda t: t[0]["pinball"])
    base_scores = scores(valid_rows["y"][ok], q_base[ok])

    current = champion(db, quantity, horizon)
    current_pinball = None
    if usable(current, spec):
        q_current = predict_parts(load(current["file"]), valid_rows)
        current_pinball = scores(valid_rows["y"][ok], q_current[ok])["pinball"]
    better = model_scores["pinball"] < base_scores["pinball"] and (
        current_pinball is None or model_scores["pinball"] < current_pinball
    )
    scored = {"model": model_scores, "baseline": base_scores}
    ref = references(spec, train_rows)
    model_id, version, path = register(db, quantity, model, model_dir, now, scored, "retired", params_from, ref)
    if better:
        promote(db, model_id, now)
    log_to_mlflow(quantity, version, model_scores, base_scores, path)
    report = (
        f"{quantity} v{version}: pinball {model_scores['pinball']:.3f} vs baseline {base_scores['pinball']:.3f}"
        f", coverage {model_scores['coverage']:.2f}, hyperparameters {params_from},"
        f" {'champion' if better else 'kept aside'}"
    )
    return model_id, report


def forecast_rows(db, quantity, home, issue, horizon="24h"):
    """Inputs and feature table of one issue time, with the history a forecast reads."""
    home = Home.of(home)
    inputs = home_inputs(db, quantity, home, issue - HISTORY, issue + 25 * HOUR, horizon)
    spec = spec_for(quantity, horizon, inputs.sources())
    rows = table(spec.kind, horizon, inputs, np.array([inputs.position(issue)]), training=False)
    return spec, inputs, rows


def model_forecast(db, quantity, issue, home, horizon="24h", row=None):
    """[(start, p10, p50, p90)] from a version (the champion by default), or [] if it cannot forecast now."""
    row = row or champion(db, quantity, horizon)
    spec, inputs, rows = forecast_rows(db, quantity, home, issue, horizon)
    if not usable(row, spec):
        return []
    model = load(row["file"])
    found = db.execute("SELECT data FROM calibrations WHERE model_id = ? ORDER BY day DESC LIMIT 1", (row["id"],))
    calibrated = found.fetchone()
    if calibrated is not None:
        model["calibration"] = json.loads(calibrated["data"])
    q = predict_parts(model, rows)
    if np.isnan(q).any():  # the inputs it needs are missing (a gap in the last days): the rule forecasts instead
        return []
    starts = [inputs.time(t) for t in rows["target"]]
    return [(t, *map(float, values)) for t, values in zip(starts, q, strict=True)]


def calibrate(db, quantity, home, now, horizon="24h"):
    """Today's calibration of the heat pump champion from its last 30 days, stored with the day (D-60)."""
    row = champion(db, quantity, horizon)
    home = Home.of(home)
    end = floor(now, HOUR)
    inputs = home_inputs(db, quantity, home, end - timedelta(days=CAL_DAYS) - HISTORY, end + 25 * HOUR, horizon)
    spec = spec_for(quantity, horizon, inputs.sources())
    if not usable(row, spec) or not spec.two_stage:
        return None
    issues = np.arange(inputs.position(end - timedelta(days=CAL_DAYS)), inputs.position(end), int(HOUR / inputs.step))
    rows = table(spec.kind, horizon, inputs, issues)
    rows = subset(rows, rows["target"] + 1 <= inputs.position(end))
    y = inputs.series["target"][inputs.position(end - timedelta(days=OFF_DAYS)) : inputs.position(end)]
    off = y[np.isfinite(y) & (y < ON_KW)]
    recent_off = float(off.mean()) if len(off) >= int(timedelta(days=1) / inputs.step) else None
    found = calibration(load(row["file"]), rows, recent_off, inputs.position(end - timedelta(days=GUARD_DAYS)))
    with db:
        db.execute(
            "INSERT OR REPLACE INTO calibrations (model_id, day, data) VALUES (?, ?, ?)",
            (row["id"], utc_text(floor(now, timedelta(days=1))), json.dumps(found)),
        )
    return found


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
