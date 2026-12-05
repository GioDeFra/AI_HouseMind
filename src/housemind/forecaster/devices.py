"""Models of the devices, fitted on the forecaster's copy of the home's data and sent to the planner (D-69).

Once a week, with the retraining, and every day while a device has no model yet: the thermal model of the
house and the limits of the heat pump, the humidity model and the power of the dehumidifier, the tank of the
water heater, the profile of each cycle. The maths is in ``planner/device_models.py``; here are only the
arrays it reads. The models travel as one retained event, so a planner that starts later receives them too.
"""

import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from housemind.common.config import DeviceKind
from housemind.common.events import DEVICES_UPDATED, DevicesUpdated
from housemind.common.times import floor, utc_text
from housemind.forecaster.data import (
    device_quantity,
    exceptional,
    observations,
    presence_declared,
    presence_periods,
)
from housemind.planner.device_models import (
    Fitted,
    fit_cycle,
    fit_battery,
    fit_humidity,
    fit_tank_temperature,
    fit_thermal,
    fit_water_heater,
    w_from,
    warm,
)

log = logging.getLogger(__name__)
HOUR = timedelta(hours=1)
QUARTER = timedelta(minutes=15)
HISTORY = timedelta(days=365)
REFIT_EVERY = timedelta(days=7)


def on_grid(values, times):
    return np.array([np.nan if (v := values.get(t)) is None else v for t in times], dtype=float)


def weather_hours(db, times):
    """Outdoor temperature, irradiance (kW/m²) and humidity of each hour, from the latest forecast issued for
    it: the data contract has no outdoor sensor (D-62)."""
    rows = db.execute(
        "SELECT valid_at, temperature_c, irradiance_w_m2, humidity FROM weather"
        " WHERE valid_at >= ? AND valid_at <= ? AND issued_at <= valid_at ORDER BY valid_at, issued_at",
        (utc_text(times[0]), utc_text(times[-1])),
    ).fetchall()
    found = {r[0]: r[1:] for r in rows}  # the latest issue of each hour comes last
    out = np.full((len(times), 3), np.nan)
    for i, t in enumerate(times):
        row = found.get(utc_text(t))
        if row:
            out[i] = [np.nan if v is None else v for v in row]
    return out[:, 0], out[:, 1] / 1000, out[:, 2]


def excluded_mask(db, times):
    mask = np.zeros(len(times), dtype=bool)
    seconds = np.array([t.timestamp() for t in times])
    for a, b in exceptional(db):
        mask |= (seconds >= a.timestamp()) & (seconds < b.timestamp())
    return mask


def occupied_hours(db, times):
    """1 where someone is at home, 0 where the chosen source said the home was empty (HOUSE-104); ones without
    a source."""
    occupied = np.ones(len(times))
    if presence_declared(db):
        middle = np.array([t.timestamp() for t in times]) + 1800
        for a, b in presence_periods(db):
            occupied[(middle >= a.timestamp()) & (middle < b.timestamp())] = 0.0
    return occupied


