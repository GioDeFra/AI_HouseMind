"""Inputs of the hourly models: the next 24 hours, forecast at the start of an hour.

Only what is known at issue time enters a row (T3): the hours already ended and the weather forecasts
already issued. Hour and day of the week are read on the home's clock (D-18) and enter as sine and
cosine (T5).
"""

import math
from datetime import timedelta

import numpy as np

from housemind.forecaster.data import weather_known_at

HOUR = timedelta(hours=1)
LEADS = 24
# Raise the version whenever a feature changes meaning without changing name: models trained before stop
# being used and a new training is asked (HOUSE-82).
FEATURES_VERSION = 1
FEATURES = [
    "lead",
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "weekend",
    "lag_24",
    "lag_168",
    "mean_24",
    "irradiance",
    "temperature",
    "cloud_cover",
]
SIGNATURE = {"version": FEATURES_VERSION, "names": FEATURES}
# Features watched for data drift (D-13): the ones that carry the home's behaviour and the weather.
DRIFT_FEATURES = ["lag_24", "mean_24", "irradiance", "temperature"]


def known(obs, start, issue):
    """Value of the hour starting at ``start`` if it had ended by ``issue``, else None (T3)."""
    return obs.get(start) if start + HOUR <= issue else None


def nan(value):
    return math.nan if value is None else value


def rows_for(issue, obs, weather, tz):
    """Feature rows for the hours issue, issue + 1 h, ..., issue + 23 h, and their start times."""
    recent = [obs.get(issue - k * HOUR) for k in range(1, 25)]
    recent = [v for v in recent if v is not None]
    mean_24 = sum(recent) / len(recent) if recent else None
    rows, starts = [], []
    for lead in range(LEADS):
        t = issue + lead * HOUR
        local = t.astimezone(tz)
        hour = local.hour + local.minute / 60
        dow = local.weekday()
        w = weather_known_at(weather, t, issue) or (None, None, None)
        rows.append(
            [
                lead,
                math.sin(2 * math.pi * hour / 24),
                math.cos(2 * math.pi * hour / 24),
                math.sin(2 * math.pi * dow / 7),
                math.cos(2 * math.pi * dow / 7),
                1.0 if dow >= 5 else 0.0,
                nan(known(obs, t - 24 * HOUR, issue)),
                nan(known(obs, t - 168 * HOUR, issue)),
                nan(mean_24),
                nan(w[0]),
                nan(w[1]),
                nan(w[2]),
            ]
        )
        starts.append(t)
    return np.array(rows, dtype=float), starts


def dataset(obs, weather, tz, issues):
    """Rows, targets and issue times for training: only hours with an observed value."""
    xs, ys, issued = [], [], []
    for issue in issues:
        rows, starts = rows_for(issue, obs, weather, tz)
        for row, start in zip(rows, starts, strict=True):
            target = obs.get(start)
            if target is not None:
                xs.append(row)
                ys.append(target)
                issued.append(issue)
    if not xs:
        return np.empty((0, len(FEATURES))), np.empty(0), []
    return np.array(xs), np.array(ys), issued
