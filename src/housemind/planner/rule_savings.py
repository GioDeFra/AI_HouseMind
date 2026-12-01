"""What each rule of the home costs (D-37, HOUSE-114): the plans of the last weeks made again with and without it.

Every hourly plan keeps its inputs (forecasts, weather, state, presence, requests) for four weeks. On request, one
plan a day of the last two weeks is made again with the rules as they are, and once more with each rule relaxed:
the battery reserve at zero, the comfort band a degree wider each side, the humidity up to its limit, no quiet
hours, no hot water ready by a time, the heat pump free to run one hour, no wider band when away; a rule added by
the user (D-80) is left out altogether. The difference
of the bills, over a month, is what keeping the rule costs (a negative figure: what it saves).

It replays the plan, not the home: the devices' models and recent power are today's, and the costs are the plans'
own estimates.
"""

import json
import logging
from datetime import datetime, timedelta

from housemind.common.events import ForecastsUpdated
from housemind.common.times import utc_text
from housemind.planner.home import Known, plan_home

log = logging.getLogger(__name__)
KEEP = timedelta(days=28)
DAYS = 14
EVERY = timedelta(hours=24)
WIDER_C = 1.0
LABELS = {
    "battery_reserve": "battery reserve at zero",
    "comfort_heat": f"heating band {WIDER_C:g} °C wider",
    "comfort_cool": f"cooling band {WIDER_C:g} °C wider",
    "away_widen": "no wider band when the home is empty",
    "heat_pump_min_on": "heat pump on even for one hour only",
    "hot_water_ready": "no time for hot water ready",
    "quiet_hours": "no quiet hours",
    "humidity_max": "humidity up to 60 %",
    "finish_by": "no time to finish by",
    "temperature_window": "no band for those hours",
    "battery_window": "no reserve for those hours",
}


def relaxed(rules, rule_id):
    """The rules with ``rule_id`` relaxed, or None for a rule that cannot be relaxed."""
    out = []
    found = False
    for rule in rules:
        if rule["id"] != rule_id:
            out.append(rule)
            continue
        params, kind = dict(rule["params"]), rule["type"]
        found = kind in LABELS
        if kind == "battery_reserve":
            params["percent"] = 0.0
        elif kind in ("comfort_heat", "comfort_cool"):
            params["min_c"], params["max_c"] = params["min_c"] - WIDER_C, params["max_c"] + WIDER_C
        elif kind == "away_widen":
            params["degrees"] = 0.0
        elif kind == "heat_pump_min_on":
            params["hours"] = 1.0
        elif kind == "humidity_max":
            params["percent"] = 60.0
        elif kind in ("hot_water_ready", "quiet_hours") or rule.get("added"):
            continue  # without the rule at all
        out.append({**rule, "params": params})
    return out if found else None


def keep_inputs(db, plan_id, known, now):
    """The inputs of an hourly plan, for the replays; older than four weeks they go."""
    weather = {
        utc_text(t): v
        for t, v in known.weather.items()
        if known.start - timedelta(days=1) <= t <= known.start + timedelta(days=2)
    }
    presence = None
    if known.presence is not None:
        presence = {**known.presence, "empty": [[utc_text(a), utc_text(b)] for a, b in known.presence.get("empty", [])]}
    inputs = {
        "forecasts": [e.model_dump(mode="json") for (_, horizon), e in known.forecasts.items() if horizon == "24h"],
        "weather": weather,
        "state": known.state,
        "presence": presence,
        "requests": [{**r, "finish_by": utc_text(r["finish_by"])} for r in known.requests],
        "comfort_level": known.comfort_level,
    }
    with db:
        db.execute(
            "INSERT OR REPLACE INTO plan_inputs (plan_id, start, inputs) VALUES (?, ?, ?)",
            (plan_id, utc_text(known.start), json.dumps(inputs)),
        )
        db.execute("DELETE FROM plan_inputs WHERE start < ?", (utc_text(now - KEEP),))


def stored_known(row, config, models, rules, series):
    inputs = json.loads(row["inputs"])
    forecasts = {}
    for raw in inputs["forecasts"]:
        event = ForecastsUpdated.model_validate(raw)
        forecasts[(event.quantity, event.horizon)] = event
    presence = inputs["presence"]
    if presence is not None:
        presence["empty"] = [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in presence["empty"]]
    return Known(
        config,
        datetime.fromisoformat(row["start"]),
        forecasts,
        models=models,
        rules=rules,
        comfort_level=inputs["comfort_level"],
        series=series,
        weather={datetime.fromisoformat(t): tuple(v) for t, v in inputs["weather"].items()},
        requests=[{**r, "finish_by": datetime.fromisoformat(r["finish_by"])} for r in inputs["requests"]],
        state=inputs["state"],
        presence=presence,
    )


def sampled(db, now):
    """One stored plan a day over the last two weeks, the oldest first."""
    rows = db.execute(
        "SELECT * FROM plan_inputs WHERE start >= ? ORDER BY start", (utc_text(now - timedelta(days=DAYS)),)
    ).fetchall()
    chosen, last = [], None
    for row in rows:
        start = datetime.fromisoformat(row["start"])
        if last is None or start - last >= EVERY:
            chosen.append(row)
            last = start
    return chosen


def rule_costs(db, config, models, rules, series, now):
    """{"plans", "days", "rules": [{"id", "type", "device", "relaxed", "cost_eur_month"}]}."""
    rows = sampled(db, now)
    if not rows:
        return {"plans": 0, "days": 0, "rules": [], "computed_at": utc_text(now)}

    def bill(variant):
        return sum(plan_home(stored_known(row, config, models, variant, series)).cost_eur for row in rows)

    base = bill(rules)
    days = max((datetime.fromisoformat(rows[-1]["start"]) - datetime.fromisoformat(rows[0]["start"])).days + 1, 1)
    found = []
    for rule in rules:
        variant = relaxed(rules, rule["id"])
        if variant is None:
            continue
        cost = (base - bill(variant)) / len(rows) * 30  # each replayed plan covers a day
        found.append(
            {
                "id": rule["id"],
                "type": rule["type"],
                "device": rule.get("device"),
                "relaxed": LABELS[rule["type"]],
                "cost_eur_month": round(cost, 2),
            }
        )
    log.info("rule costs over %d plans: %s", len(rows), {r["id"]: r["cost_eur_month"] for r in found})
    return {"plans": len(rows), "days": days, "rules": found, "computed_at": utc_text(now)}
