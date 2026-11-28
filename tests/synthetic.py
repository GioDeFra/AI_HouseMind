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


# Device models (HOUSE-101): a house whose physics is known, so a fit must find it back.
THERMAL = np.array([0.02, 0.4, -0.25, 0.3, 0.05, 0.1, 0.0, -0.05, 0.03, 0.02, -0.05])
HUMIDITY = np.array([0.05, -0.6, -0.2, 0.01, 0.05, 0.0, 0.0, 0.02, -0.02, 0.0])
TANK_COP, TANK_LOSS_KWH_DAY, TANK_KW, TANK_LITRES = 2.5, 2.0, 0.8, 150.0
WASHER = [0.5, 2.0, 0.3, 0.2]


def device_home(days, seed=0, start=START, rome_offset=1, humid=70.0):
    """Hourly indoor and outdoor data, heat pump and dehumidifier on their own controllers, and every 15 minutes
    a water heater on its thermostat and a washer: what the connector would send of a home with these devices.

    The outdoor temperature rises from early spring to summer, so the heat pump heats first and cools later.
    """
    from housemind.planner.device_models import rh_from, w_from

    rng = np.random.default_rng(seed)
    hours = days * 24
    times = [start + h * HOUR for h in range(hours)]
    local_hour = np.array([(t.hour + rome_offset) % 24 for t in times], dtype=float)
    day = np.arange(hours) / 24
    t_out = 6 + 24 * day / days + 5 * np.sin(2 * np.pi * (local_hour - 9) / 24) + rng.normal(0, 1, hours)
    sun = np.clip(np.sin(np.pi * (local_hour - 6) / 13), 0, None) * rng.uniform(0.3, 0.9, days).repeat(24)
    rh_out = np.clip(humid + 15 * np.cos(2 * np.pi * local_hour / 24) + rng.normal(0, 5, hours), 20, 100)
    occupied = ~((local_hour >= 9) & (local_hour < 17) & (np.arange(hours) // 24 % 7 < 5))
    sin_h, cos_h = np.sin(2 * np.pi * local_hour / 24), np.cos(2 * np.pi * local_hour / 24)
    mean_24 = np.array([t_out[max(0, h - 23) : h + 1].mean() for h in range(hours)])
    warm = mean_24 > 15
    temp, w = np.empty(hours), np.empty(hours)
    hp, dehum = np.zeros(hours), np.zeros(hours)
    temp[0], w[0] = 20.0, w_from(50.0, 20.0)
    w_out = w_from(rh_out, t_out)
    for h in range(hours - 1):
        rh = rh_from(w[h], temp[h])
        if warm[h] and temp[h] > 23.5:
            hp[h] = rng.uniform(0.8, 1.8)
        elif not warm[h] and temp[h] < 20.5:
            hp[h] = rng.uniform(0.8, 1.8)
        elif rng.random() < 0.15:  # a person who plays with the thermostat makes the effect visible
            hp[h] = rng.uniform(0.2, 1.0)
        else:
            hp[h] = 0.03
        dehum[h] = 0.3 if rh > 55 or rng.random() < 0.08 else 0.0
        cool, heat = (hp[h], 0.0) if warm[h] else (0.0, hp[h])
        occ = float(occupied[h])
        x = [
            t_out[h] - temp[h],
            sun[h],
            cool,
            heat,
            dehum[h],
            occ,
            occ * sin_h[h],
            occ * cos_h[h],
            sin_h[h],
            cos_h[h],
            1,
        ]
        temp[h + 1] = temp[h] + np.dot(THERMAL, x) + rng.normal(0, 0.05)
        y = [w_out[h] - w[h], dehum[h], cool, heat, occ, occ * sin_h[h], occ * cos_h[h], sin_h[h], cos_h[h], 1]
        w[h + 1] = max(w[h] + np.dot(HUMIDITY, y) + rng.normal(0, 0.03), 1.0)
    quarters = hours * 4
    q_hour = np.repeat(local_hour, 4) + np.tile([0, 0.25, 0.5, 0.75], hours)
    draw = np.zeros(quarters)
    for d in range(days):
        draw[d * 96 + int((7 - rome_offset) * 4) : d * 96 + int((8 - rome_offset) * 4)] = (
            3.0 / 4 * rng.uniform(0.7, 1.3)
        )
        draw[d * 96 + int((20 - rome_offset) * 4) : d * 96 + int((21 - rome_offset) * 4)] = (
            2.0 / 4 * rng.uniform(0.7, 1.3)
        )
    heat_per_c = TANK_LITRES * 4.186 / 3600
    e_set, e_low = 5 * heat_per_c, 3.5 * heat_per_c
    heat, on, water = e_set, False, np.zeros(quarters)
    stored = np.zeros(quarters)  # heat in the tank at the start of each step
    for k in range(quarters):
        stored[k] = heat
        on = heat < e_low or (on and heat < e_set)
        water[k] = TANK_KW if on else 0.0
        heat += TANK_COP * water[k] * 0.25 - draw[k] - TANK_LOSS_KWH_DAY / 96
    washer = np.zeros(quarters)
    for d in range(days):
        if rng.random() < 0.6:
            first = d * 96 + int((18 - rome_offset) * 4) + int(rng.integers(0, 8))
            washer[first : first + len(WASHER)] = np.array(WASHER) * rng.uniform(0.95, 1.05)
    return {
        "times": times,
        "local_hour": local_hour,
        "t_out": t_out,
        "sun": sun,
        "rh_out": rh_out,
        "occupied": occupied.astype(float),
        "temp": temp,
        "rh": rh_from(w, temp),
        "heat_pump": hp,
        "dehumidifier": dehum,
        "quarters": [start + k * timedelta(minutes=15) for k in range(quarters)],
        "quarter_hour": q_hour % 24,
        "water_heater": water,
        "hot_water_heat": draw,
        "tank_heat": stored,
        "washer": washer,
    }
