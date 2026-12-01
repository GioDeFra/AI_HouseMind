"""Models of the devices the optimizer plans, learned on each home's history (D-69).

The maths is the one of the study: the tank of the water heater (efficiency and standing losses) and the cycle
profiles of ``notebooks/flexible/01_flexible_loads.ipynb``, the humidity model of the same notebook, the thermal
model of the house and the limits of the heat pump of ``notebooks/optimizer/01_optimizer.ipynb``. Every fit is
a least-squares regression on hourly or 15-minute arrays, a few seconds of work: the forecaster runs them on the
server with the weekly retraining.

A model that cannot be trusted (too few days, a coefficient of the wrong sign) is returned with ``ready``
false and the reason: its device then stays out of the plan, on its own controller.
"""

from dataclasses import asdict, dataclass, field

import numpy as np

P_HPA = 1013.25
WARM_C = 15.0  # mean outdoor temperature of the last 24 h above which the heat pump cools
COOL_REF_C, HEAT_REF_C = 25.0, 5.0  # the heat pump's slopes are measured from these outdoor temperatures
HP_RUNNING_KW = 0.15  # mean power of an hour above which the heat pump counts as running
BACKUP_BELOW_C = 0.0  # outdoor temperature below which the backup resistance may help
MIN_DAYS = 14  # days of complete data a model needs
MIN_SEASON_HOURS = 72  # hours of heat pump running in a season to trust its effect
MIN_CYCLES = 5
DEHUMIDIFIER_MAX_C = 0.2  # °C per hour for 1 kW of dehumidifier: above this the fit has mistaken it for something else
TANK_BELOW_C, TANK_ABOVE_C = 5.0, 10.0  # band of the tank around its setpoint
WATER_KWH_PER_L_C = 4.186 / 3600
THERMAL_TERMS = (
    "outdoor exchange",
    "irradiance",
    "heat pump kW, cooling",
    "heat pump kW, heating",
    "dehumidifier kW",
    "occupied",
    "occupied × hour sine",
    "occupied × hour cosine",
    "hour sine",
    "hour cosine",
    "constant",
)
HUMIDITY_TERMS = (
    "air exchange",
    "dehumidifier kW",
    "heat pump kW, cooling",
    "heat pump kW, heating",
    "occupied",
    "occupied × hour sine",
    "occupied × hour cosine",
    "hour sine",
    "hour cosine",
    "constant",
)


@dataclass
class Fitted:
    """A device model: its parameters, or why it is not ready."""

    kind: str
    ready: bool
    reason: str = ""
    params: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def saturation(t):
    """Vapour pressure at saturation, hPa (Magnus)."""
    return 6.112 * np.exp(17.62 * t / (243.12 + t))


def ratio(vapour):
    """Humidity ratio, g/kg, from the vapour pressure."""
    return 622 * vapour / (P_HPA - vapour)


def rh_from(w, t):
    return 100 * (w * P_HPA / (622 + w)) / saturation(t)


def w_from(rh, t):
    return ratio(rh / 100 * saturation(t))


def hour_terms(local_hour):
    hour = np.asarray(local_hour, dtype=float)
    return np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24)


def warm(t_out, min_periods=1):
    """Hours in which the heat pump cools: mean outdoor temperature of the last 24 h above WARM_C."""
    t_out = np.asarray(t_out, dtype=float)
    out = np.full(len(t_out), np.nan)
    for h in range(len(t_out)):
        window = t_out[max(0, h - 23) : h + 1]
        window = window[np.isfinite(window)]
        if len(window) >= min_periods:
            out[h] = window.mean()
    return out > WARM_C


def occupancy_terms(occupied, sin_h, cos_h):
    occupied = np.asarray(occupied, dtype=float)
    return np.column_stack([occupied, occupied * sin_h, occupied * cos_h, sin_h, cos_h, np.ones(len(sin_h))])


def thermal_design(temp, t_out, sun, cooling_kw, heating_kw, dehum_kw, occupied, local_hour):
    """Columns of the thermal model of the plan (optimizer/01, section 2), and its two slope columns."""
    sin_h, cos_h = hour_terms(local_hour)
    t_out = np.asarray(t_out, dtype=float)
    base = np.column_stack(
        [
            t_out - np.asarray(temp, dtype=float),
            np.asarray(sun, dtype=float),
            cooling_kw,
            heating_kw,
            dehum_kw,
            occupancy_terms(occupied, sin_h, cos_h),
        ]
    )
    slopes = np.column_stack(
        [np.asarray(cooling_kw) * (t_out - COOL_REF_C), np.asarray(heating_kw) * (t_out - HEAT_REF_C)]
    )
    return base, slopes


