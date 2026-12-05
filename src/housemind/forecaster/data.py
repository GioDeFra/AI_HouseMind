"""The forecaster's copy of the data, received with the connector's events (D-29)."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from housemind.common.holidays import holiday_dates
from housemind.common.holidays import known as known_country
from housemind.common.times import utc_text
from housemind.forecaster.features import Inputs


def device_quantity(device_id):
    """Name under which a device's own power is kept with the other series."""
    return f"device:{device_id}"


def store_series(db, event):
    """Hourly series in ``observations``, 15-minute ones in ``observations_fine`` (HOUSE-95); a device's own
    power as ``device:<id>`` (HOUSE-101)."""
    table_name = "observations" if event.resolution == "1h" else "observations_fine"
    quantity = event.quantity
    if event.quantity == "device":
        quantity = device_quantity(event.device)
    elif event.quantity in ("soc", "tank_temperature", "extra"):  # a device's state (HOUSE-108), an extra (HOUSE-109)
        quantity = f"{event.quantity}:{event.device}"
    with db:
        db.executemany(
            f"INSERT OR REPLACE INTO {table_name} (quantity, start, kw) VALUES (?, ?, ?)",  # noqa: S608 - one of two names
            [(quantity, utc_text(p.start), p.kw) for p in event.points],
        )


def store_weather(db, event):
    """Weather forecasts as received; archive ones never replace a forecast stored live (D-62)."""
    verb = "INSERT OR IGNORE" if event.archive else "INSERT OR REPLACE"
    with db:
        db.executemany(
            f"{verb} INTO weather (issued_at, valid_at, irradiance_w_m2, temperature_c, cloud_cover, humidity, archive)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    utc_text(h.issued_at or event.issued_at),
                    utc_text(h.valid_at),
                    h.irradiance_w_m2,
                    h.temperature_c,
                    h.cloud_cover,
                    h.humidity,
                    int(event.archive),
                )
                for h in event.hours
            ],
        )


def store_periods(db, event):
    """Every exceptional period and change in the home, as the connector sent them (D-61); return the changes
    not seen before, as (quantity, since)."""
    rows = [(p.kind, p.quantity, utc_text(p.start), utc_text(p.end)) for p in event.periods]
    with db:
        db.execute("DELETE FROM periods")
        db.executemany("INSERT INTO periods (kind, quantity, start, end) VALUES (?, ?, ?, ?)", rows)
    new = []
    for kind, quantity, start, _ in rows:
        if kind != "change" or quantity is None:
            continue
        with db:
            added = db.execute(
                "INSERT OR IGNORE INTO changes (quantity, since, seen_at) VALUES (?, ?, ?)",
                (quantity, start, utc_text(event.sent_at)),
            ).rowcount
        if added:
            new.append((quantity, datetime.fromisoformat(start)))
    return new


def exceptional(db, quantity=None):
    """[(start, end)] of the periods left out of training; for the heat pump also the periods it was managed by
    the plan, so its reference model never learns the plan's choices (D-67)."""
    kinds = ("exceptional", "managed") if quantity == "heat_pump" else ("exceptional",)
    rows = db.execute(
        f"SELECT start, end FROM periods WHERE kind IN ({','.join('?' * len(kinds))})",  # noqa: S608 - placeholders only
        kinds,
    ).fetchall()
    return [(datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])) for r in rows]


def since_change(db, quantity):
    """Start of the latest change in the home that touched ``quantity``, or None.

    A switch of the heat pump between forecast and managed puts it back on the baseline rule like any change,
    but does not cut its history: the days before it are the unmanaged ones its reference model learns from."""
    row = db.execute(
        "SELECT MAX(start) FROM periods WHERE kind = 'change' AND quantity = ?"
        " AND start NOT IN (SELECT start FROM periods WHERE kind = 'managed')"
        " AND start NOT IN (SELECT end FROM periods WHERE kind = 'managed')",
        (KIND_OF_CHANGE.get(quantity, quantity),),
    ).fetchone()
    return datetime.fromisoformat(row[0]) if row[0] else None


def has_data(db, quantity):
    return db.execute(
        "SELECT 1 FROM observations WHERE quantity = ? AND kw IS NOT NULL LIMIT 1", (quantity,)
    ).fetchone()


