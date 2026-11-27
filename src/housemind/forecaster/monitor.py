"""Watching the forecasts after deployment (D-13, D-43).

Every hour both the baseline rule and the champion model forecast, and both are stored: the model runs in
shadow next to the rule. Each night the forecasts of the day before are scored against what happened.

- The model is used only after at least three scored days in which, together, it beat the rule.
- Concept drift: if the model is worse than the rule three days in a row, the rule takes over again and a
  new training is due.
- Data drift: the population stability index of the main inputs over the last week against the training
  data; above 0.25 a new training is due.
- Without drift the model is retrained every week.
"""

import json
from datetime import datetime, timedelta

import numpy as np

from housemind.common.times import floor, utc_text
from housemind.forecaster.data import KIND, Home, observations
from housemind.forecaster.features import DRIFT_FEATURES, HOUR, LEVEL_FEATURE, table
from housemind.forecaster.metrics import psi, scores
from housemind.forecaster.model import champion, home_inputs, promote, spec_for, usable

SHADOW_DAYS = 3
WORSE_DAYS = 3
PSI_LIMIT = 0.25
# The typical level (median of the last day's value) moving by this factor in a week is checked by a person
# before training: a new electric car, a home left empty, or data someone altered (D-51). PSI alone would
# ask too often: on a feature that varies little in training even a normal change gives a high value.
SUSPICIOUS_RATIO = 2.5
ASK_AGAIN_AFTER = timedelta(days=7)
RETRAIN_EVERY = timedelta(days=7)
BASELINE = "baseline"


def model_source(row):
    return f"model-v{row['version']}"


def store_forecast(db, quantity, issue, source, steps, horizon="24h"):
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO forecasts (issued_at, valid_at, quantity, horizon, p10, p50, p90, source)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (utc_text(issue), utc_text(t), quantity, horizon, p10, p50, p90, f"{quantity}:{source}")
                for t, p10, p50, p90 in steps
            ],
        )


def evaluate_day(db, quantity, day_start):
    """Score every source that forecast the 24 hours from ``day_start`` (UTC); return {source: scores}."""
    obs = observations(db, quantity)
    rows = db.execute(
        "SELECT valid_at, p10, p50, p90, source FROM forecasts WHERE quantity = ? AND horizon = '24h'"
        " AND valid_at >= ? AND valid_at < ?",
        (quantity, utc_text(day_start), utc_text(day_start + timedelta(days=1))),
    ).fetchall()
    by_source = {}
    for r in rows:
        actual = obs.get(datetime.fromisoformat(r["valid_at"]))
        if actual is not None:
            by_source.setdefault(r["source"].split(":", 1)[1], []).append((actual, r["p10"], r["p50"], r["p90"]))
    results = {}
    with db:
        for source, values in by_source.items():
            values = np.array(values)
            result = scores(values[:, 0], values[:, 1:])
            db.execute(
                "INSERT OR REPLACE INTO evaluations (day, quantity, source, pinball, mae, coverage, n)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    utc_text(day_start),
                    quantity,
                    source,
                    result["pinball"],
                    result["mae"],
                    result["coverage"],
                    len(values),
                ),
            )
            results[source] = result
    return results


def paired_days(db, quantity, source, days, against=BASELINE):
    """(pinball of ``source``, pinball of ``against``) of the last ``days`` days scored for both, newest first."""
    rows = db.execute(
        "SELECT m.pinball AS model, b.pinball AS baseline FROM evaluations m JOIN evaluations b"
        " ON m.day = b.day AND m.quantity = b.quantity AND b.source = ?"
        " WHERE m.quantity = ? AND m.source = ? ORDER BY m.day DESC LIMIT ?",
        (against, quantity, source, days),
    ).fetchall()
    return [(r["model"], r["baseline"]) for r in rows]


def challenger(db, quantity, horizon="24h"):
    return db.execute(
        "SELECT * FROM models WHERE quantity = ? AND horizon = ? AND status = 'challenger' ORDER BY version DESC LIMIT 1",
        (quantity, horizon),
    ).fetchone()


