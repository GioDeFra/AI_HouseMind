"""The connector's periodic work, every 5 minutes (SLA of the data contract).

1. Fetch from Home Assistant the statistics still missing.
2. Rebuild the intervals that may have changed and that have ended (T3).
3. Announce on MQTT up to when the readings are ready, so the forecaster can start.
4. Rebuild and send again the periods a change from the pages touched (a CSV import, D-31, D-40).
5. Once an hour, store a new weather forecast; for the history from before the installation, ask the archive
   of past forecasts, a month at a time (D-62).
6. Read the sources of home empty and night the people chose, and tell the planner and the forecaster (HOUSE-104).
7. Read the time set on each cycle's input_datetime: a new one asks the planner to start it when convenient
   (HOUSE-105).
8. Send the battery's charge and power and the tank's temperature as last read, when the home has those sensors
   (HOUSE-108).
9. Read back the commands of the devices in automatic mode, and notice the changes made by hand (HOUSE-119).

Home Assistant and the weather are independent: if one fails, the other still runs, and the error is
reported in the service health.
"""

import logging
import math
import time
from datetime import UTC, datetime, timedelta

from housemind.common import metrics
from housemind.common.events import (
    HISTORY_PROGRESS,
    PERIODS_CHANGED,
    READINGS_READY,
    SERIES_UPDATED,
    WEATHER_UPDATED,
    Period,
    PeriodsChanged,
    ReadingsReady,
    SeriesPoint,
    SeriesUpdated,
    HistoryProgress,
    WeatherHour,
    WeatherUpdated,
)
from housemind.common.devices import plans_measured_devices
from housemind.common.times import utc_text
from housemind.connector.annotations import periods
from housemind.connector.homeassistant import HomeAssistant
from housemind.connector.commands import Commander
from housemind.connector.extras import binary_extras, read_binary
from housemind.connector.intervals import RESOLUTIONS, build_intervals, floor
from housemind.connector.monitoring import Monitor, newest_reading
from housemind.connector.presence import Presence, choice_of
from housemind.connector.privacy import RETENTION, apply_retention
from housemind.connector.requests import watch_requests
from housemind.connector.series import (
    battery_charge,
    consumption,
    device_power,
    extra_series,
    heat_pump,
    indoor,
    non_controllable,
    production,
    tank_temperature,
)
from housemind.connector.state import send_state
from housemind.connector.sync import sync_readings
from housemind.connector.weather import (
    ARCHIVE_DAYS,
    archive_days_missing,
    archive_rows,
    fetch_archive,
    fetch_forecast,
    forecast_rows,
    home_sources,
    last_issued,
    live_issued,
    store_archive,
    store_forecast,
)

log = logging.getLogger(__name__)
HOUR = timedelta(hours=1)
CHUNK = timedelta(days=7)  # keeps each message small, even when a year of history is sent the first time
REBUILD_PART = timedelta(days=14)  # a rebuilt period is saved two weeks at a time (HOUSE-147)
REBUILD_EVERY_MIN = 5  # one part a run of the connector, at least
REBUILD_BUDGET_S = 15  # and takes at most this long a run, so the pages do not wait for a year of readings
# What the forecaster keeps a copy of: the quantities it forecasts and the indoor data the heat pump reads (D-60);
# besides these, the own power of every device with a sensor, for the device models (D-69)
SERIES = {
    "consumption": consumption,
    "pv": production,
    "heat_pump": heat_pump,
    "indoor_temperature": indoor("indoor_temperature"),
    "indoor_humidity": indoor("indoor_humidity"),
}
FINE = timedelta(minutes=15)


