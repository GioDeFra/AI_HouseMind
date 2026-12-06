"""Studies on a paired PC: when one is due, and what the forecaster does with what it sends (HOUSE-93, D-54, D-59).

The home server is always modest: it forecasts, retrains every week with the hyperparameters and the window of
the last study, and measures the drift. The study of the notebooks runs on a PC of the home, which asks every
night whether one is due. A study is due:

- the first time, once four weeks of data exist;
- when the data have doubled since the last study;
- every three months;
- when the drift lasts: on most of the last week's nightly checks some input drifted;
- after a change in the home, once four weeks follow it (D-61);
- when a source of data appeared or disappeared: the inputs of the home are no longer those of the champion.

What a study sends enters as challenger (D-49): it forecasts in shadow and becomes champion only after it beat
the champion (or, without one, the baseline rule) over the shadow days. Without a PC nothing is due for long:
the home keeps the baseline rule or the current model, and the control page says so.
"""

import json
from datetime import datetime, timedelta

import numpy as np

from housemind.common.times import utc_text
from housemind.forecaster.data import Home
from housemind.forecaster.model import MIN_DAYS, champion, from_json, promote, register, spec_for, usable

STUDY_EVERY = timedelta(days=90)
DRIFT_DAYS, DRIFT_OF = 5, 7  # drift on 5 of the last 7 nightly checks
PSI_LIMIT = 0.25
WAIT_FOR_PC = timedelta(days=14)  # a study due for longer: the control page says no PC is studying


def data_days(db, quantity):
    row = db.execute(
        "SELECT MIN(start), MAX(start) FROM observations WHERE quantity = ? AND kw IS NOT NULL", (quantity,)
    ).fetchone()
    if row[0] is None:
        return 0.0
    return (datetime.fromisoformat(row[1]) - datetime.fromisoformat(row[0])) / timedelta(days=1)


def last_study(db, quantity, horizon="24h", statuses=("done",)):
    marks = ",".join("?" * len(statuses))
    return db.execute(
        f"SELECT * FROM studies WHERE quantity = ? AND horizon = ? AND status IN ({marks})"  # noqa: S608 - only "?" placeholders are joined
        " ORDER BY id DESC LIMIT 1",
        (quantity, horizon, *statuses),
    ).fetchone()


def lasting_drift(db, quantity):
    """True when some input drifted on most of the last week's nightly checks."""
    checks = db.execute(
        "SELECT checked_at, MAX(psi) AS worst FROM drift WHERE quantity = ? GROUP BY checked_at"
        " ORDER BY checked_at DESC LIMIT ?",
        (quantity, DRIFT_OF),
    ).fetchall()
    return sum(r["worst"] > PSI_LIMIT for r in checks) >= DRIFT_DAYS


def due_reason(db, quantity, now, horizon="24h", since_change=None, expected=None):
    """Why a study is due for ``quantity``, or None. ``expected`` is the model the home's data allow now."""
    days = data_days(db, quantity)
    if days < MIN_DAYS:
        return None
    if since_change is not None and now - since_change < timedelta(days=MIN_DAYS):
        return None  # after a change, too few days yet to study the new home
    last = last_study(db, quantity, horizon)
    if last is None:
        return "first study"
    if since_change is not None and datetime.fromisoformat(last["requested_at"]) < since_change:
        return "change in the home"
    if last["data_days"] and days >= 2 * last["data_days"]:
        return "the data have doubled"
    if now - datetime.fromisoformat(last["finished_at"] or last["requested_at"]) >= STUDY_EVERY:
        return "three months since the last study"
    if lasting_drift(db, quantity):
        return "the drift lasts"
    current = champion(db, quantity, horizon)
    if expected is not None and current is not None and not usable(current, expected):
        return "a source of data appeared or disappeared"
    return None