CHALLENGE_DAYS = 7


def judge_challenger(db, quantity, horizon="24h"):
    """A version from a study becomes champion once it beat the champion over the shadow days (D-49);
    after a week without doing so it is retired. Return "champion", "retired" or None (still in shadow)."""
    row = challenger(db, quantity, horizon)
    if row is None:
        return None
    current = champion(db, quantity, horizon)
    rival = model_source(current) if current is not None else BASELINE
    days = paired_days(db, quantity, model_source(row), CHALLENGE_DAYS, rival)
    if len(days) >= SHADOW_DAYS:
        mine, theirs = (sum(values) for values in zip(*days[:SHADOW_DAYS], strict=True))
        if mine < theirs:
            promote(db, row["id"])
            return "champion"
    if len(days) >= CHALLENGE_DAYS:
        with db:
            db.execute("UPDATE models SET status = 'retired' WHERE id = ?", (row["id"],))
        return "retired"
    return None


def active_source(db, quantity):
    """The source the planner gets: the champion after its shadow period, if it beats the rule (D-03)."""
    row = champion(db, quantity)
    if row is None:
        return BASELINE
    days = paired_days(db, quantity, model_source(row), 7)
    if len(days) < SHADOW_DAYS:
        return BASELINE
    model, baseline = (sum(values) for values in zip(*days, strict=True))
    if model >= baseline or worse_streak(days):
        return BASELINE
    return model_source(row)


def worse_streak(days):
    recent = days[:WORSE_DAYS]
    return len(recent) == WORSE_DAYS and all(m > b for m, b in recent)


def recent_rows(db, quantity, home, now):
    """Inputs of the last week, every six hours, issued on the hour as the forecasts are."""
    hour = floor(now, HOUR)
    inputs = home_inputs(db, quantity, Home.of(home), hour - timedelta(days=36), hour + 25 * HOUR)
    issues = np.array([inputs.position(hour - k * 6 * HOUR) for k in range(1, 29)])
    return table(KIND[quantity], "24h", inputs, issues, training=False)


def data_drift(db, quantity, home, now):
    """PSI of the drift features over the last week; stored, and returned as {feature: psi}."""
    row = champion(db, quantity)
    if row is None or not row["reference"]:
        return {}
    ref = json.loads(row["reference"])
    recent = recent_rows(db, quantity, home, now)
    found = {}
    for name in DRIFT_FEATURES[KIND[quantity]]:
        if name not in recent:
            continue
        value = psi(ref.get(name), recent[name])
        if value is not None:
            found[name] = value
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO drift (checked_at, quantity, feature, psi) VALUES (?, ?, ?, ?)",
            [(utc_text(now), quantity, name, value) for name, value in found.items()],
        )
    return found


