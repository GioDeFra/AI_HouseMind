"""Inputs of the forecast models, the same in the study notebooks and in the services (D-55).

One module builds every input of the NIST study: the notebooks in ``notebooks/non_controllable``,
``notebooks/pv`` and ``notebooks/heat_pump`` import it, and the forecaster and the trainer call the same
functions, so a feature added to the study exists in production at once.

Each feature declares the data it needs (``needs``). A feature exists only when the home has those data, from
any sensor the data contract maps to the same quantity; otherwise it is left out and the model is trained
without it. The list of the features a model was trained with, and ``FEATURES_VERSION``, are stored with the
model, and a model is never used with other inputs (HOUSE-82).

The inputs are computed on a regular grid of intervals (1 hour for the 24 h models, 15 minutes for the 2 h
ones). An issue position ``i`` is the start of the interval the forecast is made at: values at ``i - 1`` and
before have ended, so they are known (T3). Only the weather forecasts read beyond ``i``, and only forecasts
already issued at ``i``. The calendar and the routine are read on the home's local clock (D-18).
"""

import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np

HOUR = timedelta(hours=1)
# Raise the version whenever a feature changes meaning without changing name: models trained before stop
# being used and a new training is asked (HOUSE-82).
FEATURES_VERSION = 2
HORIZONS = {"24h": 1, "2h": 4}  # intervals per hour of each horizon
HOURS_AHEAD = {"24h": 24, "2h": 2}
KINDS = ("consumption", "pv", "heat_pump")

# What a feature can need. "target" is the quantity forecast; the calendar is always known.
SOURCES = {
    "target": "the quantity forecast",
    "calendar": "the local clock of the home",
    "holidays": "the public holidays of the home's country",
    "site": "latitude and longitude of the home, for the position of the sun",
    "weather": "weather forecasts (Open-Meteo, live or from the archive, D-62)",
    "irradiance": "irradiance of the intervals that have ended",
    "outdoor_temperature": "outdoor temperature of the intervals that have ended",
    "indoor_temperature": "indoor temperature, the thermostat room",
    "indoor_humidity": "indoor relative humidity",
    "rooms": "several indoor temperatures, averaged",
    "presence": "an alarm or presence source operated by the people at home (D-41)",
    # and "extra:<name>": a sensor the user added, whose inputs the study keeps only if they help (HOUSE-109)
}
# The inputs of each extra sensor: its last value, its means over 3 and 24 hours, its value a day before; all of
# intervals that have ended by the issue time.
EXTRA_TRANSFORMS = ("now", "mean_3h", "mean_24h", "yesterday")


@dataclass(frozen=True)
class Feature:
    name: str
    needs: frozenset


def feature(name, *needs):
    return Feature(name, frozenset(needs or ("target",)))


# --- non-controllable consumption (notebooks/non_controllable/01 and 02) ---------------------------------------
CONSUMPTION_CALENDAR = [
    feature("hour", "calendar"),
    feature("hour_sin", "calendar"),
    feature("hour_cos", "calendar"),
    feature("dow", "calendar"),
    feature("weekend", "calendar"),
    feature("holiday", "calendar", "holidays"),
]
CONSUMPTION_RECENT_2H = ["last", "std_1h", "max_1h", "trend_15m"]  # only on 15-minute data
CONSUMPTION_RECENT = [
    "last",
    "last_1h",
    "last_24h",
    "min_24h",
    "std_1h",
    "std_3h",
    "max_1h",
    "trend_15m",
    "trend_1h",
    "now_vs_usual",
    *[f"hour_lag_{k}" for k in range(2, 25)],
]
CONSUMPTION_ROUTINE = [
    "yesterday",
    *[f"same_hour_{d}d" for d in range(2, 7)],
    "last_week",
    "mean_7d",
    "median_14d",
    "p25_14d",
    "p75_14d",
    "weekday_4w_mean",
    "weekday_4w_median",
]
ALARM = [feature("armed_now", "presence"), feature("since_change", "presence")]

# --- PV production (notebooks/pv/03 and 04) --------------------------------------------------------------------
PV = [
    feature("sun_elevation", "site"),
    feature("sun_azimuth", "site"),
    feature("clear_pv_target"),
    feature("clear_sun_target", "irradiance"),
    feature("pv_now"),
    feature("pv_mean_1h"),
    feature("pv_mean_3h"),
    feature("k_pv_now"),
    feature("ratio_24h", "target", "irradiance"),
    feature("ratio_3d", "target", "irradiance"),
    feature("yesterday"),
    feature("mean_7d"),
    feature("sun_now", "irradiance"),
    feature("k_sun_now", "irradiance"),
    feature("temp_now", "outdoor_temperature"),
    feature("sun_target_forecast", "weather"),
    feature("temp_target_forecast", "weather"),
    feature("k_sun_target_forecast", "weather", "irradiance"),
    feature("sun_window_forecast", "weather"),
    feature("sun_horizon_mean_forecast", "weather"),
]
# Starting points of the residual of each group of leads, with the data each one needs.
PV_ANCHORS = {
    "physical": frozenset({"target", "weather", "irradiance"}),
    "smart_persistence": frozenset({"target"}),
    "yesterday": frozenset({"target"}),
}