def fit_thermal_coefficients(design, slopes, d_temp, rows):
    """Least squares with a slope of the wrong sign fixed at 0 and the fit redone, as in the notebook.

    Returns (coefficients of ``design``, the two slopes, the slopes fixed at 0)."""
    full = np.column_stack([design, slopes])
    coef, *_ = np.linalg.lstsq(full[rows], d_temp[rows], rcond=None)
    # Physics: cooling gets weaker as it gets hotter (slope ≥ 0 on a negative effect), heating stronger as it gets
    # milder (slope ≥ 0). A slope of the wrong sign comes from something else in the data.
    wrong = [k for k in (0, 1) if coef[len(coef) - 2 + k] < 0]
    if wrong:
        full[:, [design.shape[1] + k for k in wrong]] = 0.0
        coef, *_ = np.linalg.lstsq(full[rows], d_temp[rows], rcond=None)
        coef[[len(coef) - 2 + k for k in wrong]] = 0.0
    return coef[:-2], coef[-2:], wrong


def hp_effect(coef, slopes, cooling, t_out):
    """°C per hour for 1 kW of heat pump at this outdoor temperature; kept on the right side of zero."""
    if cooling:
        return np.minimum(coef[2] + slopes[0] * (np.asarray(t_out) - COOL_REF_C), -0.01)
    return np.maximum(coef[3] + slopes[1] * (np.asarray(t_out) - HEAT_REF_C), 0.01)


def heat_pump_limits(hp_hour, t_out, max_kw=None):
    """Standby, minimum running, compressor alone and rise per hour, read from the measured hours."""
    hp_hour, t_out = np.asarray(hp_hour, dtype=float), np.asarray(t_out, dtype=float)
    ok = np.isfinite(hp_hour)
    running = ok & (hp_hour > HP_RUNNING_KW)
    idle = ok & ~running
    rises = np.diff(hp_hour)
    rises = rises[np.isfinite(rises) & (rises > 0)]
    top = float(max_kw) if max_kw else float(np.percentile(hp_hour[ok], 99)) if ok.any() else 0.0
    compressor = running & np.isfinite(t_out) & (t_out >= BACKUP_BELOW_C)
    return {
        "max_kw": top,
        "standby_kw": float(np.median(hp_hour[idle])) if idle.any() else 0.0,
        "min_kw": float(np.percentile(hp_hour[running], 5)) if running.any() else HP_RUNNING_KW,
        "compressor_kw": min(float(np.percentile(hp_hour[compressor], 99)), top) if compressor.any() else top,
        "rise_kw": float(np.percentile(rises, 99)) if len(rises) else top,
    }


