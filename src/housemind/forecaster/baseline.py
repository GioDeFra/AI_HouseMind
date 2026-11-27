"""The baseline rule: what the same hour of the home's clock looked like over the last two weeks (D-03).

It needs no training, so HouseMind forecasts from the first day; the model replaces it only when it does
better (champion-challenger).
"""

from datetime import timedelta

import numpy as np

HOUR = timedelta(hours=1)
LEADS = 24
DAYS = 14
MIN_VALUES = 3


def known(obs, start, issue):
    """Value of the hour starting at ``start`` if it had ended by ``issue``, else None (T3)."""
    return obs.get(start) if start + HOUR <= issue else None


def baseline_forecast(obs, issue, tz):
    """[(start, p10, p50, p90)] for the next 24 hours; hours without enough history are left out."""
    steps = []
    for lead in range(LEADS):
        t = issue + lead * HOUR
        same_hour = [known(obs, t - timedelta(days=d), issue) for d in range(1, DAYS + 1)]
        values = [v for v in same_hour if v is not None]
        if len(values) < MIN_VALUES:
            continue
        p10, p50, p90 = np.percentile(values, [10, 50, 90])
        steps.append((t, float(p10), float(p50), float(p90)))
    return steps
