"""The planner's work: a new plan every time a new forecast arrives.

The plan is kept with its steps and turned into advice. The family is notified only when the plan saves
something worth a message (O4); otherwise HouseMind stays silent. Nothing is commanded yet: every device
starts in advice mode, and automatic mode comes after the first trained model and a trial (D-36, D-43).
"""

import logging
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from housemind.common import metrics
from housemind.common.config import DeviceKind
from housemind.common.events import NOTIFICATIONS_SEND, PLAN_UPDATED, Notification, PlanUpdated
from housemind.common.times import utc_text
from housemind.planner.battery import plan_battery
from housemind.planner.tariff import buy_price

log = logging.getLogger(__name__)
HOUR = timedelta(hours=1)
NOTIFY_FROM_EUR = 0.30  # below this a day's plan is not worth a message
MIN_KW = 0.05


def battery_of(config):
    return next((d for d in config.devices if d.kind == DeviceKind.BATTERY), None)


def windows(starts, values, tz):
    """Consecutive hours with a value above MIN_KW, as (first start, end) pairs in local time."""
    found, current = [], None
    for t, v in zip(starts, values, strict=True):
        if v > MIN_KW:
            current = (current[0] if current else t, t + HOUR)
        elif current:
            found.append(current)
            current = None
    if current:
        found.append(current)
    return [(a.astimezone(tz), b.astimezone(tz)) for a, b in found]


def advice_text(plan, starts, tz):
    parts = []
    for verb, values in (("Carica", plan.charge_kw), ("Usa", plan.discharge_kw)):
        spans = windows(starts, values, tz)
        if spans:
            hours = ", ".join(f"{a:%H}-{b:%H}" for a, b in spans)
            parts.append(f"{verb} la batteria {hours}")
    return "; ".join(parts) + f" (risparmio stimato {plan.saving_eur:.2f} €)."


class Planner:
    def __init__(self, clock=None):
        self.clock = clock or (lambda: datetime.now(UTC))
        self.forecasts = {}
        self.soc_kwh = None

    def on_forecast(self, service, event):
        self.forecasts[event.quantity] = event
        needed = ["consumption", "pv"] if service.config.sensors.pv else ["consumption"]
        issues = {self.forecasts[q].issued_at for q in needed if q in self.forecasts}
        if len(issues) == 1 and all(q in self.forecasts for q in needed):
            self.plan(service, issues.pop())

    def plan(self, service, issued_at):
        config = service.config
        tz = ZoneInfo(config.home.timezone)
        load = {s.valid_at: s.p50 for s in self.forecasts["consumption"].steps}
        pv_event = self.forecasts.get("pv")
        pv = {s.valid_at: s.p50 for s in pv_event.steps} if pv_event else {}
        starts = [issued_at + k * HOUR for k in range(24)]
        buy = [buy_price(config.tariff, t.astimezone(tz)) for t in starts]
        battery = battery_of(config)
        if self.soc_kwh is None and battery is not None:
            self.soc_kwh = battery.capacity_kwh / 2  # no battery sensor yet: start half full
        began = time.perf_counter()
        plan = plan_battery(
            [load.get(t) for t in starts],
            [pv.get(t, 0.0 if pv_event is None else None) for t in starts],
            buy,
            config.tariff.sell_eur_kwh,
            battery,
            self.soc_kwh or 0.0,
            config.tariff.contracted_kw,
        )
        solve_s = time.perf_counter() - began
        metrics.PLAN_SECONDS.observe(solve_s)
        metrics.PLANS.labels("fallback" if plan.fallback else "optimal").inc()
        metrics.PLAN_COST.set(plan.cost_eur)
        metrics.PLAN_SAVING.set(plan.saving_eur)
        if plan.fallback:
            log.warning("safe plan, battery idle: %s", plan.reason)
        elif battery is not None:
            self.soc_kwh = plan.soc_kwh[0]
        plan_id = self.store(service.db, plan, starts, solve_s)
        service.bus.publish(
            PLAN_UPDATED,
            PlanUpdated(
                source=service.name,
                plan_id=plan_id,
                computed_at=self.clock(),
                estimated_cost_eur=plan.cost_eur,
                estimated_saving_eur=plan.saving_eur,
                fallback=plan.fallback,
            ),
        )
        if not plan.fallback and plan.saving_eur >= NOTIFY_FROM_EUR:
            text = advice_text(plan, starts, tz)
            self.advise(service.db, plan_id, starts[0], plan.saving_eur, text)
            service.bus.publish(NOTIFICATIONS_SEND, Notification(source=service.name, title="HouseMind", message=text))
            metrics.NOTIFICATIONS.labels(service.name).inc()
        return plan

    def store(self, db, plan, starts, solve_s):
        with db:
            plan_id = db.execute(
                "INSERT INTO plans (computed_at, reason, estimated_cost_eur, solve_s) VALUES (?, 'hourly', ?, ?)",
                (utc_text(self.clock()), plan.cost_eur, solve_s),
            ).lastrowid
            rows = []
            for t, c, d, soc in zip(starts, plan.charge_kw, plan.discharge_kw, plan.soc_kwh, strict=True):
                action = "charge" if c > MIN_KW else "discharge" if d > MIN_KW else "idle"
                rows.append((plan_id, utc_text(t), "battery", action, c - d))
                rows.append((plan_id, utc_text(t), "battery_soc", "level", soc))
            db.executemany("INSERT INTO plan_steps (plan_id, ts, device, action, value) VALUES (?, ?, ?, ?, ?)", rows)
        return plan_id

    def advise(self, db, plan_id, at, saving, text):
        with db:
            db.execute(
                "INSERT INTO advice (plan_id, created_at, device, text, at, estimated_saving_eur)"
                " VALUES (?, ?, 'battery', ?, ?, ?)",
                (plan_id, utc_text(self.clock()), text, utc_text(at), saving),
            )
