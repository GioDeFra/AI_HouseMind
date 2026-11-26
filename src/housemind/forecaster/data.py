"""The forecaster's copy of the data, received with the connector's events (D-29)."""

from datetime import datetime

from housemind.common.times import utc_text


def store_series(db, event):
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO observations (quantity, start, kw) VALUES (?, ?, ?)",
            [(event.quantity, utc_text(p.start), p.kw) for p in event.points],
        )


def store_weather(db, event):
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO weather (issued_at, valid_at, irradiance_w_m2, temperature_c, cloud_cover, humidity)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    utc_text(event.issued_at),
                    utc_text(h.valid_at),
                    h.irradiance_w_m2,
                    h.temperature_c,
                    h.cloud_cover,
                    h.humidity,
                )
                for h in event.hours
            ],
        )


def has_data(db, quantity):
    return db.execute(
        "SELECT 1 FROM observations WHERE quantity = ? AND kw IS NOT NULL LIMIT 1", (quantity,)
    ).fetchone()


def observations(db, quantity):
    """{start: kW} of every hour received, missing hours included as None."""
    rows = db.execute("SELECT start, kw FROM observations WHERE quantity = ?", (quantity,)).fetchall()
    return {datetime.fromisoformat(r["start"]): r["kw"] for r in rows}


def weather_forecasts(db):
    """{valid_at: [(issued_at, irradiance, temperature, cloud cover), ...]} sorted by issue time."""
    found = {}
    for r in db.execute("SELECT * FROM weather ORDER BY issued_at"):
        found.setdefault(datetime.fromisoformat(r["valid_at"]), []).append(
            (datetime.fromisoformat(r["issued_at"]), r["irradiance_w_m2"], r["temperature_c"], r["cloud_cover"])
        )
    return found


def weather_known_at(forecasts, valid_at, issued_by):
    """The latest forecast for ``valid_at`` already issued at ``issued_by`` (T3), or None."""
    known = None
    for issued, *values in forecasts.get(valid_at, []):
        if issued > issued_by:
            break
        known = values
    return known