# --- heat pump (notebooks/heat_pump/02 and 03) ------------------------------------------------------------------
HEAT_PUMP = [
    feature("hour", "calendar"),
    feature("hour_sin", "calendar"),
    feature("hour_cos", "calendar"),
    feature("month", "calendar"),
    feature("day_of_year", "calendar"),
    feature("last"),
    feature("mean_1h"),
    feature("mean_3h"),
    feature("mean_6h"),
    feature("mean_24h"),
    feature("std_3h"),
    feature("max_3h"),
    feature("trend_1h"),
    feature("yesterday"),
    feature("two_days_ago"),
    feature("mean_7d"),
    feature("temp_now", "outdoor_temperature"),
    feature("temp_mean_24h", "outdoor_temperature"),
    feature("sun_now", "irradiance"),
    feature("thermostat_now", "indoor_temperature"),
    feature("house_now", "rooms"),
    feature("humidity_now", "indoor_humidity"),
    *ALARM,
    feature("temp_target_forecast", "weather"),
    feature("sun_target_forecast", "weather"),
    feature("temp_yesterday", "outdoor_temperature"),
    feature("sun_yesterday", "irradiance"),
    feature("temp_vs_yesterday_forecast", "weather", "outdoor_temperature"),
    feature("sun_vs_yesterday_forecast", "weather", "irradiance"),
    feature("temp_vs_now_forecast", "weather", "outdoor_temperature"),
    feature("temp_path_forecast", "weather", "outdoor_temperature"),
    feature("temp_horizon_mean_forecast", "weather"),
    feature("temp_horizon_min_forecast", "weather"),
    feature("temp_horizon_max_forecast", "weather"),
]
HEAT_PUMP_ANCHORS = {
    "last": frozenset({"target"}),
    "mean_1h": frozenset({"target"}),
    "yesterday": frozenset({"target"}),
}
SEASON_INPUTS = ["month", "day_of_year"]  # used by a model only with two years of training rows

# Settings of the study, kept here so that the notebooks and the services read the same values.
CLEAR_DAYS = 15  # clear sky: the highest value at the same time over the previous days
NIGHT_LEVEL = 0.005  # kW/m²: below this clear-sky irradiance the interval counts as night
RATIO_HOURS = 72  # recent efficiency: production over irradiance in the last 3 days
PATH_HOURS = 6  # hours of temperature leading to the target
LEAD_GROUPS = {"24h": [(1, 1), (2, 3), (4, 6), (7, 12), (13, 24)], "2h": [(1, 1), (2, 2), (3, 4), (5, 8)]}
PV_WINDOW = {"24h": 3, "2h": 5}  # intervals of forecast irradiance averaged around the target
MAX_SINCE_H = 48  # "hours since" the last change of the alarm stops here


def catalogue(kind, horizon):
    """Every feature of a model, in order, whatever the home has."""
    if kind == "consumption":
        recent = [n for n in CONSUMPTION_RECENT if horizon == "2h" or n not in CONSUMPTION_RECENT_2H]
        names = [*recent, *CONSUMPTION_ROUTINE]
        return [feature("lead", "calendar"), *CONSUMPTION_CALENDAR, *[feature(n) for n in names], *ALARM]
    if kind == "pv":
        return [feature("lead", "calendar"), *PV]
    if kind == "heat_pump":
        return [feature("lead", "calendar"), *[f for f in HEAT_PUMP if f.name != "last" or horizon == "2h"]]
    raise ValueError(f"unknown kind {kind!r}")


def present(kind, horizon, sources):
    """Names of the features a home with ``sources`` has, in the catalogue's order (D-55).

    A heat pump model also reads every extra indoor sensor on its own (sources named ``indoor:<name>``, as the
    rooms of the NIST home): one input each, after the indoor means.
    """
    names = [f.name for f in catalogue(kind, horizon) if f.needs <= set(sources) | {"calendar"}]
    if kind == "heat_pump":
        rooms = [f"now_{s.split(':', 1)[1]}" for s in sources if s.startswith("indoor:")]
        # after the indoor humidity, else the sun, else the indoor trend; a home with none of them (no indoor
        # sensor and the weather left out) puts them at the end (HOUSE-160)
        anchor = next((n for n in ("humidity_now", "sun_now", "trend_1h") if n in names), None)
        after = names.index(anchor) + 1 if anchor else len(names)
        names[after:after] = rooms
    return names + extra_names(sources)