def fit_thermal(temp, t_out, sun, hp_kw, dehum_kw, occupied, local_hour, max_kw=None, excluded=None):
    """Thermal model of the house and limits of the heat pump, on hourly arrays (NaN where missing).

    ``temp`` indoor °C, ``t_out`` outdoor °C, ``sun`` irradiance kW/m², ``hp_kw`` and ``dehum_kw`` mean power of
    the hour (``dehum_kw`` zeros without a dehumidifier), ``occupied`` 0/1 (ones without a presence source),
    ``excluded`` hours left out of the fit (exceptional periods).
    """
    temp, t_out, hp_kw = (np.asarray(a, dtype=float) for a in (temp, t_out, hp_kw))
    is_warm = warm(t_out)
    hp = np.nan_to_num(hp_kw)
    cooling_kw, heating_kw = np.where(is_warm, hp, 0), np.where(is_warm, 0, hp)
    design, slopes = thermal_design(
        temp, t_out, sun, cooling_kw, heating_kw, np.nan_to_num(dehum_kw), occupied, local_hour
    )
    d_temp = np.append(temp[1:] - temp[:-1], np.nan)
    known = np.isfinite(temp) & np.isfinite(hp_kw)
    if excluded is not None:
        known &= ~np.asarray(excluded, dtype=bool)
    rows = known & np.append(known[1:], False) & np.isfinite(design).all(axis=1) & np.isfinite(d_temp)
    if rows.sum() < MIN_DAYS * 24:
        return Fitted("thermal", False, f"meno di {MIN_DAYS} giorni con temperatura interna, esterna e pompa di calore")
    # A device that has hardly run (the heat pump out of season, a dehumidifier only on standby) leaves a column
    # that is nearly constant: the fit would trade it against the constant and give it any value. Its effect is
    # fixed at 0 instead, and the plan does not count on it.
    dehum = np.nan_to_num(np.asarray(dehum_kw, dtype=float))
    seasons = [
        season
        for season, hours in (("cool", is_warm), ("heat", ~is_warm))
        if (rows & hours & (hp > HP_RUNNING_KW)).sum() >= MIN_SEASON_HOURS
    ]
    dehum_runs = dehum.any() and (rows & (dehum >= running_threshold(dehum))).sum() >= MIN_SEASON_HOURS / 3
    unknown = [k for k, season in ((2, "cool"), (3, "heat")) if season not in seasons] + ([] if dehum_runs else [4])
    design = design.copy()
    design[:, unknown] = 0.0
    slopes = slopes.copy()
    slopes[:, [k - 2 for k in unknown if k < 4]] = 0.0
    coef, slope, fixed = fit_thermal_coefficients(design, slopes, d_temp, rows)
    coef[unknown] = 0.0
    slope[[k - 2 for k in unknown if k < 4]] = 0.0
    if not 0 < coef[0] < 0.2:
        return Fitted("thermal", False, "lo scambio con l'esterno è fuori dall'intervallo fisico")
    if not seasons:
        return Fitted("thermal", False, "l'effetto della pompa di calore non si riconosce nei dati")
    if ("cool" in seasons and coef[2] >= 0) or ("heat" in seasons and coef[3] <= 0):
        return Fitted("thermal", False, "l'effetto della pompa di calore ha il segno sbagliato")
    if dehum_runs and not 0 <= coef[4] <= DEHUMIDIFIER_MAX_C:
        return Fitted(
            "thermal", False, "l'effetto del deumidificatore sulla temperatura è fuori dall'intervallo fisico"
        )
    residual = d_temp - np.column_stack([design, slopes]).dot(np.r_[coef, slope])
    params = {
        "coefficients": [float(c) for c in coef],
        "terms": list(THERMAL_TERMS),
        "slopes": [float(s) for s in slope],
        "slopes_fixed_at_zero": fixed,
        "terms_fixed_at_zero": [THERMAL_TERMS[k] for k in unknown],
        "seasons": seasons,
        "hours": int(rows.sum()),
        "residual_c": float(np.sqrt(np.nanmean(residual[rows] ** 2))),
        **heat_pump_limits(hp_kw, t_out, max_kw),
    }
    return Fitted("thermal", True, params=params)


def humidity_design(w_in, w_out, dehum_kw, cooling_kw, heating_kw, occupied, local_hour):
    sin_h, cos_h = hour_terms(local_hour)
    return np.column_stack(
        [
            np.asarray(w_out, dtype=float) - np.asarray(w_in, dtype=float),
            dehum_kw,
            cooling_kw,
            heating_kw,
            occupancy_terms(occupied, sin_h, cos_h),
        ]
    )


def running_threshold(dehum_kw):
    """Power above which the dehumidifier counts as on (flexible/01, section 8)."""
    return max(0.1 * np.nanquantile(dehum_kw, 0.995), 5 * np.nanquantile(dehum_kw, 0.1))