def observations(db, quantity, step=None):
    """{start: kW} of every interval received, missing ones included as None: hours, or quarters with a
    15-minute ``step``."""
    if step is not None and step < timedelta(hours=1):
        rows = db.execute("SELECT start, kw FROM observations_fine WHERE quantity = ?", (quantity,)).fetchall()
    else:
        rows = db.execute("SELECT start, kw FROM observations WHERE quantity = ?", (quantity,)).fetchall()
    return {datetime.fromisoformat(r["start"]): r["kw"] for r in rows}


@dataclass(frozen=True)
class Home:
    """What the features need to know about the home besides its data: clock, place and holidays."""

    tz: object
    latitude: float | None = None
    longitude: float | None = None
    country: str | None = None
    indoor: tuple = ()  # the indoor sensors the home declares, read by the heat pump model
    presence: bool = False  # the home has chosen a source of "home empty" (D-41): the alarm features (HOUSE-104)
    extras: tuple = ()  # names of the extra sensors the home declares (HOUSE-109); a model reads only those kept
    weather: bool = True  # the forecasts read the weather forecasts; off on the control page (HOUSE-157)

    @classmethod
    def of(cls, config_or_tz, presence=False):
        """From a home configuration, or a bare time zone (a home without place and holidays). ``presence`` tells
        whether the people at home have chosen a source of home empty: it lives with the rules, not in the file."""
        if isinstance(config_or_tz, Home):
            return config_or_tz
        if isinstance(config_or_tz, str):
            return cls(ZoneInfo(config_or_tz))
        home = getattr(config_or_tz, "home", None)
        if home is None:
            return cls(config_or_tz)
        sensors = config_or_tz.sensors
        indoor = tuple(role for role in EXTRA_SERIES if getattr(sensors, role, None) is not None)
        extras = tuple(e.name for e in sensors.extras)
        return cls(
            ZoneInfo(home.timezone),
            home.latitude,
            home.longitude,
            home.holidays,
            indoor,
            presence,
            extras,
            home.weather,
        )

    def sources(self, extra=()):
        """The feature sources a forecast of this home has: the same set ``build_inputs`` produces."""
        found = {"target", "calendar", *self.indoor, *extra}
        if self.weather:
            found |= {"weather", "irradiance", "outdoor_temperature"}
        if self.latitude is not None and self.longitude is not None:
            found.add("site")
        if known_country(self.country):
            found.add("holidays")
        if self.presence:
            found.add("presence")
        return found


KIND = {"consumption": "consumption", "non_controllable": "consumption", "pv": "pv", "heat_pump": "heat_pump"}
KIND_OF_CHANGE = {"non_controllable": "consumption"}  # a change of the consumption touches its part too
# series the forecaster keeps besides the quantities it forecasts, and the feature source each one is
EXTRA_SERIES = {"indoor_temperature": "indoor_temperature", "indoor_humidity": "indoor_humidity"}


def weather_table(db):
    """Every weather forecast as arrays sorted by (valid, issued) time, in UTC seconds."""
    rows = db.execute("SELECT issued_at, valid_at, irradiance_w_m2, temperature_c FROM weather").fetchall()
    return weather_arrays([(r[0], r[1], r[2], r[3]) for r in rows])


def weather_arrays(rows):
    """Arrays from (issued, valid, irradiance W/m², temperature °C) tuples; times as text or datetimes."""

    def seconds(t):
        return int((datetime.fromisoformat(t) if isinstance(t, str) else t).timestamp())

    issued = np.array([seconds(r[0]) for r in rows], dtype=np.int64)
    valid = np.array([seconds(r[1]) for r in rows], dtype=np.int64)
    values = np.array([[np.nan if v is None else v for v in r[2:4]] for r in rows], dtype=float).reshape(-1, 2)
    order = np.lexsort((issued, valid))
    return {
        "issued": issued[order],
        "valid": valid[order],
        "irradiance": values[order, 0] / 1000,  # kW/m², as in the study
        "temperature": values[order, 1],
    }


def weather_from_dict(weather):
    """The same arrays from {valid: [(issued, irradiance, temperature, cloud cover), ...]}."""
    return weather_arrays([(i, v, irr, temp) for v, found in weather.items() for i, irr, temp, *_ in found])


