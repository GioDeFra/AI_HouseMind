"""Weather forecasts from Open-Meteo for the position of the home (D-04).

Every forecast is stored with the hour it was issued, so the models train on forecasts as they were known at
the time, not on the weather measured later (D-04, T3). Only the position leaves the home, rounded to about
a kilometre.
"""

import json
from datetime import UTC, datetime
from urllib.parse import urlencode
from urllib.request import urlopen

URL = "https://api.open-meteo.com/v1/forecast"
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