def fit_humidity(temp, rh, w_out, is_warm, dehum_kw, hp_kw, occupied, local_hour, excluded=None):
    """Humidity model of the house (flexible/01, section 8) on hourly arrays, and the dehumidifier's power.

    ``w_out`` is the outdoor humidity ratio (g/kg) and ``is_warm`` the hours in which the heat pump cools; the
    hours without the indoor humidity, the dehumidifier or the heat pump are left out of the fit.
    """
    temp, dehum, hp_kw = (np.asarray(a, dtype=float) for a in (temp, dehum_kw, hp_kw))
    w_in = w_from(np.asarray(rh, dtype=float), temp)
    hp = np.nan_to_num(hp_kw)
    design = humidity_design(
        w_in, w_out, np.nan_to_num(dehum), np.where(is_warm, hp, 0), np.where(is_warm, 0, hp), occupied, local_hour
    )
    change = np.append(w_in[1:] - w_in[:-1], np.nan)
    known = np.isfinite(w_in)
    if excluded is not None:
        known &= ~np.asarray(excluded, dtype=bool)
    rows = (
        known
        & np.append(known[1:], False)
        & np.isfinite(dehum)
        & np.isfinite(hp_kw)
        & np.isfinite(design).all(axis=1)
        & np.isfinite(change)
    )
    if rows.sum() < MIN_DAYS * 24:
        return Fitted("humidity", False, f"meno di {MIN_DAYS} giorni con umidità interna, esterna e deumidificatore")
    measured = dehum[np.isfinite(dehum)]
    running = np.isfinite(dehum) & (dehum >= running_threshold(measured))
    if running.sum() < MIN_SEASON_HOURS / 3:
        return Fitted("humidity", False, "il deumidificatore ha funzionato troppo poco per misurarne l'effetto")
    # the heat pump out of season leaves a column of zeros or standby: its effect is fixed at 0, as in fit_thermal
    unknown = [
        k
        for k, hours in ((2, is_warm), (3, ~np.asarray(is_warm, dtype=bool)))
        if (rows & hours & (hp > HP_RUNNING_KW)).sum() < MIN_SEASON_HOURS
    ]
    design[:, unknown] = 0.0
    coefficients, *_ = np.linalg.lstsq(design[rows], change[rows], rcond=None)
    coefficients[unknown] = 0.0
    if not (coefficients[1] < 0 and 0 < coefficients[0] < 1):
        return Fitted("humidity", False, "l'effetto del deumidificatore non si riconosce nei dati")
    params = {
        "coefficients": [float(c) for c in coefficients],
        "terms": list(HUMIDITY_TERMS),
        "terms_fixed_at_zero": [HUMIDITY_TERMS[k] for k in unknown],
        "on_kw": float(np.median(dehum[running])),
        "hours": int(rows.sum()),
    }
    return Fitted("humidity", True, params=params)


def fit_tank(daily_heat_kwh, daily_electricity_kwh, keep=None):
    """COP and standing losses: electricity = heat / COP + losses / COP, day by day (flexible/01, section 7)."""
    heat, electricity = np.asarray(daily_heat_kwh, dtype=float), np.asarray(daily_electricity_kwh, dtype=float)
    keep = np.isfinite(heat) & np.isfinite(electricity) & (True if keep is None else np.asarray(keep, dtype=bool))
    x = np.column_stack([heat[keep], np.ones(int(keep.sum()))])
    (slope, intercept), *_ = np.linalg.lstsq(x, electricity[keep], rcond=None)
    return 1 / slope, intercept / slope


def run_power(power_kw, threshold=0.1):
    """Typical power of a device when it runs: median of the steps above ``threshold``."""
    power = np.asarray(power_kw, dtype=float)
    on = np.isfinite(power) & (power > threshold)
    return float(np.median(power[on])) if on.any() else 0.0


