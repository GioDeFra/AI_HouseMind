"""The feature code of the NIST notebooks as it was when the study ran, kept to check the shared module against it.

Each function is the notebook's ``make_rows`` (pandas), with the notebook's global settings turned into
arguments; the lines that build the inputs are unchanged. The notebooks now import
``housemind.forecaster.features``: these copies are only the reference the parity tests compare with.
"""

import warnings

import numpy as np
import pandas as pd


def local_back_table(grid, timezone, days):
    local = grid.tz_convert(timezone)
    wall_clock = pd.DatetimeIndex(local.tz_localize(None))
    first_position = pd.Series(np.arange(len(grid)), index=wall_clock)
    first_position = first_position[~first_position.index.duplicated()]

    def local_back(d):
        found = first_position.index.get_indexer(wall_clock - pd.Timedelta(days=d))
        return np.where(found >= 0, first_position.to_numpy()[np.maximum(found, 0)], -1)

    return {d: local_back(d) for d in days}


def alarm_features(intervals, seconds, max_h=48):
    starts, ends = intervals[:, 0], intervals[:, 1]
    last_start = np.searchsorted(starts, seconds, side="right") - 1
    armed_state = (last_start >= 0) & (seconds < ends[np.maximum(last_start, 0)])
    changes = np.sort(intervals.ravel())
    last_change = np.searchsorted(changes, seconds, side="right") - 1
    since = np.where(last_change >= 0, (seconds - changes[np.maximum(last_change, 0)]) / 3600, np.nan)
    return armed_state.astype(float), np.minimum(since, max_h)


