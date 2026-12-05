"""Weather forecasts from Open-Meteo for the position of the home (D-04).

Every forecast is stored with the hour it was issued, so the models train on forecasts as they were known at
the time, not on the weather measured later (D-04, T3). Only the position leaves the home, rounded to about
a kilometre.

For the history from before HouseMind was installed (imported from Home Assistant or a CSV), the forecasts
come from Open-Meteo's archive of previous runs (D-62): ``<variable>_previous_day1`` is the forecast issued one
day before, the lead a 24-hour forecast of HouseMind has; the variable without suffix is the latest run for
that hour, which stands for the weather of the hours that have ended. The archive of the first hours of
each run (Historical Forecast API) is never used: it is almost the measured weather and would make the
models too confident (D-04). Where the archive has no value, the hour is stored empty.
"""

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from urllib.request import urlopen

URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
ARCHIVE_LEADS = {0: "", 1: "_previous_day1"}  # days before the hour the forecast was issued
ARCHIVE_SINCE = datetime(2021, 1, 1, tzinfo=UTC)  # nothing older is asked: the archive has little before
ARCHIVE_DAYS = 31  # days asked at once; also the size of one event
STALE_AFTER = timedelta(hours=3)  # a live forecast is fetched every hour: three missed, something is wrong
VARIABLES = {
    "shortwave_radiation": "irradiance_w_m2",  # mean of the hour before the time given
    "temperature_2m": "temperature_c",
    "cloud_cover": "cloud_cover",
    "relative_humidity_2m": "humidity",
}


def forecast_url(latitude, longitude, days=2):
    query = {
        "latitude": round(latitude, 2),
        "longitude": round(longitude, 2),
        "hourly": ",".join(VARIABLES),
        "forecast_days": days,
        "timeformat": "unixtime",
    }
    return f"{URL}?{urlencode(query)}"


def fetch_forecast(latitude, longitude, days=2, timeout_s=30, opener=urlopen):
    with opener(forecast_url(latitude, longitude, days), timeout=timeout_s) as response:
        return json.loads(response.read())


def forecast_rows(payload, issued_at):
    """Rows for the weather table: (issued_at, valid_at, irradiance, temperature, cloud cover, humidity)."""
    hourly = payload["hourly"]
    issued = issued_at.astimezone(UTC).isoformat(timespec="seconds")
    rows = []
    for i, t in enumerate(hourly["time"]):
        valid = datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")
        values = [hourly.get(name, [None] * len(hourly["time"]))[i] for name in VARIABLES]
        rows.append((issued, valid, *values))
    return rows


def store_forecast(db, rows):
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO weather (issued_at, valid_at, irradiance_w_m2, temperature_c, cloud_cover, humidity)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    return len(rows)


def last_issued(db):
    row = db.execute("SELECT MAX(issued_at) FROM weather").fetchone()
    return datetime.fromisoformat(row[0]) if row[0] else None


def live_issued(db):
    """When the newest live forecast was issued (the archive does not count), or None."""
    row = db.execute("SELECT MAX(issued_at) FROM weather WHERE archive = 0").fetchone()
    return datetime.fromisoformat(row[0]) if row[0] else None


def home_sources(config):
    """The sensors of the home as it is now: the readings of sensors it no longer has stay stored, but do not count."""
    return sorted({sensor.source for _, sensor in config.sensors.all()}) if config is not None else None


def of_home(sources):
    """SQL condition and parameters keeping the intervals of ``sources`` only; every sensor without them."""
    if sources is None:
        return "", []
    return f" AND sensor IN ({', '.join('?' * len(sources))})", list(sources)