def request(db, quantity, reason, now, horizon="24h"):
    """Mark a study as due; return its id, or None if one is already waiting."""
    if last_study(db, quantity, horizon, ("due",)) is not None:
        return None
    with db:
        return db.execute(
            "INSERT INTO studies (quantity, horizon, reason, requested_at, data_days) VALUES (?, ?, ?, ?, ?)",
            (quantity, horizon, reason, utc_text(now), data_days(db, quantity)),
        ).lastrowid


def due(db):
    return [
        dict(r)
        for r in db.execute("SELECT id, quantity, horizon, reason, requested_at FROM studies WHERE status = 'due'")
    ]


def waiting_for_pc(db, now):
    """Studies due for so long that no PC seems to be working on them."""
    return [
        dict(r)
        for r in db.execute(
            "SELECT * FROM studies WHERE status = 'due' AND requested_at < ?", (utc_text(now - WAIT_FOR_PC),)
        )
    ]


def checked_reference(reference, names):
    """The drift reference a PC sends: only known features, with finite bin edges and shares."""
    found = {}
    for name in names:
        ref = (reference or {}).get(name)
        if ref is None:
            continue
        edges = np.asarray(ref["edges"], dtype=float)
        expected = np.asarray(ref["expected"], dtype=float)
        if len(edges) != len(expected) + 1 or not np.isfinite(edges).all() or not np.isfinite(expected).all():
            raise ValueError(f"reference of {name} is not valid")
        found[name] = {"edges": edges.tolist(), "expected": expected.tolist()}
    return found


def accept(db, body, home, model_dir, now, extra=()):
    """Store what a study sent as a challenger; return the model id. Raise ValueError if it does not fit."""
    from housemind.forecaster.features import DRIFT_FEATURES, LEVEL_FEATURE

    study = db.execute("SELECT * FROM studies WHERE id = ?", (int(body["id"]),)).fetchone()
    if study is None or study["status"] != "due":
        raise ValueError("no such study is waiting")
    model = from_json(body["model"])
    spec = model["spec"]
    if (spec.kind, spec.horizon) != (spec_for(study["quantity"], study["horizon"], ()).kind, study["horizon"]):
        raise ValueError("the model is for another quantity")
    report = body.get("report") or {}
    if not extra:  # the extra sensors the study kept, if the home still has them (HOUSE-109)
        kept = (report.get("extras") or {}).get("kept") or []
        extra = tuple(f"extra:{name}" for name in kept if name in Home.of(home).extras)
    expected = spec_for(study["quantity"], study["horizon"], Home.of(home).sources(extra))
    if spec.signature != expected.signature:
        raise ValueError("the model reads other inputs than this home has")
    cv = report.get("cv") or {}
    scored = {
        "model": {"pinball": float(cv["model"]["pinball"]), "coverage": float(report["coverage"]["calibrated"] or 0)},
        "baseline": {"pinball": float((cv.get("baseline") or cv["model"])["pinball"])},
    }
    names = [*DRIFT_FEATURES[spec.kind], LEVEL_FEATURE[spec.kind]]
    ref = checked_reference(body.get("reference"), names)
    model_id, _, _ = register(db, study["quantity"], model, model_dir, now, scored, "challenger", "study", ref)
    settings = body.get("settings") or {}
    with db:
        db.execute(
            "UPDATE studies SET status = 'done', finished_at = ?, settings = ?, report = ?, model_id = ? WHERE id = ?",
            (utc_text(now), json.dumps(settings), json.dumps(report), model_id, study["id"]),
        )
    current = champion(db, study["quantity"], study["horizon"])
    if not usable(current, expected):  # nothing to beat but the rule: the shadow days against it decide
        promote(db, model_id, now)
    return model_id


def settings_of(db, quantity, horizon="24h"):
    """Hyperparameters, trees and window of the last study, for the weekly retraining (D-58); None without."""
    last = last_study(db, quantity, horizon)
    return json.loads(last["settings"]) if last is not None and last["settings"] else None
