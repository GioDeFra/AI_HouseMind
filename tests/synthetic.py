"""A synthetic home for the tests: a daily routine with noise, solar production that follows the weather.

It replaces the licensed or large datasets, which never enter the repository or the CI. The pattern is
known, so a model must find it and beat the baseline rule; the noise keeps the problem honest.
"""

import math
from datetime import UTC, datetime, timedelta

import numpy as np

START = datetime(2026, 3, 2, tzinfo=UTC)  # a Monday
HOUR = timedelta(hours=1)


def home(days, seed=0, pv_kw=4.0, start=START):
    """{start: kW} for consumption and production, and the weather forecasts as the forecaster stores them."""
    rng = np.random.default_rng(seed)
    load, pv, weather = {}, {}, {}
    clouds = rng.uniform(0, 1, days)
    for h in range(days * 24):
        t = start + h * HOUR
        local_hour = (t.hour + 1) % 24  # Europe/Rome in winter
        day = h // 24
        weekend = t.weekday() >= 5
        base = 0.35 + 0.15 * math.sin(2 * math.pi * day / 7)
        morning = 1.2 if (local_hour in (7, 8) and not weekend) or (local_hour in (9, 10) and weekend) else 0
        evening = 1.6 if 18 <= local_hour <= 21 else 0
        load[t] = max(base + morning + evening + rng.normal(0, 0.12), 0.05)
        sun = max(math.sin(math.pi * (local_hour - 6) / 13), 0) if 6 <= local_hour <= 19 else 0.0
        irradiance = 850 * sun * (1 - 0.75 * clouds[day])
        pv[t] = max(pv_kw * irradiance / 1000 + rng.normal(0, 0.05) * (sun > 0), 0.0)
        # the forecast is issued the day before and is a little wrong, as real ones are
        forecast = max(irradiance * (1 + rng.normal(0, 0.1)), 0.0)
        weather[t] = [(t - timedelta(days=1), forecast, 10.0 + 5 * sun, 100 * clouds[day])]
    return load, pv, weather