def fit_water_heater(power_kw, local_hour, tank_litres, max_kw=None, cop=None, daily_heat_kwh=None, step_h=0.25):
    """Tank model from the water heater's own power every 15 minutes (``local_hour`` of each step).

    With the heat drawn, day by day, COP and losses come from the notebook's regression. Without it, which is
    the usual case, the COP is the declared one (or 2.5 for a heat pump water heater, 1 for a resistance, told
    apart by the power when running) and the standing losses are the heat put back in the small hours, when
    nobody draws water.
    """
    power = np.asarray(power_kw, dtype=float)
    days = np.isfinite(power).sum() * step_h / 24
    if days < MIN_DAYS:
        return Fitted("tank", False, f"meno di {MIN_DAYS} giorni di potenza dello scaldabagno")
    if not tank_litres:
        return Fitted("tank", False, "capacità del serbatoio non dichiarata")
    kw = float(max_kw) if max_kw else run_power(power)
    if daily_heat_kwh is not None:
        steps_a_day = int(round(24 / step_h))
        daily_electricity = np.nansum(power[: len(power) // steps_a_day * steps_a_day].reshape(-1, steps_a_day), 1)
        daily_electricity *= step_h
        cop, loss = fit_tank(daily_heat_kwh, daily_electricity, np.asarray(daily_heat_kwh) > 0.5)
    else:
        cop = float(cop) if cop else (2.5 if kw < 2.0 else 1.0)
        night = np.isfinite(power) & (np.asarray(local_hour) >= 2) & (np.asarray(local_hour) < 5)
        loss = float(np.mean(power[night])) * 24 * cop if night.any() else 0.0
    if not 0.8 <= cop <= 5.0 or loss < 0:
        return Fitted("tank", False, "rendimento o dispersioni fuori dall'intervallo fisico")
    heat_per_c = tank_litres * WATER_KWH_PER_L_C
    electricity_a_day = float(np.nanmean(power)) * 24
    params = {
        "cop": float(cop),
        "standing_loss_kwh_per_day": float(loss),
        "drawn_kwh_per_day": max(cop * electricity_a_day - loss, 0.0),
        "heat_pump_kw": kw,
        "resistance_kw": 0.0,
        "tank_litres": float(tank_litres),
        "heat_per_c_kwh": heat_per_c,
        "e_set_kwh": TANK_BELOW_C * heat_per_c,
        "e_max_kwh": (TANK_BELOW_C + TANK_ABOVE_C) * heat_per_c,
        "days": float(days),
    }
    return Fitted("tank", True, params=params)


def find_cycles(power_kw, threshold_kw, gap_steps=1):
    """(first step, end step) of each run above ``threshold_kw``; pauses of ``gap_steps`` or less stay inside."""
    power = np.nan_to_num(np.asarray(power_kw, dtype=float))
    on = np.flatnonzero(power > threshold_kw)
    if not len(on):
        return []
    breaks = np.flatnonzero(np.diff(on) > gap_steps + 1)
    starts = np.r_[on[0], on[breaks + 1]]
    ends = np.r_[on[breaks], on[-1]] + 1
    return list(zip(starts.tolist(), ends.tolist(), strict=True))


def fit_cycle(power_kw, threshold_kw=0.02, gap_steps=1, min_kwh=0.02, step_h=0.25):
    """Profile of a shiftable cycle in kW per 15-minute step from its start (flexible/01, section 2).

    Cycles are the runs above a small threshold; the length is the 90th percentile of their lengths and the
    profile the mean power, step by step, of the cycles at least that long.
    """
    power = np.asarray(power_kw, dtype=float)
    cycles = [
        (a, b) for a, b in find_cycles(power, threshold_kw, gap_steps) if np.nansum(power[a:b]) * step_h > min_kwh
    ]
    if len(cycles) < MIN_CYCLES:
        return Fitted("cycle", False, f"meno di {MIN_CYCLES} cicli nello storico")
    length = int(np.quantile([b - a for a, b in cycles], 0.9))
    rows = [np.nan_to_num(power[a : a + length]) for a, _ in cycles if a + length <= len(power)]
    profile = np.mean(rows, axis=0)
    params = {
        "profile_kw": [round(float(v), 4) for v in profile],
        "energy_kwh": float(profile.sum() * step_h),
        "cycles": len(cycles),
        "peak_kw": float(np.max(profile)),
    }
    return Fitted("cycle", True, params=params)


def fit_tank_temperature(temp_c, power_kw, local_hour, tank_litres, max_kw=None, step_h=0.25):
    """Tank model from its measured temperature and the water heater's power every 15 minutes (HOUSE-108).

    In the small hours nobody draws water: there the tank cools only by its standing losses while the heater is
    off, and warms by COP × electricity − losses while it runs. The setpoint is the temperature the tank reaches,
    its 95th percentile, as in flexible/01.
    """
    temp, power = np.asarray(temp_c, dtype=float), np.asarray(power_kw, dtype=float)
    known = np.isfinite(temp) & np.isfinite(power)
    if known.sum() * step_h / 24 < MIN_DAYS:
        return Fitted("tank", False, f"meno di {MIN_DAYS} giorni di temperatura del serbatoio e di potenza")
    if not tank_litres:
        return Fitted("tank", False, "capacità del serbatoio non dichiarata")
    heat_per_c = tank_litres * WATER_KWH_PER_L_C
    kw = float(max_kw) if max_kw else run_power(power)
    rise = np.append(temp[1:] - temp[:-1], np.nan) * heat_per_c  # kWh gained by the water in each step
    night = known & np.isfinite(rise) & (np.asarray(local_hour) >= 1) & (np.asarray(local_hour) < 5)
    idle, heating = night & (power < 0.05 * max(kw, 0.1)), night & (power > 0.5 * kw)
    if idle.sum() < 4 * MIN_DAYS:
        return Fitted("tank", False, "troppe poche ore notturne con lo scaldabagno fermo")
    loss_step = max(-float(np.mean(rise[idle])), 0.0)
    if heating.sum() >= 8:
        cop = float((rise[heating].sum() + loss_step * heating.sum()) / (power[heating].sum() * step_h))
    else:
        cop = 2.5 if kw < 2.0 else 1.0
    loss = loss_step / step_h * 24
    if not 0.8 <= cop <= 5.0:
        return Fitted("tank", False, "rendimento fuori dall'intervallo fisico")
    setpoint = float(np.nanpercentile(temp[known], 95))
    electricity_a_day = float(np.nanmean(power)) * 24
    params = {
        "cop": cop,
        "standing_loss_kwh_per_day": loss,
        "drawn_kwh_per_day": max(cop * electricity_a_day - loss, 0.0),
        "heat_pump_kw": kw,
        "resistance_kw": 0.0,
        "tank_litres": float(tank_litres),
        "heat_per_c_kwh": heat_per_c,
        "e_set_kwh": TANK_BELOW_C * heat_per_c,
        "e_max_kwh": (TANK_BELOW_C + TANK_ABOVE_C) * heat_per_c,
        "setpoint_c": setpoint,
        "days": float(known.sum() * step_h / 24),
        "measured": True,
    }
    return Fitted("tank", True, params=params)


def fit_battery(soc_kwh, power_kw, capacity_kwh, step_h=0.25, hours=1):
    """Capacity and efficiency of a battery from its measured charge and power, against the declared capacity.

    Hour by hour: change of charge = k·(η · energy in − energy out / η), with k the declared over the true capacity
    (a charge read as a share is turned into kWh with the declared capacity). So the two fitted slopes give
    η = √(a/b) and the true capacity = declared / √(a·b).
    """
    soc, power = np.asarray(soc_kwh, dtype=float), np.asarray(power_kw, dtype=float)
    n = hours * int(round(1 / step_h))
    usable = len(soc) // n * n
    if np.isfinite(soc).sum() * step_h / 24 < MIN_DAYS:
        return Fitted("battery", False, f"meno di {MIN_DAYS} giorni di carica e potenza della batteria")
    soc, power = soc[:usable].reshape(-1, n), power[:usable].reshape(-1, n)
    change = soc[:, -1] - soc[:, 0]
    # energy of the steps between the first and the last reading of each block
    charge = np.nansum(np.maximum(power[:, :-1], 0), axis=1) * step_h
    discharge = np.nansum(np.maximum(-power[:, :-1], 0), axis=1) * step_h
    rows = np.isfinite(change) & np.isfinite(power).all(axis=1) & ((charge > 0.05) ^ (discharge > 0.05))
    if (rows & (charge > 0.05)).sum() < 10 or (rows & (discharge > 0.05)).sum() < 10:
        return Fitted("battery", False, "la batteria ha caricato o scaricato troppo poco per misurarla")
    x = np.column_stack([charge[rows], -discharge[rows]])
    (a, b), *_ = np.linalg.lstsq(x, change[rows], rcond=None)
    if a <= 0 or b <= 0:
        return Fitted("battery", False, "carica e potenza non si accordano")
    efficiency, capacity = float(np.sqrt(a / b)), float(capacity_kwh / np.sqrt(a * b))
    if not 0.7 <= efficiency <= 1.0 or not 0.5 * capacity_kwh <= capacity <= 1.2 * capacity_kwh:
        return Fitted("battery", False, "capacità o rendimento lontani da quelli dichiarati")
    params = {
        "capacity_kwh": capacity,
        "declared_capacity_kwh": float(capacity_kwh),
        "efficiency": efficiency,  # each way
        "capacity_as_declared": abs(capacity - capacity_kwh) <= 0.1 * capacity_kwh,
        "hours": int(rows.sum()),
    }
    return Fitted("battery", True, params=params)