def coverage(db, now, sources=None):
    """How much of the history has weather forecasts, and how fresh the live one is (HOUSE-144).

    The models learn hours without weather too, from the calendar alone, but worse: the user is told so.
    """
    where, params = of_home(sources)
    hours = {
        r[0]
        for r in db.execute(f"SELECT DISTINCT start FROM intervals WHERE resolution = '1h'{where}", params)  # noqa: S608
    }
    forecast = {r[0] for r in db.execute("SELECT DISTINCT valid_at FROM weather")}
    since = ARCHIVE_SINCE.isoformat(timespec="seconds")
    newest = live_issued(db)
    return {
        "hours": len(hours),
        "with_weather": len(hours & forecast),
        "before_archive": sum(1 for h in hours if h < since),
        "archive_since": ARCHIVE_SINCE.date().isoformat(),
        "archive_days_pending": len(archive_days_missing(db, now, sources)),
        "newest_issued": newest.isoformat(timespec="seconds") if newest else None,
        "stale": newest is not None and now - newest > STALE_AFTER,
    }


def hours_before_archive(first, last):
    """Whole hours from ``first`` to ``last`` (stored times) that the weather archive does not reach."""
    start, end = datetime.fromisoformat(first), datetime.fromisoformat(last)
    if start >= ARCHIVE_SINCE:
        return 0
    if end < ARCHIVE_SINCE:
        return int((end - start).total_seconds() // 3600) + 1
    return int((ARCHIVE_SINCE - start).total_seconds() // 3600)


def archive_url(latitude, longitude, first_day, last_day):
    hourly = [f"{name}{suffix}" for suffix in ARCHIVE_LEADS.values() for name in VARIABLES]
    query = {
        "latitude": round(latitude, 2),
        "longitude": round(longitude, 2),
        "hourly": ",".join(hourly),
        "start_date": first_day.isoformat(),
        "end_date": last_day.isoformat(),
        "timeformat": "unixtime",
    }
    return f"{ARCHIVE_URL}?{urlencode(query)}"


def fetch_archive(latitude, longitude, first_day, last_day, timeout_s=60, opener=urlopen):
    with opener(archive_url(latitude, longitude, first_day, last_day), timeout=timeout_s) as response:
        return json.loads(response.read())


def archive_rows(payload):
    """Rows for the weather table from the archive: one per hour and lead, each with its own issue time."""
    hourly = payload["hourly"]
    times = hourly["time"]
    rows = []
    for days, suffix in ARCHIVE_LEADS.items():
        columns = [hourly.get(f"{name}{suffix}") or [None] * len(times) for name in VARIABLES]
        for i, t in enumerate(times):
            valid = datetime.fromtimestamp(t, UTC)
            values = [column[i] for column in columns]
            if all(v is None for v in values):
                continue
            issued = (valid - timedelta(days=days)).isoformat(timespec="seconds")
            rows.append((issued, valid.isoformat(timespec="seconds"), *values))
    return rows


def store_archive(db, rows, days, fetched_at):
    """Store archive rows, marked as such, and remember the days asked (found or not)."""
    with db:
        db.executemany(
            "INSERT OR IGNORE INTO weather (issued_at, valid_at, irradiance_w_m2, temperature_c, cloud_cover,"
            " humidity, archive) VALUES (?, ?, ?, ?, ?, ?, 1)",
            rows,
        )
        db.executemany(
            "INSERT OR REPLACE INTO weather_archive (day, fetched_at) VALUES (?, ?)",
            [(d.isoformat(), fetched_at.isoformat(timespec="seconds")) for d in days],
        )
    return len(rows)


def archive_days_missing(db, now, sources=None):
    """Days of history with data but no live forecast and not yet asked to the archive, oldest first; with
    ``sources``, the data of those sensors only (a sensor the home no longer has asks for nothing, HOUSE-147)."""
    where, params = of_home(sources)
    query = f"SELECT MIN(start) FROM intervals WHERE resolution = '1h'{where}"  # noqa: S608 - placeholders only
    first_data = db.execute(query, params).fetchone()[0]
    if first_data is None:
        return []
    first_live = db.execute("SELECT MIN(issued_at) FROM weather WHERE archive = 0").fetchone()[0]
    end = datetime.fromisoformat(first_live) if first_live else now
    start = max(datetime.fromisoformat(first_data), ARCHIVE_SINCE)
    asked = {r[0] for r in db.execute("SELECT day FROM weather_archive")}
    days, day = [], start.date()
    while day <= min(end, now - timedelta(days=1)).date():
        if day.isoformat() not in asked:
            days.append(day)
        day += timedelta(days=1)
    return days