def extra_names(sources):
    """The inputs of every extra sensor among ``sources``, after all the others: without extras nothing changes."""
    found = sorted(s.split(":", 1)[1] for s in sources if s.startswith("extra:"))
    return [f"x_{name}_{how}" for name in found for how in EXTRA_TRANSFORMS]


def extra_rows(inputs, issue, h):
    """The extra inputs for rows issued at ``issue`` (positions, one per row), with ``h`` intervals an hour."""
    rows = {}
    last = np.asarray(issue) - 1  # the last interval ended by the issue time
    for source in inputs.series:
        if not source.startswith("extra:"):
            continue
        a, name = inputs.series[source], source.split(":", 1)[1]
        rows[f"x_{name}_now"] = at(a, last)
        rows[f"x_{name}_mean_3h"] = at(rolling_mean(a, 3 * h, h), last)
        rows[f"x_{name}_mean_24h"] = at(rolling_mean(a, 24 * h, 12 * h), last)
        rows[f"x_{name}_yesterday"] = at(a, last - 24 * h)
    return rows


def anchors(kind, sources, horizon="24h"):
    """Starting points of the residual a home with ``sources`` can use; the last interval only at 15 minutes."""
    found = {"pv": PV_ANCHORS, "heat_pump": HEAT_PUMP_ANCHORS}.get(kind, {})
    return [n for n, needs in found.items() if needs <= set(sources) and (n != "last" or horizon == "2h")]


def signature(kind, horizon, names):
    """What is stored with a model: version and the inputs it was trained with."""
    return {"version": FEATURES_VERSION, "kind": kind, "horizon": horizon, "names": list(names)}


# Kept for the code that still speaks of one signature: the 24 h consumption model of a home with no extra data.
FEATURES = present("consumption", "24h", {"target", "calendar"})
SIGNATURE = signature("consumption", "24h", FEATURES)
# Features watched for data drift (D-13), by kind: those that carry the home's behaviour and the weather.
DRIFT_FEATURES = {
    "consumption": ["scale", "last_24h", "yesterday", "now_vs_usual"],
    "pv": ["pv_mean_3h", "ratio_3d", "sun_target_forecast", "temp_target_forecast"],
    "heat_pump": ["mean_24h", "yesterday", "temp_target_forecast", "thermostat_now"],
}
# The typical level of the quantity, in kW, for the check of a sudden change (D-51); consumption features are
# divided by the mean of the last 7 days, so that mean itself is the level.
LEVEL_FEATURE = {"consumption": "scale", "pv": "yesterday", "heat_pump": "mean_24h"}