def fit_devices(db, config, now):
    """{device id: Fitted} for every device of the home that the plan may control."""
    zone = ZoneInfo(config.home.timezone)
    end = floor(now, HOUR)
    times = [end - HISTORY + k * HOUR for k in range(int(HISTORY / HOUR))]
    local_hour = np.array([t.astimezone(zone).hour for t in times], dtype=float)
    excluded = excluded_mask(db, times)
    indoor_t = on_grid(observations(db, "indoor_temperature"), times)
    indoor_rh = on_grid(observations(db, "indoor_humidity"), times)
    t_out, sun, rh_out = weather_hours(db, times)
    occupied = occupied_hours(db, times)
    heat_pump = on_grid(observations(db, "heat_pump"), times)
    dehumidifier = next((d for d in config.devices if d.kind == DeviceKind.DEHUMIDIFIER and d.power), None)
    dehum_kw = (
        on_grid(observations(db, device_quantity(dehumidifier.id)), times) if dehumidifier else np.zeros(len(times))
    )
    quarters = [end - HISTORY + k * QUARTER for k in range(int(HISTORY / QUARTER))]
    found = {}
    for device in config.devices:
        if device.kind == DeviceKind.HEAT_PUMP:
            if not device.power:
                found[device.id] = Fitted("thermal", False, "the heat pump has no power sensor of its own")
            elif config.sensors.indoor_temperature is None:
                found[device.id] = Fitted("thermal", False, "the indoor temperature sensor is missing")
            else:
                found[device.id] = fit_thermal(
                    indoor_t,
                    t_out,
                    np.nan_to_num(sun),
                    heat_pump,
                    np.nan_to_num(dehum_kw),
                    occupied,
                    local_hour,
                    max_kw=device.max_kw,
                    excluded=excluded,
                )
        elif device.kind == DeviceKind.DEHUMIDIFIER:
            if not device.power or config.sensors.indoor_humidity is None:
                found[device.id] = Fitted(
                    "humidity", False, "the power of the dehumidifier and the humidity are needed"
                )
            else:
                found[device.id] = fit_humidity(
                    indoor_t,
                    indoor_rh,
                    w_from(rh_out, t_out),
                    warm(t_out, min_periods=12),
                    dehum_kw,
                    heat_pump,
                    occupied,
                    local_hour,
                    excluded,
                )
        elif device.kind in (DeviceKind.WATER_HEATER, DeviceKind.SHIFTABLE_CYCLE):
            if not device.power:
                found[device.id] = Fitted(
                    "tank" if device.kind == DeviceKind.WATER_HEATER else "cycle",
                    False,
                    "the device has no power sensor of its own",
                )
                continue
            power = on_grid(observations(db, device_quantity(device.id), QUARTER), quarters)
            if device.kind == DeviceKind.SHIFTABLE_CYCLE:
                found[device.id] = fit_cycle(power)
                continue
            hours = np.array([t.astimezone(zone).hour for t in quarters], dtype=float)
            found[device.id] = fit_water_heater(power, hours, device.tank_litres, device.max_kw, device.cop)
            if device.temperature:  # its tank measured: losses and COP from the data (HOUSE-108)
                temp = on_grid(observations(db, f"tank_temperature:{device.id}", QUARTER), quarters)
                measured = fit_tank_temperature(temp, power, hours, device.tank_litres, device.max_kw)
                if measured.ready or not found[device.id].ready:
                    found[device.id] = measured
        elif device.kind == DeviceKind.BATTERY and device.soc and device.power:
            soc = on_grid(observations(db, f"soc:{device.id}", QUARTER), quarters)
            power = on_grid(observations(db, device_quantity(device.id), QUARTER), quarters)
            found[device.id] = fit_battery(soc, power, device.capacity_kwh)
    return found


def last_fit(db):
    row = db.execute("SELECT MAX(fitted_at) FROM device_models").fetchone()
    return row[0]


def store(db, models, now):
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO device_models (device, fitted_at, kind, ready, reason, params)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (device, utc_text(now), m.kind, int(m.ready), m.reason, json.dumps(m.params))
                for device, m in models.items()
            ],
        )


def stored(db):
    """{device id: model dict} as last fitted."""
    rows = db.execute("SELECT device, fitted_at, kind, ready, reason, params FROM device_models").fetchall()
    return {
        r["device"]: {
            "kind": r["kind"],
            "ready": bool(r["ready"]),
            "reason": r["reason"],
            "fitted_at": r["fitted_at"],
            "params": json.loads(r["params"]),
        }
        for r in rows
    }


def due(db, config, now):
    """Fitting is due the first time, a week after the last one, or every day while a device is not ready."""
    last = last_fit(db)
    if last is None:
        return True
    models = stored(db)
    waiting = any(
        not models.get(d.id, {}).get("ready")
        for d in config.devices
        if d.kind != DeviceKind.BATTERY or (d.soc and d.power)
    )
    every = timedelta(days=1) if waiting else REFIT_EVERY
    return now - datetime.fromisoformat(last) >= every


def refresh(service, now, force=False):
    """Fit when due and send every model to the planner; return the models sent, or None."""
    db, config = service.db, service.config
    if not force and not due(db, config, now):
        return None
    models = fit_devices(db, config, now)
    store(db, models, now)
    for device, model in models.items():
        log.info("device model %s (%s): %s", device, model.kind, "ready" if model.ready else model.reason)
    sent = stored(db)
    service.bus.publish(DEVICES_UPDATED, DevicesUpdated(source=service.name, models=sent), retain=True)
    return sent
