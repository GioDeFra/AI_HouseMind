"""When HouseMind writes to the family (D-72, RF-16): fixed rules after each plan, so the behaviour can be tested
and does not depend on the LLM chosen. The LLM, when there is one, only rewords the text the rules wrote.

A message goes out only when there is something to do or to know:

- solar surplus coming: in the next hours the production exceeds the forecast consumption by more than a kW;
- a concrete action, now or within the hour, while the plan saves at least the threshold (0.20 by default, in the
  currency of the tariff);
- a risk for comfort or hot water: the plan keeps the house out of its band, or the tank near empty;
- a forecast far off: the 2-hour forecast and the 24-hour one the plan used disagree a lot for the next hours.

The same message is not sent again before a pause and nothing is sent in the quiet hours (the family's sleep
schedule, else 22:30-07:00). There is no daily limit: each message is worth sending by the rules above, and a cap
would drop the later ones of a busy day, a risk for comfort included.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from housemind.common.presence import asleep
from housemind.common.times import floor, utc_text
from housemind.common.units import degrees, money
from housemind.planner.home import STEP, per_step

THRESHOLD_EUR = 0.20
COOLDOWN = timedelta(hours=4)
SURPLUS_KW = 1.0
SURPLUS_AHEAD = 6  # hours
COMFORT_OUT_C = 0.5
FORECAST_OFF = 0.5  # share
FORECAST_OFF_KW = 0.5
QUIET = {"weekday": {"sleep": "22:30", "wake": "07:00"}, "weekend": {"sleep": "22:30", "wake": "07:00"}}


@dataclass
class Trigger:
    key: str  # the same key is not sent again before the pause
    kind: str
    template: str
    facts: dict = field(default_factory=dict)


def clock(t, tz):
    return f"{t.astimezone(tz):%H:%M}"


def surplus(known, tz):
    """Hours of the next few in which the forecast production beats the consumption by SURPLUS_KW."""
    pv, load = per_step(known, "pv"), per_step(known, "consumption")
    steps = SURPLUS_AHEAD * 4
    extra = [(p or 0.0) - (c or 0.0) for p, c in zip(pv[:steps], load[:steps], strict=True)]
    over = [k for k, v in enumerate(extra) if v > SURPLUS_KW]
    if len(over) < 4:
        return None
    first, last = known.start + over[0] * STEP, known.start + (over[-1] + 1) * STEP
    peak = round(float(max(extra)), 1)
    text = (
        f"Between {clock(first, tz)} and {clock(last, tz)} the solar panels will make more than the home uses (up to "
        f"{peak} kW): a good time for the washing machine, the dishwasher or hot water."
    )
    return Trigger(f"surplus:{first.astimezone(tz):%Y-%m-%d}", "surplus", text, {"kw": peak})


def actions(plan, advice, threshold, currency="EUR"):
    """The advice to act on now or within the hour, when the plan is worth it."""
    if plan.fallback or plan.saving_eur < threshold:
        return []
    soon = plan.times[0] + timedelta(hours=1)
    found = []
    for a in advice:
        if a.now or a.at < soon:
            text = f"{a.text} Estimated saving {money(plan.saving_eur, currency)}."
            # the same device's advice, even reworded by a later plan, waits for the pause
            facts = {"saving_eur": round(float(plan.saving_eur), 2), "device": a.device}
            found.append(Trigger(f"action:{a.device}", "action", text, facts))
    return found


def risks(plan, units="metric"):
    """Comfort or hot water at risk in the next hours, as the plan itself sees it."""
    found = []
    for device_id, planned in plan.devices.items():
        if planned["kind"] == "heat_pump":
            temp, low, high = (np.array(planned[k][:SURPLUS_AHEAD]) for k in ("temp", "low", "high"))
            out = np.maximum(low - temp, 0) + np.maximum(temp - high, 0)
            if out.max(initial=0) > COMFORT_OUT_C:
                text = (
                    f"In the next hours the temperature may leave the comfort band by {degrees(out.max(), units)} even "
                    "with the "
                    "heat pump: check doors, windows and thermostat."
                )
                found.append(Trigger(f"comfort:{device_id}", "comfort", text, {"out_c": round(float(out.max()), 1)}))
        if planned["kind"] == "tank" and min(planned["heat"][: SURPLUS_AHEAD * 4]) <= 0.05:
            text = "Hot water may run out in the next hours: better not to take long showers one after another."
            found.append(Trigger(f"hot_water:{device_id}", "hot_water", text))
    return found


def forecast_off(known):
    """The fresh 2-hour forecast far from the 24-hour one the plan reads further on."""
    found = []
    for quantity in ("consumption", "pv"):
        short, long = known.forecasts.get((quantity, "2h")), known.forecasts.get((quantity, "24h"))
        if short is None or long is None:
            continue
        hourly = {s.valid_at: s.p50 for s in long.steps}
        pairs = [(s.p50, hourly.get(floor(s.valid_at, timedelta(hours=1)))) for s in short.steps]
        pairs = [(a, b) for a, b in pairs if b is not None]
        if not pairs:
            continue
        fresh, used = (float(np.mean(v)) for v in zip(*pairs, strict=True))
        if abs(fresh - used) > max(FORECAST_OFF * max(used, 0.1), FORECAST_OFF_KW):
            name = "the consumption" if quantity == "consumption" else "the solar production"
            text = (
                f"In the next two hours {name} will differ from the forecast ({fresh:.1f} kW instead of {used:.1f}): "
                "the plan is updated."
            )
            found.append(Trigger(f"forecast:{quantity}", "forecast", text, {"fresh_kw": round(fresh, 2)}))
    return found


def triggers(known, plan, advice, tz, threshold=THRESHOLD_EUR, home=None):
    """What is worth a message; ``home`` gives the currency and the unit system of the texts (HOUSE-145)."""
    currency, units = (home.currency, home.units) if home is not None else ("EUR", "metric")
    found = [t for t in [surplus(known, tz)] if t is not None]
    return found + actions(plan, advice, threshold, currency) + risks(plan, units) + forecast_off(known)


def quiet(known, now, tz):
    schedule = (known.presence or {}).get("schedule") or QUIET
    return asleep(schedule, now.astimezone(tz))


def to_send(db, found, now, in_quiet):
    """The triggers that go out now: none in the quiet hours, none repeated before the pause."""
    if in_quiet:
        return []
    chosen = []
    for trigger in found:
        last = db.execute("SELECT MAX(sent_at) FROM notified WHERE key = ?", (trigger.key,)).fetchone()[0]
        if last is not None and now - datetime.fromisoformat(last) < COOLDOWN:
            continue
        chosen.append(trigger)
    with db:
        db.executemany(
            "INSERT INTO notified (key, kind, sent_at) VALUES (?, ?, ?)",
            [(t.key, t.kind, utc_text(now)) for t in chosen],
        )
    return chosen
