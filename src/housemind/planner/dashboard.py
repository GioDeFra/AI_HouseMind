"""What the dashboards show of the plan (HOUSE-111): in Home Assistant, through the sensors the connector writes,
and on the HouseMind page.

The saving of the day and of the month is what HouseMind actually did: the first hour of each hourly plan against
the same hour with every device on its own controller, priced with the tariff, and added up. A battery that charges
now saves later, so an hour can count negative and the sum is what matters.
"""

from datetime import UTC

import numpy as np

from housemind.common.config import DeviceKind
from housemind.common.times import utc_text
from housemind.planner.home import STEP_H, is_cooling, latest, rule

HOUR_STEPS = 4


def hour_cost(grid_kw, buy, sell):
    grid = np.asarray(grid_kw[:HOUR_STEPS], dtype=float)
    return float(
        np.sum(
            np.asarray(buy[:HOUR_STEPS]) * np.maximum(grid, 0) - np.asarray(sell[:HOUR_STEPS]) * np.maximum(-grid, 0)
        )
        * STEP_H
    )


def keep_saving(db, plan, buy, sell):
    """The saving of the hour the plan starts, kept once per hour."""
    if plan.fallback or not plan.without_kw:
        eur = 0.0
    else:
        eur = hour_cost(plan.without_kw, buy, sell) - hour_cost(plan.grid, buy, sell)
    with db:
        db.execute("INSERT OR REPLACE INTO savings (hour, eur) VALUES (?, ?)", (utc_text(plan.times[0]), eur))
    return eur


def savings(db, now, tz):
    """(today, this month) in EUR, by the home's clock."""
    local = now.astimezone(tz)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)

    def since(start):
        found = db.execute("SELECT SUM(eur) FROM savings WHERE hour >= ?", (utc_text(start.astimezone(UTC)),))
        return round(found.fetchone()[0] or 0.0, 2)

    return since(day), since(month)


def hourly(values):
    values = np.asarray(values, dtype=float)
    return [
        round(float(v), 3) for v in values[: len(values) // HOUR_STEPS * HOUR_STEPS].reshape(-1, HOUR_STEPS).mean(1)
    ]


def devices_of(plan):
    """{device: mean kW of each hour}: the battery positive when charging."""
    found = {"battery": hourly(np.asarray(plan.charge) - np.asarray(plan.discharge))} if any(plan.soc) else {}
    for device_id, planned in plan.devices.items():
        found[device_id] = hourly(planned["kw"])
    return found


def comfort_of(known, plan):
    """Indoor temperature and humidity now, with the comfort band the plan keeps (or the rules')."""
    temp = latest(known.series.get("indoor_temperature", {}), known.start)
    humidity = latest(known.series.get("indoor_humidity", {}), known.start)
    if temp is None and humidity is None:
        return None
    planned = next((p for p in plan.devices.values() if p["kind"] == "heat_pump"), None)
    if planned is not None:
        low, high = planned["low"][0], planned["high"][0]
    else:
        heat_pump = next((d for d in known.config.devices if d.kind == DeviceKind.HEAT_PUMP), None)
        season = "cool" if is_cooling(known) else "heat"
        band = rule(known.rules, f"comfort_{season}", heat_pump.id) if heat_pump else None
        low, high = (band["min_c"], band["max_c"]) if band else (None, None)
    return {"temperature": temp, "humidity": humidity, "low": low, "high": high}


def view(db, plan, comfort, now, tz):
    """The dashboard of the HouseMind page."""
    today, month = savings(db, now, tz)
    if plan is None:
        return {"plan": None, "saving_today_eur": today, "saving_month_eur": month, "comfort": comfort}
    advice = [
        dict(r)
        for r in db.execute(
            "SELECT device, text, at FROM advice WHERE plan_id = (SELECT MAX(id) FROM plans) ORDER BY id"
        )
    ]
    return {
        "plan": {
            "hours": [utc_text(t) for t in plan.times[::HOUR_STEPS]],
            "devices": devices_of(plan),
            "soc_kwh": hourly(plan.soc) if any(plan.soc) else [],
            "saving_eur": round(plan.saving_eur, 2),
            "fallback": plan.fallback,
            "reason": plan.reason,
        },
        "advice": advice,
        "saving_today_eur": today,
        "saving_month_eur": month,
        "comfort": comfort,
        "at": utc_text(now),
    }