@dataclass
class Inputs:
    """The data of one home on a regular grid: what every feature is computed from.

    ``series`` holds ``target`` and any other measured source by name (kW, °C, %, kW/m²), NaN where missing.
    ``forecast`` holds the weather forecasts issued by each position, one column per lead from that position:
    ``temperature`` (°C) and ``irradiance`` (kW/m²). ``presence`` is a list of (start, end) intervals in UTC
    seconds of an alarm armed or the home empty. Times are UTC; ``tz`` gives the local clock.
    """

    start: datetime
    step: timedelta
    tz: object
    series: dict
    forecast: dict = field(default_factory=dict)
    holidays: set | None = None
    latitude: float | None = None
    longitude: float | None = None
    presence: np.ndarray | None = None
    excluded: np.ndarray | None = None  # intervals marked exceptional or faulty: no training row reads them
    measured_weather: bool = False  # also the "*_measured" columns of the study's upper limit
    local_clock: bool = True  # False: earlier days exactly 24 h back, the study's "Elapsed lags" version

    def __post_init__(self):
        self.n = len(self.series["target"])
        first = int(self.start.timestamp())
        self.seconds = first + np.arange(self.n, dtype=np.int64) * int(self.step.total_seconds())
        self.local = Local(self.seconds, self.tz, None if self.local_clock else int(timedelta(days=1) / self.step))

    def sources(self):
        """The sources these inputs hold, in the order of ``series`` (the order of the extra indoor sensors)."""
        found = ["target", "calendar", *(k for k in self.series if k != "target")]
        if self.forecast:
            found.append("weather")
        if self.holidays is not None:
            found.append("holidays")
        if self.latitude is not None and self.longitude is not None:
            found.append("site")
        if self.presence is not None:
            found.append("presence")
        return found

    def time(self, position):
        return datetime.fromtimestamp(int(self.seconds[0]) + int(position) * int(self.step.total_seconds()), UTC)

    def position(self, when):
        return int((when - self.start) // self.step)


class Local:
    """The local clock of each position: hour, weekday, date and the wall-clock time used by the routine."""

    def __init__(self, seconds, tz, elapsed_day=None):
        self.elapsed_day = elapsed_day
        offsets = np.array(
            [datetime.fromtimestamp(int(s), tz).utcoffset().total_seconds() for s in seconds], dtype=np.int64
        )
        self.wall = seconds + offsets
        days = self.wall // 86400
        self.hour = (self.wall % 86400) / 3600  # with the minutes, as hour + minute / 60
        self.dow = (days + 3) % 7  # 1 January 1970 was a Thursday; Monday = 0
        dates = days.astype("datetime64[D]")
        self.date = dates
        self.month = (dates.astype("datetime64[M]").astype(np.int64) % 12 + 1).astype(float)
        self.day_of_year = ((dates - dates.astype("datetime64[Y]")).astype(np.int64) + 1).astype(float)
        unique, first = np.unique(self.wall, return_index=True)  # the first of two repeated hours (autumn)
        self._wall_unique, self._wall_first = unique, first
        self._back = {}

    def back(self, days):
        """Position of the same local clock time ``days`` earlier; -1 if that time does not exist (spring)."""
        if self.elapsed_day is not None:
            positions = np.arange(len(self.wall)) - days * self.elapsed_day
            return np.where(positions >= 0, positions, -1)
        if days not in self._back:
            wanted = self.wall - days * 86400
            found = np.searchsorted(self._wall_unique, wanted)
            found = np.minimum(found, len(self._wall_unique) - 1)
            hit = self._wall_unique[found] == wanted
            self._back[days] = np.where(hit, self._wall_first[found], -1)
        return self._back[days]

    def holiday(self, holidays):
        days = {np.datetime64(d, "D") for d in holidays}
        return np.array([d in days for d in self.date], dtype=float)


# --- small helpers, with the semantics of the pandas calls of the notebooks ---------------------------------------


def at(a, idx):
    """a[idx], NaN where idx is outside the series."""
    idx = np.asarray(idx)
    inside = (idx >= 0) & (idx < len(a))
    return np.where(inside, a[np.clip(idx, 0, len(a) - 1)], np.nan)


@contextmanager
def quiet():
    """Missing data make empty means and divisions: expected, not worth a warning."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        yield


def rolling_mean(a, window, min_periods):
    """``pd.Series(a).rolling(window, min_periods).mean()`` for every position."""
    known = np.isfinite(a)
    total = np.concatenate([[0.0], np.cumsum(np.where(known, a, 0.0))])
    count = np.concatenate([[0], np.cumsum(known)])
    end = np.arange(1, len(a) + 1)
    begin = np.maximum(end - window, 0)
    n = count[end] - count[begin]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n >= min_periods, (total[end] - total[begin]) / np.maximum(n, 1), np.nan)


def rolling_sum(a, window, min_periods):
    known = np.isfinite(a)
    total = np.concatenate([[0.0], np.cumsum(np.where(known, a, 0.0))])
    count = np.concatenate([[0], np.cumsum(known)])
    end = np.arange(1, len(a) + 1)
    begin = np.maximum(end - window, 0)
    return np.where(count[end] - count[begin] >= min_periods, total[end] - total[begin], np.nan)


def window_at(a, positions, window):
    """Values of the ``window`` intervals ending at each position, newest first: shape (window, positions)."""
    return np.stack([at(a, positions - k) for k in range(window)])


def rolling_at(a, positions, window, min_periods, how):
    """A pandas rolling statistic (min, max, std with ddof 1) at the given positions only."""
    values = window_at(a, positions, window)
    count = np.isfinite(values).sum(axis=0)
    with quiet():
        if how == "min":
            result = np.nanmin(values, axis=0)
        elif how == "max":
            result = np.nanmax(values, axis=0)
        else:
            result = np.nanstd(values, axis=0, ddof=1)
    return np.where(count >= min_periods, result, np.nan)


def ratio(numerator, denominator, floor=1e-3):
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(denominator > floor, numerator / denominator, np.nan)


def past_maximum(values, day, days=CLEAR_DAYS):
    """At each position, the highest value at the same time of day over the previous ``days`` days."""
    stacked = np.full((days, len(values)), np.nan)
    for d in range(1, days + 1):
        if d * day < len(values):
            stacked[d - 1, d * day :] = values[: -d * day]
    with quiet():
        return np.nanmax(stacked, axis=0)


def around(values, size):
    """Mean along the leads over ``size`` intervals centred on each target, shorter at the ends of the horizon."""
    padded = np.pad(np.nan_to_num(values), ((0, 0), (size // 2, size // 2)))
    counts = np.pad(np.isfinite(values).astype(float), ((0, 0), (size // 2, size // 2)))
    window = np.ones(size)
    total = np.apply_along_axis(lambda row: np.convolve(row, window, "valid"), 1, padded)
    count = np.apply_along_axis(lambda row: np.convolve(row, window, "valid"), 1, counts)
    return ratio(total, count, floor=0.5)


def alarm_features(intervals, seconds, max_hours=MAX_SINCE_H):
    """State at each time and hours since the last change that has already happened."""
    intervals = np.asarray(intervals, dtype=float).reshape(-1, 2)
    if not len(intervals):
        return np.zeros(len(seconds)), np.full(len(seconds), np.nan)
    starts, ends = intervals[:, 0], intervals[:, 1]
    last_start = np.searchsorted(starts, seconds, side="right") - 1
    armed = (last_start >= 0) & (seconds < ends[np.maximum(last_start, 0)])
    changes = np.sort(intervals.ravel())
    last_change = np.searchsorted(changes, seconds, side="right") - 1
    since = np.where(last_change >= 0, (seconds - changes[np.maximum(last_change, 0)]) / 3600, np.nan)
    return armed.astype(float), np.minimum(since, max_hours)


def sun_position(seconds, latitude, longitude):
    """Elevation and azimuth in degrees (azimuth from north, clockwise), NOAA's approximate formulas."""
    days = (seconds // 86400).astype("datetime64[D]")
    day_of_year = ((days - days.astype("datetime64[Y]")).astype(np.int64) + 1).astype(float)
    hours = (seconds % 86400) // 60 / 60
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
        np.degrees(np.arctan2(np.sin(hour_angle), np.cos(hour_angle) * np.sin(lat) - np.tan(declination) * np.cos(lat)))
        + 180
    )
    return 90 - np.degrees(zenith), azimuth % 360


def forecast_columns(inputs, issues, leads):
    """Forecast temperature and irradiance for every lead of the given issue positions (NaN where missing)."""
    found = []
    for name in ("temperature", "irradiance"):
        values = inputs.forecast.get(name)
        found.append(np.full((len(issues), leads), np.nan) if values is None else values[issues, :leads])
    return found


# --- the three kinds of model ---------------------------------------------------------------------------------------


def first_issue(kind, horizon):
    """First issue position with enough history behind it, as in the notebooks."""
    h = HORIZONS[horizon]
    return {"consumption": 168 * h, "pv": 24 * h * CLEAR_DAYS, "heat_pump": 168 * h}[kind]


def leads_of(kind, horizon):
    """Rows per issue: hours for consumption, intervals for PV and heat pump."""
    hours = HOURS_AHEAD[horizon]
    return hours if kind == "consumption" else hours * HORIZONS[horizon]


def table(kind, horizon, inputs, issues=None, training=True):
    """Feature table of every issue position: {column: array}, one row per issue and lead.

    Besides the features the home has, the table holds ``issue``, ``target`` (positions), ``y`` and what the
    model needs to turn its output into kW (``scale``, the anchors). With ``training`` only rows with a known
    target are kept, as in the notebooks; for a forecast every row is kept.
    """
    h = HORIZONS[horizon]
    leads = leads_of(kind, horizon)
    if issues is None:
        last = inputs.n - (HOURS_AHEAD[horizon] * h if kind == "consumption" else leads) + 1
        issues = np.arange(first_issue(kind, horizon), max(last, first_issue(kind, horizon)))
    issues = np.asarray(issues, dtype=np.int64)
    build = {"consumption": consumption_rows, "pv": pv_rows, "heat_pump": heat_pump_rows}[kind]
    rows = build(inputs, issues, h, leads, horizon)
    rows.update(extra_rows(inputs, rows["issue"], h))
    names = present(kind, horizon, inputs.sources())
    extra = {
        "consumption": ["scale", "y_norm"],
        "pv": [*PV_ANCHORS, "hour"],
        "heat_pump": ["hour", "dewpoint_now", "attic_now", "other_1h", "dow", "weekend"],
    }[kind]
    measured = [c for c in rows if c.endswith("_measured")]
    keep = ["issue", "target", "lead", "y", *names, *(c for c in extra if c in rows and c not in names), *measured]
    rows = {c: rows[c] for c in dict.fromkeys(keep) if c in rows}
    if training:
        mask = np.isfinite(rows["y"])
        if kind == "consumption":
            with np.errstate(invalid="ignore"):
                mask &= rows["scale"] > 0.05
        if inputs.excluded is not None:
            excluded = np.asarray(inputs.excluded, dtype=bool)
            mask &= ~(at(excluded.astype(float), rows["target"]) == 1)
            mask &= ~(at(excluded.astype(float), rows["issue"] - 1) == 1)
        rows = {c: v[mask] for c, v in rows.items()}
    return rows


def lagged_start(inputs, start, days, issue, h):
    """Same local clock time ``days`` earlier; -1 if that hour has not ended by the issue time."""
    lagged = inputs.local.back(days)[np.clip(start, 0, inputs.n - 1)]
    return np.where(lagged + h <= issue, lagged, -1)


def hour_mean(a, start, h):
    """Mean of the ``h`` intervals from each start (an hour); NaN where any start is outside the series."""
    with quiet():
        values = np.nanmean(np.stack([at(a, start + k) for k in range(h)]), axis=0)
    return np.where(start >= 0, values, np.nan)


def consumption_rows(inputs, issues, h, leads, horizon):
    """Non-controllable consumption: recent level and routine of the target hour, over the mean of 7 days."""
    y = inputs.series["target"]
    i = issues
    day, week = 24 * h, 168 * h
    starts = i[:, None] + h * np.arange(leads)[None, :]
    with quiet():
        scale = rolling_mean(y, week, week // 2)[np.maximum(i - 1, 0)]
        scale = np.where(i >= 1, scale, np.nan)
        recent = window_at(y, i - 1, 3 * h)
        now = {
            "last_1h": hour_mean(y, i - h, h),
            "last_24h": np.where(i >= 1, rolling_mean(y, day, day // 2)[np.maximum(i - 1, 0)], np.nan),
            "min_24h": rolling_at(y, i - 1, day, day // 2, "min"),
            "std_3h": np.nanstd(recent, axis=0),
        }
        if horizon == "2h":
            now["last"] = at(y, i - 1)
            now["std_1h"] = np.nanstd(recent[:h], axis=0)
            now["max_1h"] = np.nanmax(recent[:h], axis=0)
            now["trend_15m"] = at(y, i - 1) - at(y, i - 2)
        now["trend_1h"] = now["last_1h"] - hour_mean(y, i - 2 * h, h)
        usual = [hour_mean(y, lagged_start(inputs, i - h, d, i, h), h) for d in range(1, 8)]
        now["now_vs_usual"] = now["last_1h"] - np.nanmean(np.stack(usual), axis=0)
        for k in range(2, 25):
            now[f"hour_lag_{k}"] = hour_mean(y, i - h * k, h)
        same = np.stack([hour_mean(y, lagged_start(inputs, starts, d, i[:, None], h), h) for d in range(1, 15)])
        weekday = np.stack([hour_mean(y, lagged_start(inputs, starts, 7 * k, i[:, None], h), h) for k in range(1, 5)])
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
        hour = inputs.local.hour
        calendar = {
            "hour": hour,
            "hour_sin": np.sin(2 * np.pi * hour / 24),
            "hour_cos": np.cos(2 * np.pi * hour / 24),
            "dow": inputs.local.dow.astype(float),
            "weekend": (inputs.local.dow >= 5).astype(float),
        }
        if inputs.holidays is not None:
            calendar["holiday"] = inputs.local.holiday(inputs.holidays)
        target = np.stack([at(y, starts + k) for k in range(h)]).mean(axis=0)
        rows = {
            "issue": np.repeat(i, leads),
            "target": starts.ravel(),
            "lead": np.tile(np.arange(1, leads + 1), len(i)).astype(float),
            "scale": np.repeat(scale, leads),
            "y": target.ravel(),
            **{k: np.repeat(v / scale, leads) for k, v in now.items()},
            **{k: (v / scale[:, None]).ravel() for k, v in target_hour.items()},
            **{k: at(v, starts).ravel() for k, v in calendar.items()},
        }
        if inputs.presence is not None:
            armed, since = alarm_features(inputs.presence, inputs.seconds[np.clip(i, 0, inputs.n - 1)].astype(float))
            rows["armed_now"], rows["since_change"] = np.repeat(armed, leads), np.repeat(since, leads)
        rows["y_norm"] = rows["y"] / rows["scale"]
    return rows


def pv_rows(inputs, issues, h, leads, horizon):
    """PV production: sun position, clear sky, recent efficiency and the irradiance forecast."""
    i = issues
    day = 24 * h
    starts = i[:, None] + np.arange(leads)[None, :]
    y = inputs.series["target"]
    nan = np.full(inputs.n, np.nan)
    sun, temp = inputs.series.get("irradiance", nan), inputs.series.get("outdoor_temperature", nan)
    clear_pv, clear_sun = past_maximum(y, day), past_maximum(sun, day)
    both = np.isfinite(y) & np.isfinite(sun)
    ratio_window = RATIO_HOURS * h
    pv_sum = rolling_sum(np.where(both, y, 0), ratio_window, max(1, ratio_window // 2))
    sun_sum = rolling_sum(np.where(both, sun, 0), ratio_window, max(1, ratio_window // 2))
    pv_day = rolling_sum(np.where(both, y, 0), day, max(1, day // 2))
    sun_day = rolling_sum(np.where(both, sun, 0), day, max(1, day // 2))
    last = np.maximum(i - 1, 0)
    with quiet():
        mean_1h = rolling_mean(y, h, max(1, h // 2))
        now = {
            "pv_now": at(y, i - 1),
            "pv_mean_1h": mean_1h[last],
            "pv_mean_3h": rolling_mean(y, 3 * h, max(1, 3 * h // 2))[last],
            "k_pv_now": np.clip(ratio(mean_1h[last], rolling_mean(clear_pv, h, max(1, h // 2))[last], 0.05), 0, 1.5),
            "ratio_24h": ratio(pv_day[last], sun_day[last], floor=0.5 * h),
            "ratio_3d": ratio(pv_sum[last], sun_sum[last], floor=1.0 * h),
            "sun_now": at(sun, i - 1),
            "temp_now": at(temp, i - 1),
            "k_sun_now": np.clip(
                ratio(
                    rolling_mean(sun, h, max(1, h // 2))[last], rolling_mean(clear_sun, h, max(1, h // 2))[last], 0.01
                ),
                0,
                1.5,
            ),
        }
        days = np.stack([at(y, starts - d * day) for d in range(1, 8)])  # every one has ended
        temp_ahead, sun_ahead = forecast_columns(inputs, i, leads)
        paths = [("forecast", temp_ahead, sun_ahead)]
        if inputs.measured_weather:
            paths.append(("measured", at(temp, starts), at(sun, starts)))
        weather = {}
        for suffix, temp_target, sun_target in paths:
            weather |= {
                f"sun_target_{suffix}": sun_target,
                f"temp_target_{suffix}": temp_target,
                f"k_sun_target_{suffix}": np.clip(ratio(sun_target, at(clear_sun, starts), floor=0.01), 0, 1.5),
                f"sun_window_{suffix}": around(sun_target, PV_WINDOW[horizon]),
                f"sun_horizon_mean_{suffix}": np.repeat(np.nanmean(sun_target, axis=1, keepdims=True), leads, axis=1),
            }
        target = {
            "clear_pv_target": at(clear_pv, starts),
            "clear_sun_target": at(clear_sun, starts),
            "yesterday": days[0],
            "mean_7d": np.nanmean(days, axis=0),
            **weather,
            "physical": sun_ahead * now["ratio_3d"][:, None],
            "smart_persistence": at(clear_pv, starts) * np.nan_to_num(now["k_pv_now"], nan=1.0)[:, None],
            "hour": np.floor(at(inputs.local.hour, starts)),
        }
        if inputs.measured_weather:
            target["physical_measured"] = at(sun, starts) * now["ratio_3d"][:, None]
        if inputs.latitude is not None and inputs.longitude is not None:
            middle = inputs.seconds + (30 // h) * 60  # as the notebooks: half an hour, or 7 minutes at 15 minutes
            elevation, azimuth = sun_position(middle, inputs.latitude, inputs.longitude)
            target["sun_elevation"], target["sun_azimuth"] = at(elevation, starts), at(azimuth, starts)
    return {
        "issue": np.repeat(i, leads),
        "target": starts.ravel(),
        "lead": np.tile(np.arange(1, leads + 1), len(i)).astype(float),
        "y": at(y, starts).ravel(),
        **{name: np.repeat(values, leads) for name, values in now.items()},
        **{name: values.ravel() for name, values in target.items()},
    }


def heat_pump_rows(inputs, issues, h, leads, horizon):
    """Heat pump: its recent power, indoor and outdoor temperatures, and the temperature path ahead."""
    i = issues
    starts = i[:, None] + np.arange(leads)[None, :]
    y = inputs.series["target"]
    nan = np.full(inputs.n, np.nan)
    temp, sun = inputs.series.get("outdoor_temperature", nan), inputs.series.get("irradiance", nan)
    last = np.maximum(i - 1, 0)

    def roll(a, hours):
        window = int(hours * h)
        return rolling_mean(a, window, max(1, window // 2))

    def earlier_day(a, days):
        lagged = inputs.local.back(days)[np.clip(starts, 0, inputs.n - 1)]
        lagged = np.where(lagged + 1 <= i[:, None], lagged, -1)
        return np.where(lagged >= 0, a[np.maximum(lagged, 0)], np.nan)

    with quiet():
        r1 = roll(y, 1)
        now = {
            "mean_1h": r1[last],
            "mean_3h": roll(y, 3)[last],
            "mean_6h": roll(y, 6)[last],
            "mean_24h": roll(y, 24)[last],
            "std_3h": rolling_at(y, i - 1, 3 * h, max(1, 3 * h // 2), "std"),
            "max_3h": rolling_at(y, i - 1, 3 * h, max(1, 3 * h // 2), "max"),
            "trend_1h": r1[last] - at(r1, i - 1 - h),
            "temp_now": at(temp, i - 1),
            "temp_mean_24h": roll(temp, 24)[last],
            "sun_now": at(sun, i - 1),
        }
        for name, source in (("thermostat_now", "indoor_temperature"), ("house_now", "rooms")):
            if source in inputs.series:
                now[name] = at(inputs.series[source], i - 1)
        if "indoor_humidity" in inputs.series:
            now["humidity_now"] = at(inputs.series["indoor_humidity"], i - 1)
        for name, values in inputs.series.items():
            if name.startswith("indoor:"):
                now[f"now_{name.split(':', 1)[1]}"] = at(values, i - 1)
        # inputs the study looked at and left out of the final model (EXTRA in the notebooks)
        for name, source in (("dewpoint_now", "dewpoint"), ("attic_now", "attic")):
            if source in inputs.series:
                now[name] = at(inputs.series[source], i - 1)
        if "other_loads" in inputs.series:
            now["other_1h"] = roll(inputs.series["other_loads"], 1)[last]
        if horizon == "2h":
            now["last"] = at(y, i - 1)
        if inputs.presence is not None:
            seconds = inputs.seconds[np.clip(i, 0, inputs.n - 1)].astype(float)
            now["armed_now"], now["since_change"] = alarm_features(inputs.presence, seconds)
        days = np.stack([earlier_day(y, d) for d in range(1, 8)])
        temp_ahead, sun_ahead = forecast_columns(inputs, i, leads)
        path = PATH_HOURS * h
        history = np.stack([at(temp, i - k) for k in range(path, 0, -1)], axis=1)
        temp_yesterday, sun_yesterday = earlier_day(temp, 1), earlier_day(sun, 1)
        paths = [("forecast", temp_ahead, sun_ahead)]
        if inputs.measured_weather:
            paths.append(("measured", at(temp, starts), at(sun, starts)))
        weather = {}
        for suffix, temp_target, sun_target in paths:
            # windows end at each target: the measured past first, then the values ahead
            windows = np.lib.stride_tricks.sliding_window_view(
                np.concatenate([history, temp_target], axis=1), path, axis=1
            )[:, 1:]
            weather |= {
                f"temp_target_{suffix}": temp_target,
                f"sun_target_{suffix}": sun_target,
                f"temp_vs_yesterday_{suffix}": temp_target - temp_yesterday,
                f"sun_vs_yesterday_{suffix}": sun_target - sun_yesterday,
                f"temp_vs_now_{suffix}": temp_target - at(temp, i - 1)[:, None],
                f"temp_path_{suffix}": np.nanmean(windows, axis=2),
                f"temp_horizon_mean_{suffix}": np.repeat(np.nanmean(temp_target, axis=1, keepdims=True), leads, axis=1),
                f"temp_horizon_min_{suffix}": np.repeat(np.nanmin(temp_target, axis=1, keepdims=True), leads, axis=1),
                f"temp_horizon_max_{suffix}": np.repeat(np.nanmax(temp_target, axis=1, keepdims=True), leads, axis=1),
            }
        hour = at(inputs.local.hour, starts)
        target = {
            "yesterday": days[0],
            "two_days_ago": days[1],
            "mean_7d": np.nanmean(days, axis=0),
            "temp_yesterday": temp_yesterday,
            "sun_yesterday": sun_yesterday,
            **weather,
            "hour": hour,
            "hour_sin": np.sin(2 * np.pi * hour / 24),
            "hour_cos": np.cos(2 * np.pi * hour / 24),
            "month": at(inputs.local.month, starts),
            "day_of_year": at(inputs.local.day_of_year, starts),
            "dow": at(inputs.local.dow.astype(float), starts),
            "weekend": (at(inputs.local.dow.astype(float), starts) >= 5).astype(float),
        }
    return {
        "issue": np.repeat(i, leads),
        "target": starts.ravel(),
        "lead": np.tile(np.arange(1, leads + 1), len(i)).astype(float),
        "y": at(y, starts).ravel(),
        **{name: np.repeat(values, leads) for name, values in now.items()},
        **{name: values.ravel() for name, values in target.items()},
    }


def matrix(rows, names):
    """The features of a table as a 2-D array in the given order (missing columns are NaN)."""
    n = len(rows["issue"])
    return np.column_stack([rows.get(name, np.full(n, np.nan)) for name in names]).astype(float)