def consumption_rows(y, grid, timezone, holidays, h, hours_ahead, issues, intervals=None):
    """notebooks/non_controllable/01 (h = 1) and 02 (h = 4), local clock."""
    H, DAY, WEEK = h, 24 * h, 168 * h  # noqa: N806 - the notebook's names
    local = grid.tz_convert(timezone)
    hour_of_day = np.asarray(local.hour + local.minute / 60)
    day_of_week = np.asarray(local.day_of_week)
    calendar_table = pd.DataFrame(
        {
            "hour": hour_of_day,
            "hour_sin": np.sin(2 * np.pi * hour_of_day / 24),
            "hour_cos": np.cos(2 * np.pi * hour_of_day / 24),
            "dow": day_of_week,
            "weekend": (day_of_week >= 5).astype(float),
            "holiday": pd.Series(local.date).isin(holidays).to_numpy().astype(float),
        }
    )
    CALENDAR = list(calendar_table)  # noqa: N806
    back = local_back_table(grid, timezone, [*range(1, 15), 21, 28])

    def _at(a, idx):
        return np.where(idx >= 0, a[np.maximum(idx, 0)], np.nan)

    def _hour_mean(a, start):
        values = np.nanmean(np.stack([_at(a, start + k) for k in range(H)]), axis=0)
        return np.where(start >= 0, values, np.nan)

    def lagged_start(start, days, back, issue):
        lagged = back[days][start]
        return np.where(lagged + H <= issue, lagged, -1)

    starts = issues[:, None] + H * np.arange(hours_ahead)[None, :]
    leads = starts.shape[1]
    s = pd.Series(y)
    i = issues
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        scale = s.rolling(WEEK, min_periods=WEEK // 2).mean().to_numpy()[i - 1]
        recent = np.stack([y[i - 1 - k] for k in range(3 * H)])
        now = {
            "last_1h": _hour_mean(y, i - H),
            "last_24h": s.rolling(DAY, min_periods=DAY // 2).mean().to_numpy()[i - 1],
            "min_24h": s.rolling(DAY, min_periods=DAY // 2).min().to_numpy()[i - 1],
            "std_3h": np.nanstd(recent, axis=0),
        }
        if H > 1:
            now["last"] = y[i - 1]
            now["std_1h"] = np.nanstd(recent[:H], axis=0)
            now["max_1h"] = np.nanmax(recent[:H], axis=0)
            now["trend_15m"] = y[i - 1] - y[i - 2]
        now["trend_1h"] = now["last_1h"] - _hour_mean(y, i - 2 * H)
        usual = [_hour_mean(y, lagged_start(i - H, d, back, i)) for d in range(1, 8)]
        now["now_vs_usual"] = now["last_1h"] - np.nanmean(np.stack(usual), axis=0)
        for k in range(2, 25):
            now[f"hour_lag_{k}"] = _hour_mean(y, i - H * k)
        same = np.stack([_hour_mean(y, lagged_start(starts, d, back, i[:, None])) for d in range(1, 15)])
        weekday = np.stack([_hour_mean(y, lagged_start(starts, 7 * k, back, i[:, None])) for k in range(1, 5)])
        target_hour = {
            "yesterday": same[0],
            **{f"same_hour_{d}d": same[d - 1] for d in range(2, 7)},
            "last_week": same[6],
            "mean_7d": np.nanmean(same[:7], axis=0),
            "median_14d": np.nanmedian(same, axis=0),
            "p25_14d": np.nanpercentile(same, 25, axis=0),
            "p75_14d": np.nanpercentile(same, 75, axis=0),
            "weekday_4w_mean": np.nanmean(weekday, axis=0),
            "weekday_4w_median": np.nanmedian(weekday, axis=0),
        }
        rows = {
            "issue": np.repeat(i, leads),
            "target": starts.ravel(),
            "lead": np.tile(np.arange(1, leads + 1), len(i)).astype(float),
            "scale": np.repeat(scale, leads),
            "y": np.stack([y[starts + k] for k in range(H)]).mean(axis=0).ravel(),
            **{k: np.repeat(v / scale, leads) for k, v in now.items()},
            **{k: (v / scale[:, None]).ravel() for k, v in target_hour.items()},
            **{c: calendar_table[c].to_numpy()[starts].ravel() for c in CALENDAR},
        }
    df = pd.DataFrame(rows)
    if intervals is not None:
        grid_seconds = (grid - pd.Timestamp("1970-01-01", tz="UTC")).total_seconds().to_numpy()
        state, since = alarm_features(intervals, grid_seconds[df["issue"].to_numpy()])
        df["armed_now"], df["since_change"] = state, since
    df = df[(df["scale"] > 0.05) & df["y"].notna()].copy()
    df["y_norm"] = df["y"] / df["scale"]
    return df


def pv_rows(series, grid, timezone, forecast, latitude, longitude, h, hours_ahead, issues, window):
    """notebooks/pv/03 (h = 1) and 04 (h = 4); ``forecast`` holds temp_forecast and sun_forecast by issue."""
    H, DAY, LEADS = h, 24 * h, hours_ahead * h  # noqa: N806
    CLEAR_DAYS, RATIO_HOURS = 15, 72  # noqa: N806
    local = grid.tz_convert(timezone)

    def sun_position(times):
        day_of_year = np.asarray(times.day_of_year, dtype=float)
        hours = np.asarray(times.hour + times.minute / 60, dtype=float)
        gamma = 2 * np.pi / 365 * (day_of_year - 1 + (hours - 12) / 24)
        equation = 229.18 * (
            0.000075
            + 0.001868 * np.cos(gamma)
            - 0.032077 * np.sin(gamma)
            - 0.014615 * np.cos(2 * gamma)
            - 0.040849 * np.sin(2 * gamma)
        )
        declination = (
            0.006918
            - 0.399912 * np.cos(gamma)
            + 0.070257 * np.sin(gamma)
            - 0.006758 * np.cos(2 * gamma)
            + 0.000907 * np.sin(2 * gamma)
            - 0.002697 * np.cos(3 * gamma)
            + 0.00148 * np.sin(3 * gamma)
        )
        hour_angle = np.radians((hours * 60 + equation + 4 * longitude) / 4 - 180)
        lat = np.radians(latitude)
        cos_zenith = np.clip(
            np.sin(lat) * np.sin(declination) + np.cos(lat) * np.cos(declination) * np.cos(hour_angle), -1, 1
        )
        zenith = np.arccos(cos_zenith)
        azimuth = (
            np.degrees(
                np.arctan2(np.sin(hour_angle), np.cos(hour_angle) * np.sin(lat) - np.tan(declination) * np.cos(lat))
            )
            + 180
        )
        return 90 - np.degrees(zenith), azimuth % 360

    elevation, azimuth = sun_position(grid + pd.Timedelta(minutes=30 // H))

    def past_maximum(values, days=CLEAR_DAYS):
        stacked = np.full((days, len(values)), np.nan)
        for d in range(1, days + 1):
            stacked[d - 1, d * DAY :] = values[: -d * DAY]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            return np.nanmax(stacked, axis=0)

    def ratio(numerator, denominator, floor=1e-3):
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(denominator > floor, numerator / denominator, np.nan)

    def rolling(values, intervals, how):
        return getattr(pd.Series(values).rolling(intervals, min_periods=max(1, intervals // 2)), how)().to_numpy()

    def around(values, size=window):
        padded = np.pad(np.nan_to_num(values), ((0, 0), (size // 2, size // 2)))
        counts = np.pad(np.isfinite(values).astype(float), ((0, 0), (size // 2, size // 2)))
        w = np.ones(size)
        total = np.apply_along_axis(lambda row: np.convolve(row, w, "valid"), 1, padded)
        count = np.apply_along_axis(lambda row: np.convolve(row, w, "valid"), 1, counts)
        return ratio(total, count, floor=0.5)

    def forecast_columns(issues):
        return forecast["temp_forecast"][issues], forecast["sun_forecast"][issues]

    data = series
    i = issues
    starts = i[:, None] + np.arange(LEADS)[None, :]
    y, sun = data["target"], data["sun"]
    clear_pv, clear_sun = past_maximum(y), past_maximum(sun)
    both = np.isfinite(y) & np.isfinite(sun)
    pv_sum, sun_sum = (rolling(np.where(both, v, 0), RATIO_HOURS * H, "sum") for v in (y, sun))
    pv_day, sun_day = (rolling(np.where(both, v, 0), 24 * H, "sum") for v in (y, sun))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        mean_1h = rolling(y, H, "mean")
        now = {
            "pv_now": y[i - 1],
            "pv_mean_1h": mean_1h[i - 1],
            "pv_mean_3h": rolling(y, 3 * H, "mean")[i - 1],
            "k_pv_now": np.clip(ratio(mean_1h[i - 1], rolling(clear_pv, H, "mean")[i - 1], floor=0.05), 0, 1.5),
            "ratio_24h": ratio(pv_day[i - 1], sun_day[i - 1], floor=0.5 * H),
            "ratio_3d": ratio(pv_sum[i - 1], sun_sum[i - 1], floor=1.0 * H),
            "sun_now": sun[i - 1],
            "temp_now": data["temp"][i - 1],
            "k_sun_now": np.clip(
                ratio(rolling(sun, H, "mean")[i - 1], rolling(clear_sun, H, "mean")[i - 1], floor=0.01), 0, 1.5
            ),
        }
        days = np.stack([y[starts - d * DAY] for d in range(1, 8)])
        temp_ahead, sun_ahead = forecast_columns(i)
        weather = {}
        for suffix, temp_target, sun_target in [
            ("forecast", temp_ahead, sun_ahead),
            ("measured", data["temp"][starts], sun[starts]),
        ]:
            weather |= {
                f"sun_target_{suffix}": sun_target,
                f"temp_target_{suffix}": temp_target,
                f"k_sun_target_{suffix}": np.clip(ratio(sun_target, clear_sun[starts], floor=0.01), 0, 1.5),
                f"sun_window_{suffix}": around(sun_target),
                f"sun_horizon_mean_{suffix}": np.repeat(np.nanmean(sun_target, axis=1, keepdims=True), LEADS, axis=1),
            }
        target = {
            "sun_elevation": elevation[starts],
            "sun_azimuth": azimuth[starts],
            "clear_pv_target": clear_pv[starts],
            "clear_sun_target": clear_sun[starts],
            "yesterday": days[0],
            "mean_7d": np.nanmean(days, axis=0),
            **weather,
            "physical": sun_ahead * now["ratio_3d"][:, None],
            "physical_measured": sun[starts] * now["ratio_3d"][:, None],
            "smart_persistence": clear_pv[starts] * np.nan_to_num(now["k_pv_now"], nan=1.0)[:, None],
            "hour": np.asarray(local.hour)[starts],
        }
    rows = pd.DataFrame(
        {
            "issue": np.repeat(i, LEADS),
            "target": starts.ravel(),
            "lead": np.tile(np.arange(1, LEADS + 1), len(i)).astype(float),
            "y": y[starts].ravel(),
            **{name: np.repeat(values, LEADS) for name, values in now.items()},
            **{name: values.ravel() for name, values in target.items()},
        }
    )
    return rows[rows["y"].notna()].copy()


def heat_pump_rows(series, grid, timezone, forecast, h, hours_ahead, issues, in_event, intervals=None):
    """notebooks/heat_pump/02 (h = 1) and 03 (h = 4), without the per-sensor inputs of the NIST rooms."""
    H, LEADS, PATH_HOURS = h, hours_ahead * h, 6  # noqa: N806
    local = grid.tz_convert(timezone)
    hour_of_day = np.asarray(local.hour + local.minute / 60)
    back = local_back_table(grid, timezone, range(1, 8))

    def rolling(a, hours, how):
        w = int(hours * H)
        return getattr(pd.Series(a).rolling(w, min_periods=max(1, w // 2)), how)().to_numpy()

    def earlier_day(a, starts, days, issues):
        lagged = back[days][starts]
        lagged = np.where(lagged + 1 <= issues[:, None], lagged, -1)
        return np.where(lagged >= 0, a[np.maximum(lagged, 0)], np.nan)

    def forecast_columns(issues):
        return forecast["temp_forecast"][issues], forecast["sun_forecast"][issues]

    local_weekday = np.asarray(local.day_of_week)
    local_month = np.asarray(local.month, dtype=float)
    local_day_of_year = np.asarray(local.day_of_year, dtype=float)
    data = series
    i = issues
    starts = i[:, None] + np.arange(LEADS)[None, :]
    y = data["target"]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        now = {
            "mean_1h": rolling(y, 1, "mean")[i - 1],
            "mean_3h": rolling(y, 3, "mean")[i - 1],
            "mean_6h": rolling(y, 6, "mean")[i - 1],
            "mean_24h": rolling(y, 24, "mean")[i - 1],
            "std_3h": rolling(y, 3, "std")[i - 1],
            "max_3h": rolling(y, 3, "max")[i - 1],
            "trend_1h": rolling(y, 1, "mean")[i - 1] - rolling(y, 1, "mean")[i - 1 - H],
            "temp_now": data["temp"][i - 1],
            "temp_mean_24h": rolling(data["temp"], 24, "mean")[i - 1],
            "sun_now": data["sun"][i - 1],
            "thermostat_now": data["thermostat"][i - 1],
            "house_now": data["house"][i - 1],
            "humidity_now": data["humidity"][i - 1],
        }
        if H > 1:
            now["last"] = y[i - 1]
        if intervals is not None:
            grid_seconds = (grid - pd.Timestamp("1970-01-01", tz="UTC")).total_seconds().to_numpy()
            state, since = alarm_features(intervals, grid_seconds[i])
            now["armed_now"], now["since_change"] = state, since
        days = np.stack([earlier_day(y, starts, d, i) for d in range(1, 8)])
        temp, sun = forecast_columns(i)
        history = np.stack([data["temp"][i - k] for k in range(PATH_HOURS * H, 0, -1)], axis=1)
        temp_yesterday, sun_yesterday = earlier_day(data["temp"], starts, 1, i), earlier_day(data["sun"], starts, 1, i)
        weather = {}
        for suffix, temp_ahead, sun_ahead in [
            ("forecast", temp, sun),
            ("measured", data["temp"][starts], data["sun"][starts]),
        ]:
            windows = np.lib.stride_tricks.sliding_window_view(
                np.concatenate([history, temp_ahead], axis=1), PATH_HOURS * H, axis=1
            )[:, 1:]
            weather |= {
                f"temp_vs_yesterday_{suffix}": temp_ahead - temp_yesterday,
                f"sun_vs_yesterday_{suffix}": sun_ahead - sun_yesterday,
                f"temp_vs_now_{suffix}": temp_ahead - data["temp"][i - 1][:, None],
                f"temp_path_{suffix}": np.nanmean(windows, axis=2),
                f"temp_horizon_mean_{suffix}": np.repeat(np.nanmean(temp_ahead, axis=1, keepdims=True), LEADS, axis=1),
                f"temp_horizon_min_{suffix}": np.repeat(np.nanmin(temp_ahead, axis=1, keepdims=True), LEADS, axis=1),
                f"temp_horizon_max_{suffix}": np.repeat(np.nanmax(temp_ahead, axis=1, keepdims=True), LEADS, axis=1),
            }
        target = {
            "yesterday": days[0],
            "two_days_ago": days[1],
            "mean_7d": np.nanmean(days, axis=0),
            "temp_target_measured": data["temp"][starts],
            "sun_target_measured": data["sun"][starts],
            "temp_target_forecast": temp,
            "sun_target_forecast": sun,
            "temp_yesterday": temp_yesterday,
            "sun_yesterday": sun_yesterday,
            **weather,
            "hour": hour_of_day[starts],
            "hour_sin": np.sin(2 * np.pi * hour_of_day[starts] / 24),
            "hour_cos": np.cos(2 * np.pi * hour_of_day[starts] / 24),
            "month": local_month[starts],
            "day_of_year": local_day_of_year[starts],
            "dow": local_weekday[starts],
            "weekend": (local_weekday[starts] >= 5).astype(float),
        }
    rows = pd.DataFrame(
        {
            "issue": np.repeat(i, LEADS),
            "target": starts.ravel(),
            "lead": np.tile(np.arange(1, LEADS + 1), len(i)).astype(float),
            "y": y[starts].ravel(),
            **{name: np.repeat(values, LEADS) for name, values in now.items()},
            **{name: values.ravel() for name, values in target.items()},
        }
    )
    return rows[rows["y"].notna() & ~in_event[rows["issue"].to_numpy() - 1]].copy()


def optimizer_thermal(processed):
    """notebooks/optimizer/01, sections 1 and 2: the thermal model of the plan and the limits of the heat pump.

    Returns the notebook's coefficients, slopes and limits with the hourly arrays they were fitted on."""
    local, warm_c, cool_ref, heat_ref, running_kw, backup_c = "America/New_York", 15.0, 25.0, 5.0, 0.15, 0.0
    sub = pd.read_parquet(processed / "All-Subsystems-15min.parquet")

    def kw(column):
        return (sub[column].interpolate(limit=8, limit_direction="both").fillna(0) / 1000).to_numpy()

    hp_true = kw("HVAC_HeatPumpIndoorUnitPower") + kw("HVAC_HeatPumpOutdoorUnitPower")
    dehum_measured = kw("HVAC_DehumidifierPower")
    inputs = pd.read_parquet(processed / "Dehumidifier-inputs-hour.parquet")
    hours_local = inputs.index.tz_convert(local)
    hour_of_day = np.asarray(hours_local.hour, dtype=float)
    sin_h, cos_h = np.sin(2 * np.pi * hour_of_day / 24), np.cos(2 * np.pi * hour_of_day / 24)
    temp_true = inputs["temp_in_c"].to_numpy()
    present_true = inputs["present"].to_numpy(bool)
    obs = pd.read_parquet(processed / "Consumption-hour-observations.parquet", columns=["OutEnv_OutdoorAmbTemp"])
    t_out_true = obs["OutEnv_OutdoorAmbTemp"].interpolate(limit_direction="both").to_numpy()
    sun_true = np.nan_to_num(pd.read_parquet(processed / "Weather-hour.parquet")["insolation"].to_numpy())
    hp_hour = hp_true.reshape(-1, 4).mean(axis=1)
    warm = pd.Series(t_out_true).rolling(24, min_periods=1).mean().to_numpy() > warm_c
    cool_meas, heat_meas = np.where(warm, hp_hour, 0), np.where(warm, 0, hp_hour)
    event = inputs["in_event"].to_numpy(bool)
    temp_known = np.where(event, np.nan, temp_true)
    occ = present_true.astype(float)
    thermal_x = np.column_stack(
        [t_out_true - temp_true, sun_true, cool_meas, heat_meas, occ, occ * sin_h, occ * cos_h, sin_h, cos_h]
        + [np.ones(len(sin_h))]
    )
    d_temp = np.append(temp_true[1:] - temp_true[:-1], np.nan)
    fit_rows = (
        np.isfinite(temp_known) & np.isfinite(np.append(temp_known[1:], np.nan)) & np.isfinite(thermal_x).all(axis=1)
    )
    dehum_hour = dehum_measured.reshape(-1, 4).mean(axis=1)
    thermal_x3 = np.column_stack([thermal_x[:, :4], dehum_hour, thermal_x[:, 4:]])
    slope_x = np.column_stack([cool_meas * (t_out_true - cool_ref), heat_meas * (t_out_true - heat_ref)])
    full_x = np.column_stack([thermal_x3, slope_x])
    coef_all, *_ = np.linalg.lstsq(full_x[fit_rows], d_temp[fit_rows], rcond=None)
    wrong = [k for k in (0, 1) if coef_all[len(coef_all) - 2 + k] < 0]
    if wrong:
        full_x[:, [thermal_x3.shape[1] + k for k in wrong]] = 0.0
        coef_all, *_ = np.linalg.lstsq(full_x[fit_rows], d_temp[fit_rows], rcond=None)
        coef_all[[len(coef_all) - 2 + k for k in wrong]] = 0.0
    hp_running = hp_hour > running_kw
    rises = np.diff(hp_hour)
    limits = {
        "standby_kw": float(np.median(hp_hour[~hp_running])),
        "min_kw": float(np.percentile(hp_hour[hp_running], 5)),
        "compressor_kw": float(np.percentile(hp_hour[hp_running & (t_out_true >= backup_c)], 99)),
        "rise_kw": float(np.percentile(rises[rises > 0], 99)),
    }
    arrays = {
        "temp": temp_true,
        "t_out": t_out_true,
        "sun": sun_true,
        "hp_kw": hp_hour,
        "dehum_kw": dehum_hour,
        "occupied": occ,
        "local_hour": hour_of_day,
        "excluded": event,
    }
    return coef_all[:-2], coef_all[-2:], limits, arrays


def flexible_humidity(processed):
    """notebooks/flexible/01, section 8: the humidity model, the dehumidifier's power and the hourly arrays."""
    indoor, outdoor, dehumidifier = (
        "HVAC_HeatPumpIndoorUnitPower",
        "HVAC_HeatPumpOutdoorUnitPower",
        "HVAC_DehumidifierPower",
    )
    rooms = [
        "IndEnv_RoomTempKitchenTemp",
        "IndEnv_RoomTempDRTemp",
        "IndEnv_RoomTempLRTemp",
        "IndEnv_RoomTempBR4Temp",
        "IndEnv_RoomTempBA1Temp",
        "IndEnv_RoomTempWDTemp",
        "IndEnv_RoomTempMBATemp",
        "IndEnv_RoomTempMBRTemp",
        "IndEnv_RoomTempBR2Temp",
        "IndEnv_RoomTempBR3Temp",
        "IndEnv_RoomTempBA2Temp",
    ]
    humidity = [
        "IndEnv_KitchenRH",
        "IndEnv_LivingRmRH",
        "IndEnv_MastBedRmRH",
        "IndEnv_Bedroom3RH",
        "IndEnv_Bedroom2RH",
        "IndEnv_MBARH",
    ]
    events = [
        ("2015-02-05 17:59", "2015-02-06 12:00"),
        ("2015-05-30 12:00", "2015-06-01 18:00"),
        ("2016-01-25 20:59", "2016-01-26 12:04"),
    ]
    local, warm_c, p_hpa = "America/New_York", 15.0, 1013.25
    hourly = pd.read_parquet(
        processed / "Consumption-hour-observations.parquet",
        columns=[indoor, outdoor, dehumidifier, "OutEnv_OutdoorAmbTemp", *rooms, *humidity],
    )
    weather = pd.read_parquet(processed / "Weather-hour.parquet")
    hours = pd.DatetimeIndex(hourly.index.tz_convert("UTC"), freq=None)
    in_event = np.zeros(len(hours), dtype=bool)
    for start, end in events:
        in_event |= (hours >= pd.Timestamp(start, tz=local)) & (hours <= pd.Timestamp(end, tz=local))

    def known(v):
        return np.where(in_event, np.nan, np.asarray(v, dtype=float))

    def saturation(t):
        return 6.112 * np.exp(17.62 * t / (243.12 + t))

    def ratio(vapour):
        return 622 * vapour / (p_hpa - vapour)

    dehum = known(hourly[dehumidifier] / 1000)
    hp_kw = known((hourly[indoor] + hourly[outdoor]) / 1000)
    temp_in = known(hourly[rooms].mean(axis=1))
    rh_raw = hourly[humidity].mean(axis=1)
    rh_in = known(rh_raw * 100 if rh_raw.median() < 1.5 else rh_raw)
    w_measured = ratio(rh_in / 100 * saturation(temp_in))
    w_in = pd.Series(w_measured).interpolate(limit_direction="both").to_numpy()
    w_out = ratio(
        saturation(
            pd.Series(weather["outdoor_dewpoint"].to_numpy(dtype=float)).interpolate(limit_direction="both").to_numpy()
        )
    )
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    middle = (hours - epoch).total_seconds().to_numpy() + 1800
    absences = pd.read_csv(processed / "Occupant-absences.csv")
    leave = (pd.to_datetime(absences["leave_utc"], utc=True) - epoch).dt.total_seconds().to_numpy()
    back = (pd.to_datetime(absences["return_utc"], utc=True) - epoch).dt.total_seconds().to_numpy()
    away = np.zeros(len(hours), dtype=bool)
    for a, b in zip(leave, back, strict=True):
        away |= (middle >= a) & (middle < b)
    hour_of_day = np.asarray(hours.tz_convert(local).hour, dtype=float)
    warm = (
        pd.Series(hourly["OutEnv_OutdoorAmbTemp"].to_numpy(dtype=float)).rolling(24, min_periods=12).mean().to_numpy()
        > warm_c
    )
    hp = np.nan_to_num(hp_kw)
    sin_h, cos_h = np.sin(2 * np.pi * hour_of_day / 24), np.cos(2 * np.pi * hour_of_day / 24)
    occupied = (~away).astype(float)
    design = np.column_stack(
        [w_out - w_in, np.nan_to_num(dehum), np.where(warm, hp, 0), np.where(warm, 0, hp), occupied]
        + [occupied * sin_h, occupied * cos_h, sin_h, cos_h, np.ones(len(hours))]
    )
    change = np.append(w_in[1:] - w_in[:-1], np.nan)
    valid = (
        np.isfinite(w_measured)
        & np.isfinite(np.append(w_measured[1:], np.nan))
        & np.isfinite(dehum)
        & np.isfinite(hp_kw)
        & np.isfinite(design).all(axis=1)
    )
    coefficients, *_ = np.linalg.lstsq(design[valid], change[valid], rcond=None)
    threshold = max(0.1 * np.nanquantile(dehum, 0.995), 5 * np.nanquantile(dehum, 0.1))
    running = np.isfinite(dehum) & (dehum >= threshold)
    arrays = {
        "temp": temp_in,
        "rh": rh_in,
        "w_out": w_out,
        "warm": warm,
        "dehum_kw": dehum,
        "hp_kw": hp_kw,
        "occupied": occupied,
        "local_hour": hour_of_day,
    }
    return coefficients, float(np.median(dehum[running])), arrays
