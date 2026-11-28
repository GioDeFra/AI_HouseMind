"""Is there an electric car? (D-44, HOUSE-115)

A car charging at home leaves a mark in the consumption: hours on end 3 to 7 kW above what the home usually draws
at that hour. When the last month holds such blocks on at least three days and the home file has no car, the
administrator is asked once; a "yes" proposes the car as a device in the setup, with the power the blocks showed,
and a "no" is not asked again for three months. Only the consumption is read: no device, no position.
"""

import json
from datetime import datetime, timedelta

import numpy as np

from housemind.common.times import utc_text
from housemind.forecaster.data import observations

HOUR = timedelta(hours=1)
DAYS = 30
LOW_KW, HIGH_KW = 3.0, 7.5  # above the usual consumption: a charger of 3.7-7.4 kW (16-32 A single phase)
MIN_HOURS = 2
MAX_HOURS = 10  # a car charges for hours, not for days: longer is a change in the home
MIN_DAYS = 3
ASK_AGAIN_AFTER = timedelta(days=90)


def charging_blocks(load, now, days=DAYS):
    """[(start, hours, mean kW above the usual)] of the blocks of the last ``days`` days.

    The usual consumption of an hour is the median of the same hour of the day over the two weeks before."""
    end = now - timedelta(minutes=now.minute, seconds=now.second, microseconds=now.microsecond)
    times = [end - (days + 14) * 24 * HOUR + k * HOUR for k in range((days + 14) * 24)]
    values = np.array([np.nan if (v := load.get(t)) is None else v for t in times], dtype=float)
    blocks, current = [], []
    for k in range(14 * 24, len(times)):
        same_hour = values[k - 14 * 24 : k : 24]
        usual = np.nanmedian(same_hour) if np.isfinite(same_hour).any() else np.nan
        extra = values[k] - usual
        if np.isfinite(extra) and LOW_KW <= extra <= HIGH_KW:
            current.append((times[k], extra))
            continue
        if MIN_HOURS <= len(current) <= MAX_HOURS:
            blocks.append((current[0][0], len(current), float(np.mean([e for _, e in current]))))
        current = []
    if MIN_HOURS <= len(current) <= MAX_HOURS:
        blocks.append((current[0][0], len(current), float(np.mean([e for _, e in current]))))
    return blocks


def pending(db, kind="ev"):
    row = db.execute("SELECT * FROM questions WHERE kind = ?", (kind,)).fetchone()
    return dict(row) if row else None


def check_ev(db, config, now, tz):
    """Ask whether there is a car, when the consumption says so; return the question asked now, or None."""
    if any(d.kind == "ev_charger" for d in config.devices):
        with db:
            db.execute("UPDATE questions SET status = 'done' WHERE kind = 'ev' AND status IN ('pending', 'yes')")
        return None
    asked = pending(db)
    if asked is not None and (
        asked["status"] in ("pending", "yes")
        or (asked["status"] == "no" and now - datetime.fromisoformat(asked["answered_at"]) < ASK_AGAIN_AFTER)
    ):
        return None
    blocks = charging_blocks(observations(db, "consumption"), now)
    days = {start.astimezone(tz).date() for start, _, _ in blocks}
    if len(days) < MIN_DAYS:
        return None
    kw = round(float(np.median([b[2] for b in blocks])), 1)
    energy = round(float(np.median([b[1] * b[2] for b in blocks])), 1)
    details = {"days": len(days), "blocks": len(blocks), "kw": kw, "kwh_per_charge": energy}
    with db:
        db.execute(
            "INSERT OR REPLACE INTO questions (kind, status, created_at, answered_at, details) VALUES ('ev', 'pending', ?, NULL, ?)",
            (utc_text(now), json.dumps(details)),
        )
    return details


def answer(db, kind, yes, now):
    if pending(db, kind) is None:
        raise ValueError(f"no question {kind!r} to answer")
    with db:
        db.execute(
            "UPDATE questions SET status = ?, answered_at = ? WHERE kind = ?",
            ("yes" if yes else "no", utc_text(now), kind),
        )
    return pending(db, kind)