class Connector:
    def __init__(self, settings, home_assistant=None, weather=fetch_forecast, clock=None, archive=fetch_archive):
        self.settings = settings
        self.home_assistant = home_assistant or (lambda: HomeAssistant(settings.ha_url, settings.ha_token))
        self.weather = weather
        self.archive = archive
        self.clock = clock or (lambda: datetime.now(UTC))
        self.retention_day = None
        self.monitor = Monitor(settings)
        self.sent_periods = None
        self.presence = Presence()
        self.commander = Commander(settings, clock=self.clock)

    def __call__(self, service):
        now = self.clock()
        errors = []
        steps = (
            self.readings,
            self.rebuilds,
            self.forecast,
            self.past_weather,
            self.periods,
            self.home_empty,
            self.device_state,
            self.read_back,
            self.retention,
        )
        for step in (*steps, self.monitoring, self.tell):
            try:
                step(service, now)
            except Exception as e:
                log.exception("%s failed", step.__name__)
                errors.append(f"{step.__name__}: {e}")
        if errors:
            raise RuntimeError("; ".join(errors))

    def readings(self, service, now):
        if not (self.settings.ha_url and self.settings.ha_token):
            raise RuntimeError("Home Assistant is not configured (HA_URL and HA_TOKEN)")
        with self.home_assistant() as ha:
            report, changed_from = sync_readings(
                ha, service.db, service.config, now, history_days=self.settings.history_days
            )
        log.info("readings: %d new, %d rejected", report.accepted + report.replaced, report.total_rejected)
        newest = service.db.execute("SELECT MAX(ts) FROM readings").fetchone()[0]
        if newest:
            metrics.NEWEST_READING.set(datetime.fromisoformat(newest).timestamp())
        if changed_from is None:
            return
        for resolution, step in RESOLUTIONS.items():
            up_to = floor(now, step)
            build_intervals(service.db, service.config, resolution, floor(changed_from, step), up_to)
            service.bus.publish(READINGS_READY, ReadingsReady(source=service.name, resolution=resolution, up_to=up_to))
        self.publish_series(service, floor(changed_from, HOUR), floor(now, HOUR))

    def rebuilds(self, service, now, budget_s=REBUILD_BUDGET_S, clock=time.monotonic):
        """Periods asked by the pages: rebuild their ended intervals and send their series again.

        A year of readings imported from a CSV file is rebuilt two weeks at a time, each part saved on its own and
        for at most ``budget_s`` a run, so the pages and the rest of the work go on in between; a restart goes on
        from the part reached (HOUSE-147).
        """
        stop = clock() + budget_s
        rows = service.db.execute("SELECT * FROM rebuilds ORDER BY id").fetchall()
        for row in rows:
            start, end = datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"])
            while start <= end:
                part_end = min(start + REBUILD_PART, end)
                for resolution, step in RESOLUTIONS.items():
                    until = min(floor(now, step), floor(part_end, step) + step)
                    if until > floor(start, step):
                        build_intervals(service.db, service.config, resolution, floor(start, step), until)
                self.publish_series(service, floor(start, HOUR), min(floor(now, HOUR), floor(part_end, HOUR) + HOUR))
                start = part_end + timedelta(seconds=1)
                with service.db:
                    if start > end:
                        service.db.execute("DELETE FROM rebuilds WHERE id = ?", (row["id"],))
                    else:
                        service.db.execute("UPDATE rebuilds SET start = ? WHERE id = ?", (utc_text(start), row["id"]))
                if clock() > stop:  # at least one part a run, then the others wait for the next
                    return
            log.info("rebuilt %s … %s after %s", row["start"], row["end"], row["reason"])

    def publish_series(self, service, since, until, now=None):
        """Send the series by role to whoever needs them (the forecaster keeps its own copy): hourly, and every
        15 minutes for the 2-hour models (D-60), as far as the 15-minute intervals are kept (90 days)."""
        now = now or self.clock()
        start = since
        while start < until:
            end = min(start + CHUNK, until)
            for resolution, last in (("1h", end), ("15min", min(floor(now, FINE), end + HOUR))):
                if resolution == "15min" and start < now - RETENTION:
                    continue
                builders = [(quantity, None, build) for quantity, build in SERIES.items()]
                if plans_measured_devices(service.config):  # the consumption the plan starts from (D-42)
                    builders.append(("non_controllable", None, non_controllable))
                builders += [("device", d.id, device_power(d)) for d in service.config.devices if d.power]
                # the measured state of the battery and of the tank, for the device models (HOUSE-108)
                builders += [("soc", d.id, battery_charge(d)) for d in service.config.devices if d.soc]
                builders += [
                    ("tank_temperature", d.id, tank_temperature(d)) for d in service.config.devices if d.temperature
                ]
                # the extra inputs of the models, by their name (HOUSE-109)
                builders += [("extra", e.name, extra_series(e)) for e in service.config.sensors.extras]
                for quantity, device, build in builders:
                    points = build(service.db, service.config, resolution, start.isoformat(), last.isoformat())
                    if points:
                        event = SeriesUpdated(
                            source=service.name,
                            quantity=quantity,
                            resolution=resolution,
                            points=[SeriesPoint(start=p.start, kw=p.kw) for p in points],
                            device=device,
                        )
                        service.bus.publish(SERIES_UPDATED, event)
            start = end

    def periods(self, service, now):
        """Tell the forecaster the exceptional days and the changes in the home, when they change (D-61)."""
        found = periods(service.db)
        if found == self.sent_periods:
            return
        event = PeriodsChanged(source=service.name, periods=[Period(**p) for p in found])
        service.bus.publish(PERIODS_CHANGED, event, retain=True)
        self.sent_periods = found

    def home_empty(self, service, now):
        """Home empty and night now, from the chosen sources (D-41); cycles to start when convenient (HOUSE-105).
        Nothing without Home Assistant."""
        wanted = choice_of(service.db) is not None or any(d.request for d in service.config.devices)
        wanted = wanted or bool(binary_extras(service.config))
        if not (self.settings.ha_url and self.settings.ha_token) or not wanted:
            return
        with self.home_assistant() as ha:
            self.presence(service, now, ha)
            watch_requests(service, now, ha)
            read_binary(service, now, ha)  # the on/off extras, which have no statistics (HOUSE-109)

    def device_state(self, service, now):
        """The battery's charge and power and the tank's temperature as read now, for the planner (HOUSE-108)."""
        send_state(service, now)

    def read_back(self, service, now):
        """Whether the devices followed the commands, and changes made by hand (HOUSE-119)."""
        if self.settings.ha_url and self.settings.ha_token:
            self.commander.check(service, now)

    def monitoring(self, service, now):
        """Write HouseMind's state in Home Assistant and tell the family about problems (D-53)."""
        self.monitor.newest_weather = live_issued(service.db)
        self.monitor.home = service.config.home if service.config else None
        self.monitor.publish(now, newest_reading(service.db))

    def retention(self, service, now):
        """Once a day, drop what the data contract no longer keeps (90 days of raw data)."""
        day = floor(now, timedelta(days=1))
        if self.retention_day != day:
            removed = apply_retention(service.db, now)
            self.retention_day = day
            if removed:
                log.info("retention: %d old rows removed", removed)

    def forecast(self, service, now):
        issued_at = floor(now, HOUR)
        last = last_issued(service.db)
        if last is not None and last >= issued_at:
            return
        home = service.config.home
        rows = forecast_rows(self.weather(home.latitude, home.longitude), issued_at)
        log.info("weather: %d hours stored", store_forecast(service.db, rows))
        metrics.WEATHER_ISSUED.set(issued_at.timestamp())
        hours = [
            WeatherHour(valid_at=valid, irradiance_w_m2=irr, temperature_c=temp, cloud_cover=cloud, humidity=hum)
            for _, valid, irr, temp, cloud, hum in rows
        ]
        service.bus.publish(WEATHER_UPDATED, WeatherUpdated(source=service.name, issued_at=issued_at, hours=hours))

    def tell(self, service, now):
        """What the connector is doing, in plain words, for the control page (HOUSE-149), and how much of an imported
        history is still to come, for the page of the PC (HOUSE-158)."""
        left = taking_in(service.db) or {"days_left": 0, "minutes_left": 0, "percent": 100}
        service.bus.publish(HISTORY_PROGRESS, HistoryProgress(source=service.name, **left), retain=True)
        row = service.db.execute("SELECT start, end FROM rebuilds ORDER BY id LIMIT 1").fetchone()
        if row is not None:
            service.activity = (
                f"Rebuilding the imported history: done up to {row['start'][:10]}, it ends at {row['end'][:10]}"
            )
            return
        days = len(archive_days_missing(service.db, now, home_sources(service.config)))
        if days:
            service.activity = f"Fetching the past weather: {days} days of history left, a month every few minutes"
            return
        service.activity = "Reading Home Assistant every 5 minutes"

    def past_weather(self, service, now):
        """Past forecasts for the days of history before the first live forecast, one month per run (D-62)."""
        days = archive_days_missing(service.db, now, home_sources(service.config))[:ARCHIVE_DAYS]
        if not days:
            return
        home = service.config.home
        rows = archive_rows(self.archive(home.latitude, home.longitude, days[0], days[-1]))
        log.info("weather archive %s … %s: %d forecasts", days[0], days[-1], store_archive(service.db, rows, days, now))
        hours = [
            WeatherHour(
                valid_at=valid,
                issued_at=issued,
                irradiance_w_m2=irr,
                temperature_c=temp,
                cloud_cover=cloud,
                humidity=hum,
            )
            for issued, valid, irr, temp, cloud, hum in rows
        ]
        if hours:
            event = WeatherUpdated(source=service.name, issued_at=now, hours=hours, archive=True)
            service.bus.publish(WEATHER_UPDATED, event)


def taking_in(db):
    """How much of an imported or deleted history is still to be rebuilt and sent to the forecasts, so the pages can
    say it instead of a silent "not enough data" (HOUSE-158): None when nothing is waiting."""
    rows = db.execute("SELECT start, end, first FROM rebuilds").fetchall()

    def days(a, b):
        return max(0.0, (datetime.fromisoformat(b) - datetime.fromisoformat(a)) / timedelta(days=1))

    left = sum(days(r["start"], r["end"]) for r in rows)
    if not rows or left <= 0:
        return None
    total = sum(days(r["first"] or r["start"], r["end"]) for r in rows) or left
    parts = math.ceil(left / (REBUILD_PART / timedelta(days=1)))
    return {
        "days_left": math.ceil(left),
        "minutes_left": parts * REBUILD_EVERY_MIN,
        "percent": min(99, round(100 * (1 - left / total))),  # HOUSE-158
    }