def latest_issued(table, valid, issued_by):
    """Index of the latest forecast for each ``valid`` time issued at or before ``issued_by``; -1 where none (T3)."""
    if not len(table["valid"]):
        return np.full(np.shape(valid), -1)
    key = table["valid"] * (1 << 32) + table["issued"]
    wanted = np.asarray(valid, dtype=np.int64) * (1 << 32) + np.asarray(issued_by, dtype=np.int64)
    found = np.searchsorted(key, wanted, side="right") - 1
    ok = (found >= 0) & (table["valid"][np.maximum(found, 0)] == valid)
    return np.where(ok, found, -1)


def pick(table, name, index):
    return (
        np.where(index >= 0, table[name][np.maximum(index, 0)], np.nan)
        if len(table[name])
        else np.full(np.shape(index), np.nan)
    )


def build_inputs(home, series, weather, start, end, step, leads, excluded=None, presence=None):
    """Inputs on the grid [start, end) of ``step``: ``series`` maps a source to {start: value}; ``presence`` is the
    list of (start, end) periods the home was empty, read by the alarm features when the home has a source.

    The weather forecasts become, for each position, the forecast of each lead issued by then; the irradiance
    and outdoor temperature of the intervals that have ended come from the forecast issued for them, since the
    data contract has no sensor for them (D-62). An hourly forecast covers the four quarters of its hour.
    """
    n = max(int((end - start) // step), 0)
    times = [start + k * step for k in range(n)]
    seconds = np.array([int(t.timestamp()) for t in times], dtype=np.int64)
    hours = seconds - seconds % 3600
    arrays = {
        name: np.array([np.nan if (v := values.get(t)) is None else v for t in times], dtype=float)
        for name, values in series.items()
    }
    if weather is not None:
        now_index = latest_issued(weather, hours, hours)
        arrays["irradiance"] = pick(weather, "irradiance", now_index)
        arrays["outdoor_temperature"] = pick(weather, "temperature", now_index)
        ahead = seconds[:, None] + np.arange(leads)[None, :] * int(step.total_seconds())
        index = latest_issued(weather, ahead - ahead % 3600, np.broadcast_to(seconds[:, None], ahead.shape))
        forecast = {
            "irradiance": pick(weather, "irradiance", index),
            "temperature": pick(weather, "temperature", index),
        }
    else:
        forecast = {}
    holidays = None
    if known_country(home.country) and times:
        holidays = holiday_dates(home.country, range(times[0].year - 1, times[-1].year + 2))
    mask = None
    if excluded:
        mask = np.zeros(n, dtype=bool)
        for a, b in excluded:
            mask |= (seconds >= int(a.timestamp())) & (seconds < int(b.timestamp()))
    return Inputs(
        start,
        step,
        home.tz,
        arrays,
        forecast,
        holidays=holidays,
        latitude=home.latitude,
        longitude=home.longitude,
        excluded=mask,
        presence=presence_array(presence) if home.presence else None,
    )


def presence_array(periods):
    """(start, end) periods as the feature module reads them: UTC seconds, sorted."""
    rows = sorted((int(a.timestamp()), int(b.timestamp())) for a, b in periods or [])
    return np.array(rows, dtype=float).reshape(-1, 2)


def store_presence(db, event):
    """The periods the home was empty and whether the home has a source of it (HOUSE-104)."""
    with db:
        db.execute("DELETE FROM presence")
        db.executemany(
            "INSERT INTO presence (start, end) VALUES (?, ?)",
            [(utc_text(p.start), utc_text(p.end)) for p in event.empty],
        )
        db.execute("INSERT OR REPLACE INTO presence_source (id, declared) VALUES (1, ?)", (int(event.declared),))


def presence_periods(db):
    rows = db.execute("SELECT start, end FROM presence ORDER BY start").fetchall()
    return [(datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])) for r in rows]


def presence_declared(db):
    row = db.execute("SELECT declared FROM presence_source WHERE id = 1").fetchone()
    return bool(row and row["declared"])


def kept_extras(db, quantity, home, horizon="24h"):
    """Sources of the extra sensors the last study of ``quantity`` kept and the home still declares (HOUSE-109).

    An extra the home no longer has drops out here: the model that read it no longer fits the home's inputs and
    is put aside, as when any source disappears (HOUSE-96)."""
    row = db.execute(
        "SELECT settings FROM studies WHERE quantity = ? AND horizon = ? AND status = 'done' AND settings IS NOT NULL"
        " ORDER BY id DESC LIMIT 1",
        (quantity, horizon),
    ).fetchone()
    kept = json.loads(row["settings"]).get("extras", []) if row else []
    return [f"extra:{name}" for name in kept if name in Home.of(home).extras]