def level_change(db, quantity, home, now):
    """Recent typical level over the one seen in training (1 = unchanged), or None if unknown."""
    row = champion(db, quantity)
    if row is None or not row["reference"]:
        return None
    name = LEVEL_FEATURE[KIND[quantity]]
    ref = json.loads(row["reference"]).get(name)
    recent = recent_rows(db, quantity, home, now).get(name, np.array([]))
    recent = recent[~np.isnan(recent)]
    if ref is None or recent.size == 0:
        return None
    edges = ref["edges"]
    before, after = edges[len(edges) // 2], float(np.median(recent))
    if before <= 0.05 or after <= 0.05:  # near zero (solar at night, empty home): a ratio says nothing
        return None
    return after / before


def suspicious(ratio):
    return ratio is not None and (ratio > SUSPICIOUS_RATIO or ratio < 1 / SUSPICIOUS_RATIO)


def retraining_due(db, quantity, drift, now, sources=None):
    """Why a new training is due, or None. ``sources`` are the data the home has now (D-55)."""
    row = champion(db, quantity)
    if row is not None and sources is not None and not usable(row, spec_for(quantity, "24h", sources)):
        return "the model was trained with other inputs"
    if row is None:
        last = db.execute("SELECT MAX(trained_at) FROM models WHERE quantity = ?", (quantity,)).fetchone()[0]
        if last is None or now - datetime.fromisoformat(last) >= timedelta(days=1):
            return "no model yet"
        return None
    if worse_streak(paired_days(db, quantity, model_source(row), WORSE_DAYS)):
        return "model worse than the baseline rule for three days"
    drifted = [name for name, value in drift.items() if value > PSI_LIMIT]
    if drifted:
        return f"data drift on {', '.join(drifted)}"
    if now - datetime.fromisoformat(row["trained_at"]) >= RETRAIN_EVERY:
        return "weekly retraining"
    return None


def training_request(db, quantity, statuses):
    return db.execute(
        f"SELECT * FROM training_requests WHERE quantity = ? AND status IN ({','.join('?' * len(statuses))})"  # noqa: S608 - only "?" placeholders are joined; values are bound parameters
        " ORDER BY id DESC LIMIT 1",
        (quantity, *statuses),
    ).fetchone()


def ask_before_training(db, quantity, reason, now, kind="level", since=None):
    """Record a request for the administrator; return it if it is new, None if one is already open or recent."""
    if training_request(db, quantity, ["pending"]):
        return None
    rejected = training_request(db, quantity, ["rejected"])
    if rejected and now - datetime.fromisoformat(rejected["decided_at"]) < ASK_AGAIN_AFTER:
        return None
    with db:
        db.execute(
            "INSERT INTO training_requests (quantity, reason, created_at, kind, since) VALUES (?, ?, ?, ?, ?)",
            (quantity, reason, utc_text(now), kind, utc_text(since) if since else None),
        )
    return reason


# A change nobody declared (a new fridge, one more person, D-61): the error of the model stays high and some input
# drifted, night after night. One strange day comes back on its own and asks nothing.
CHANGE_NIGHTS = 5
ERROR_FACTOR = 1.5  # the daily error above its training error by this factor counts as high


def high_error_days(db, quantity, row):
    """Days scored for the champion, newest first, with True where its error was high."""
    rows = db.execute(
        "SELECT e.day, e.pinball, b.pinball AS baseline FROM evaluations e LEFT JOIN evaluations b"
        " ON b.day = e.day AND b.quantity = e.quantity AND b.source = ? WHERE e.quantity = ? AND e.source = ?"
        " ORDER BY e.day DESC LIMIT 60",
        (BASELINE, quantity, model_source(row)),
    ).fetchall()
    limit = ERROR_FACTOR * (row["error"] or 0)
    return [
        (r["day"], r["pinball"] > limit or (r["baseline"] is not None and r["pinball"] > r["baseline"])) for r in rows
    ]


def undeclared_change(db, quantity):
    """The day an undeclared change seems to have started, or None (D-61).

    Due when, on each of the last nights, the daily error of the champion was high and some input drifted;
    the day given is the first of the run of high-error days that leads to today.
    """
    row = champion(db, quantity)
    if row is None or not row["error"]:
        return None
    days = high_error_days(db, quantity, row)
    if len(days) < CHANGE_NIGHTS or not all(high for _, high in days[:CHANGE_NIGHTS]):
        return None
    checks = db.execute(
        "SELECT checked_at, MAX(psi) AS worst FROM drift WHERE quantity = ? GROUP BY checked_at"
        " ORDER BY checked_at DESC LIMIT ?",
        (quantity, CHANGE_NIGHTS),
    ).fetchall()
    if len(checks) < CHANGE_NIGHTS or not all(r["worst"] > PSI_LIMIT for r in checks):
        return None
    start = days[0][0]
    for day, high in days:
        if not high:
            break
        start = day
    return datetime.fromisoformat(start)


def decide(db, quantity, approve, now, kind=None):
    """The administrator's answer to the open request (of ``kind``, if given); the request, or None."""
    row = training_request(db, quantity, ["pending"])
    if row is None or (kind is not None and row["kind"] != kind):
        return None
    with db:
        db.execute(
            "UPDATE training_requests SET status = ?, decided_at = ? WHERE id = ?",
            ("approved" if approve else "rejected", utc_text(now), row["id"]),
        )
    return row
