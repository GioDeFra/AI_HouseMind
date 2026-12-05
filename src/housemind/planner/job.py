"""The planner's work: a new plan every time a new forecast arrives, and again at once when the rules change.

The plan covers the whole home (HOUSE-102): the battery and every device whose model is ready, on 15-minute
steps over the next 24 hours, with the study's optimizer (``home.py``, ``optimizer.py``). The planner keeps its
own copy of what it needs, received with the events (D-29): the forecasts, the device models, the latest indoor
readings and the devices' own power, the weather.

The plan is made again every hour, and at once when something changes: the rules, a cycle the family asks to
start when convenient (from Home Assistant), the home left empty or the night beginning (HOUSE-105).

The plan is kept with its steps and turned into advice, one sentence per device (``advice.py``). The family is
notified only when the plan saves something worth a message, never twice the same before a pause (O4, RF-16); otherwise
HouseMind stays silent. Nothing is commanded yet: every device
starts in advice mode, and automatic mode comes after the first trained model and a trial (D-36, D-43).
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from housemind.common import metrics
from housemind.common.config import DeviceKind
from housemind.common.events import (
    COMMANDS_REQUEST,
    NOTIFICATIONS_SEND,
    PLAN_UPDATED,
    CommandRequest,
    Notification,
    PlanUpdated,
)
from housemind.common.presence import check_presence
from housemind.common.rules import added_base, base_rules, check_rules, complete
from housemind.common.times import floor, utc_text
from housemind.planner.advice import advise
from housemind.planner.commands import REPEAT_AFTER, command_for, in_home_units, problems
from housemind.planner.dashboard import comfort_of, devices_of, keep_saving, savings
from housemind.planner.home import STEP, Known, plan_home
from housemind.planner.modes import modes, pause, set_mode
from housemind.planner.rule_savings import keep_inputs
from housemind.planner.notify import THRESHOLD_EUR, quiet, to_send, triggers
from housemind.planner.state import start_state
from housemind.planner.tariff import buy_price

log = logging.getLogger(__name__)
HOUR = timedelta(hours=1)
NOTIFY_FROM_EUR = THRESHOLD_EUR  # an action worth a message (D-72)
MIN_KW = 0.05
KEEP = timedelta(days=8)  # readings kept: a week back for the usual power of each device, and the day under way
READ = ("indoor_temperature", "indoor_humidity", "heat_pump", "device")
STARTED_KW = 0.05  # a cycle has started when its own power rises above this
BREAKER_AFTER = 3  # commands in a row not followed: the device goes back to advice (HOUSE-119)
LOG_KEEP = timedelta(days=90)


def battery_of(config):
    return next((d for d in config.devices if d.kind == DeviceKind.BATTERY), None)


def stored_rules(db, devices):
    """(profile, rules, presence) kept in the database, completed for the devices present now."""
    profile, rules, presence = "balanced", [], None
    for row in db.execute("SELECT type, params FROM rules WHERE active = 1 ORDER BY id"):
        value = json.loads(row["params"])
        if row["type"] == "profile":
            profile = value
        elif row["type"] == "presence":
            presence = value
        elif row["type"] != "comfort_level":
            rules.append(value)
    return profile, complete(rules, devices, profile), presence


def stored_comfort_level(db):
    """How much comfort weighs in the plan (D-68): balanced until the user chooses."""
    row = db.execute("SELECT params FROM rules WHERE type = 'comfort_level' AND active = 1").fetchone()
    return json.loads(row["params"]) if row else "balanced"


def keep_rules(db, profile, rules, presence, changed_by, now, comfort_level="balanced"):
    rows = [("profile", json.dumps(profile)), ("comfort_level", json.dumps(comfort_level))]
    rows += [(r["type"], json.dumps(r)) for r in rules]
    if presence is not None:
        rows.append(("presence", json.dumps(presence)))
    with db:
        db.execute("DELETE FROM rules")
        db.executemany(
            "INSERT INTO rules (type, params, changed_at, changed_by) VALUES (?, ?, ?, ?)",
            [(kind, params, utc_text(now), changed_by) for kind, params in rows],
        )


class Planner:
    def __init__(self, clock=None):
        self.clock = clock or (lambda: datetime.now(UTC))
        self.forecasts = {}  # (quantity, horizon) -> the latest ForecastsUpdated
        self.rules = []
        self.comfort_level = "balanced"
        self.issued_at = None
        self.last_plan = None
        self.state_source = {}
        self.last_comfort = None

    def load_rules(self, service):
        _, self.rules, _ = stored_rules(service.db, service.config.devices)
        self.comfort_level = stored_comfort_level(service.db)

    def on_rules(self, service, event):
        """New rules from the pages: check them, keep them, plan again at once (D-37)."""
        devices = service.config.devices
        known = {r["id"] for r in base_rules(devices)}
        # rules of devices that are no longer in the home file are dropped, the others must all be valid
        rules = [r for r in event.rules if r.get("id") in known or (r.get("added") and added_base(r, devices))]
        try:
            check_rules(rules, devices)
            if event.presence is not None:
                check_presence(event.presence)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("rules refused: %s", e)
            return
        self.rules = complete(rules, devices, event.profile)
        self.comfort_level = event.comfort_level
        keep_rules(
            service.db,
            event.profile,
            self.rules,
            event.presence,
            event.changed_by,
            self.clock(),
            event.comfort_level,
        )
        log.info("rules changed (%s profile, comfort %s)", event.profile, event.comfort_level)
        if self.issued_at is not None:  # plan again at once with the forecasts already received
            self.plan(service, self.issued_at, reason="rules")

    def on_forecast(self, service, event):
        """Keep every forecast; plan when the 24-hour ones of the same hour are all here."""
        self.forecasts[(event.quantity, event.horizon)] = event
        if event.horizon != "24h" or event.quantity not in ("consumption", "non_controllable", "pv"):
            return  # the 2-hour and heat pump forecasts are read by the next plan
        # the consumption without the measured devices, when the forecaster sends it, comes first (D-42)
        base = "non_controllable" if ("non_controllable", "24h") in self.forecasts else "consumption"
        needed = [base, "pv"] if service.config.sensors.pv else [base]
        issues = {self.forecasts[(q, "24h")].issued_at for q in needed if (q, "24h") in self.forecasts}
        if len(issues) == 1 and all((q, "24h") in self.forecasts for q in needed):
            self.issued_at = issues.pop()
            self.plan(service, self.issued_at)

    def on_request(self, service, event):
        """A cycle to start when convenient, to end by a time (from Home Assistant): plan again at once."""
        now = self.clock()
        if event.finish_by <= now:
            return
        with service.db:
            service.db.execute(
                "UPDATE requests SET status = 'cancelled' WHERE device = ? AND status IN ('open', 'planned')",
                (event.device,),
            )
            service.db.execute(
                "INSERT INTO requests (user, device, finish_by, created_at) VALUES ('home_assistant', ?, ?, ?)",
                (event.device, utc_text(event.finish_by), utc_text(now)),
            )
        log.info("%s to start when convenient, by %s", event.device, event.finish_by)
        if self.issued_at is not None:
            self.plan(service, self.issued_at, reason="cycle")

    def close_requests(self, db, now):
        """A request is done once its cycle has started, or its time has passed."""
        for row in db.execute(
            "SELECT id, device, created_at, finish_by FROM requests WHERE status IN ('open', 'planned')"
        ):
            started = db.execute(
                "SELECT 1 FROM readings WHERE quantity = ? AND start >= ? AND value > ? LIMIT 1",
                (f"device:{row['device']}", row["created_at"], STARTED_KW),
            ).fetchone()
            if started or datetime.fromisoformat(row["finish_by"]) <= now:
                with db:
                    db.execute("UPDATE requests SET status = 'done' WHERE id = ?", (row["id"],))

    def on_devices(self, service, event):
        """The device models fitted on the server (D-69): kept for the next plans."""
        with service.db:
            service.db.execute("DELETE FROM device_models")
            service.db.executemany(
                "INSERT INTO device_models (device, model) VALUES (?, ?)",
                [(device, json.dumps(model)) for device, model in event.models.items()],
            )

    def on_series(self, service, event):
        """The latest indoor readings and the devices' own power, every 15 minutes, for a week back."""
        if event.resolution != "15min" or event.quantity not in READ:
            return
        quantity = f"device:{event.device}" if event.quantity == "device" else event.quantity
        with service.db:
            service.db.executemany(
                "INSERT OR REPLACE INTO readings (quantity, start, value) VALUES (?, ?, ?)",
                [(quantity, utc_text(p.start), p.kw) for p in event.points],
            )
            service.db.execute("DELETE FROM readings WHERE start < ?", (utc_text(self.clock() - KEEP),))

    def on_weather(self, service, event):
        """The newest weather forecast of every hour: the outdoor side of the thermal and humidity models."""
        if event.archive:
            return
        with service.db:
            service.db.executemany(
                "INSERT OR REPLACE INTO weather (valid_at, temperature_c, irradiance_w_m2, humidity) VALUES (?, ?, ?, ?)",
                [(utc_text(h.valid_at), h.temperature_c, h.irradiance_w_m2, h.humidity) for h in event.hours],
            )
            service.db.execute("DELETE FROM weather WHERE valid_at < ?", (utc_text(self.clock() - KEEP),))

    def on_presence(self, service, event):
        """Home empty and night now, from the sources the people chose (HOUSE-104): kept for the next plans, and
        a new plan at once when the home is left empty or comes back, or the night begins or ends."""
        value = event.model_dump(mode="json", include={"declared", "away", "night", "empty", "schedule"})
        before = self.known(service, floor(self.clock(), STEP)).presence
        self.keep_state(service.db, {"presence": value})
        changed = before is None or (before["away"], before["night"]) != (event.away, event.night)
        if changed and self.issued_at is not None:
            self.plan(service, self.issued_at, reason="change")

    def known(self, service, start):
        """Everything the plan reads, from the planner's own copy."""
        db = service.db
        series = {}
        for row in db.execute("SELECT quantity, start, value FROM readings"):
            series.setdefault(row["quantity"], {})[datetime.fromisoformat(row["start"])] = row["value"]
        weather = {
            datetime.fromisoformat(r["valid_at"]): (r["temperature_c"], r["irradiance_w_m2"], r["humidity"])
            for r in db.execute("SELECT * FROM weather")
        }
        models = {r["device"]: json.loads(r["model"]) for r in db.execute("SELECT * FROM device_models")}
        state = {
            r["name"]: json.loads(r["value"])
            for r in db.execute("SELECT * FROM state WHERE name NOT LIKE 'measured:%'")
        }
        presence = state.pop("presence", None)
        if presence is not None:
            presence["empty"] = [
                (datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"])) for p in presence["empty"]
            ]
        requests = [
            {"id": r["id"], "device": r["device"], "finish_by": datetime.fromisoformat(r["finish_by"])}
            for r in db.execute("SELECT * FROM requests WHERE status IN ('open', 'planned') ORDER BY id")
        ]
        return Known(
            service.config,
            start,
            dict(self.forecasts),
            models=models,
            rules=self.rules,
            comfort_level=self.comfort_level,
            series=series,
            weather=weather,
            requests=requests,
            state=state,
            presence=presence,
        )

    def on_state(self, service, event):
        """The battery's charge and the tank's temperature as the sensors read them (HOUSE-108)."""
        self.keep_state(
            service.db,
            {f"measured:{s.device}:{s.quantity}": [s.value, s.measured_at.isoformat()] for s in event.states},
        )

    def measured(self, db):
        """{(device, quantity): (value, measured_at)} as last received."""
        found = {}
        for row in db.execute("SELECT name, value FROM state WHERE name LIKE 'measured:%'"):
            _, device, quantity = row["name"].split(":", 2)
            value, at = json.loads(row["value"])
            found[(device, quantity)] = (value, datetime.fromisoformat(at))
        return found

    def keep_state(self, db, values):
        with db:
            db.executemany(
                "INSERT OR REPLACE INTO state (name, value) VALUES (?, ?)",
                [(name, json.dumps(value)) for name, value in values.items()],
            )

    def plan(self, service, issued_at, reason="hourly"):
        config = service.config
        tz = ZoneInfo(config.home.timezone)
        start = floor(max(issued_at, floor(self.clock(), STEP)), STEP) if reason != "hourly" else issued_at
        self.close_requests(service.db, self.clock())
        known = self.known(service, start)
        battery = battery_of(config)
        self.state_source = start_state(known, self.measured(service.db), self.clock())
        if battery is not None and "soc_kwh" not in known.state:
            known.state["soc_kwh"] = battery.capacity_kwh / 2  # never measured nor planned yet: start half full
        self.last_start = dict(known.state)
        plan = plan_home(known)
        metrics.PLAN_SECONDS.observe(plan.solve_s)
        metrics.PLAN_LAST_SECONDS.set(plan.solve_s)
        metrics.PLAN_DEVICES.set(len(plan.devices))
        metrics.PLANS.labels("fallback" if plan.fallback else "optimal").inc()
        metrics.PLAN_COST.set(plan.cost_eur)
        metrics.PLAN_SAVING.set(plan.saving_eur)
        if plan.fallback:
            log.warning("safe plan: %s", plan.reason)
        if reason == "hourly":  # a plan made again for the same hour does not move the state
            self.advance(service.db, known, plan)
        self.last_plan = plan
        # what the planner does, in plain words, for the control page (HOUSE-149)
        made = self.clock().astimezone(tz)
        service.activity = (
            f"Safe plan at {made:%H:%M}: {plan.reason}"
            if plan.fallback
            else f"Plan made at {made:%H:%M} for the next 24 hours; a new one every hour and when something changes"
        )
        plan_id = self.store(service.db, plan, reason)
        buy = [buy_price(config.tariff, t.astimezone(tz)) for t in plan.times]
        sell = [config.tariff.sell_eur_kwh] * len(plan.times)
        advice = advise(plan, config, tz, buy, sell)
        self.keep_advice(service.db, plan_id, advice)
        if reason == "hourly":  # the hour the plan starts is the one carried out (HOUSE-111)
            keep_saving(service.db, plan, buy, sell)
            keep_inputs(service.db, plan_id, known, self.clock())  # to make it again for the rule costs (HOUSE-114)
        self.last_comfort = comfort_of(known, plan)
        today, month = savings(service.db, self.clock(), tz)
        service.bus.publish(
            PLAN_UPDATED,
            PlanUpdated(
                source=service.name,
                plan_id=plan_id,
                computed_at=self.clock(),
                estimated_cost_eur=plan.cost_eur,
                estimated_saving_eur=plan.saving_eur,
                fallback=plan.fallback,
                starts_at=plan.times[0],
                devices=devices_of(plan),
                advice=[a.text for a in advice],
                saving_today_eur=today,
                saving_month_eur=month,
                comfort=self.last_comfort,
            ),
        )
        with service.db:
            service.db.executemany(
                "UPDATE requests SET status = 'planned' WHERE status = 'open' AND device = ?",
                [(device,) for device in plan.devices],
            )
        self.send_commands(service, plan, plan_id, known)
        now = self.clock()
        found = triggers(known, plan, advice, tz, NOTIFY_FROM_EUR, service.config.home)
        for trigger in to_send(service.db, found, now, quiet(known, now, tz)):  # D-72
            if trigger.kind == "action":
                with service.db:
                    service.db.execute("UPDATE advice SET notified_to = 'family' WHERE plan_id = ?", (plan_id,))
            notification = Notification(
                source=service.name, title="HouseMind", message=trigger.template, kind=trigger.kind, facts=trigger.facts
            )
            service.bus.publish(NOTIFICATIONS_SEND, notification)
            metrics.NOTIFICATIONS.labels(service.name).inc()
        return plan

    def send_commands(self, service, plan, plan_id, known):
        """The first hour of the plan to every device in automatic mode, each command checked first (HOUSE-118)."""
        now = self.clock()
        with service.db:  # the log of the commands keeps three months (HOUSE-120)
            service.db.execute("DELETE FROM commands WHERE sent_at < ?", (utc_text(now - LOG_KEEP),))
        if plan.fallback:
            return []  # a safe plan leaves every device on its own controller
        sent = []
        for device_id, row in modes(service.db, service.config, now).items():
            if row["mode"] != "automatic":
                continue
            device = service.config.device(device_id)
            model = known.models.get(device_id)
            command = command_for(device, plan, model)
            if command is None or self.repeated(service.db, device_id, command, now):
                continue
            refused = problems(device, command, plan, known.rules, model)
            call = in_home_units(
                {k: command[k] for k in ("domain", "service", "data", "expect")}, service.config.home.units
            )
            with service.db:
                command_id = service.db.execute(
                    "INSERT INTO commands (sent_at, device, value, reason, origin, result, plan_id, entity, call, detail)"
                    " VALUES (?, ?, ?, ?, 'plan', ?, ?, ?, ?, ?)",
                    (
                        utc_text(now),
                        device_id,
                        command["value"],
                        command["reason"],
                        "refused" if refused else "pending",
                        plan_id,
                        device.control,
                        json.dumps(call),
                        "; ".join(refused) or None,
                    ),
                ).lastrowid
            if refused:
                log.warning("command to %s refused: %s", device_id, "; ".join(refused))
                metrics.COMMANDS.labels(device_id, "refused").inc()
                continue
            event = CommandRequest(
                source=service.name, command_id=command_id, device=device_id, entity=device.control, **call
            )
            service.bus.publish(COMMANDS_REQUEST, event)
            sent.append(event)
        return sent

    def repeated(self, db, device_id, command, now):
        """The same call was already sent to the device and followed, not long ago."""
        last = db.execute(
            "SELECT sent_at, call, result FROM commands WHERE device = ? AND result IN ('sent', 'confirmed', 'pending')"
            " ORDER BY id DESC LIMIT 1",
            (device_id,),
        ).fetchone()
        if last is None or now - datetime.fromisoformat(last["sent_at"]) >= REPEAT_AFTER:
            return False
        call = {k: command[k] for k in ("domain", "service", "data", "expect")}
        return json.loads(last["call"] or "{}") == json.loads(json.dumps(call))

    def on_result(self, service, event):
        """What the connector read back (HOUSE-119): a change made by hand pauses the device, repeated failures
        bring it back to advice and the administrator is told."""
        now = self.clock()
        metrics.COMMANDS.labels(event.device, event.result).inc()
        with service.db:
            service.db.execute(
                "UPDATE commands SET result = ?, detail = COALESCE(?, detail), confirmed_at = ? WHERE id = ?",
                (event.result, event.detail, utc_text(now), event.command_id),
            )
        if event.result == "overridden":
            hours = getattr(getattr(service, "settings", None), "override_pause_h", 4.0)
            if pause(service.db, event.device, now + timedelta(hours=hours), now, "cambio a mano"):
                log.info("%s changed by hand: automatic mode paused for %g hours", event.device, hours)
            return
        if event.result not in ("failed", "not_followed"):
            return
        last = [
            r["result"]
            for r in service.db.execute(
                "SELECT result FROM commands WHERE device = ? AND result NOT IN ('pending', 'refused', 'sent', 'replaced')"
                " ORDER BY id DESC LIMIT ?",
                (event.device, BREAKER_AFTER),
            )
        ]
        if len(last) == BREAKER_AFTER and all(r in ("failed", "not_followed") for r in last):
            set_mode(service.db, service.config, event.device, "advice", "safety breaker", False, now)
            message = (
                f"{event.device} did not follow the last {BREAKER_AFTER} commands ({event.detail or event.result}): "
                "it goes back to advice. Check the device and its entity in Home Assistant, then try again from the "
                "control page."
            )
            service.bus.publish(
                NOTIFICATIONS_SEND,
                Notification(source=service.name, title="HouseMind: automatico sospeso", message=message),
            )
            metrics.NOTIFICATIONS.labels(service.name).inc()
            log.warning("%s back to advice after %d failed commands", event.device, BREAKER_AFTER)

    def advance(self, db, known, plan):
        """The state after the first hour of the plan: where the next plan starts from."""
        values = {"soc_kwh": plan.soc[3]} if battery_of(known.config) is not None and not plan.fallback else {}
        for device_id, planned in plan.devices.items():
            if planned["kind"] == "tank":
                values[f"heat:{device_id}"] = planned["heat"][3]
            elif planned["kind"] == "humidity":
                values[f"on:{device_id}"] = bool(planned["on"][0])
            elif planned["kind"] == "heat_pump":
                running, before = bool(planned["running"][0]), int(known.state.get(f"on_hours:{device_id}", 0))
                values[f"held:{device_id}"] = planned["hourly_kw"][0]
                values[f"on_hours:{device_id}"] = before + 1 if running and before else int(running)
        self.keep_state(db, values)

    def store(self, db, plan, reason="hourly"):
        with db:
            plan_id = db.execute(
                "INSERT INTO plans (computed_at, reason, estimated_cost_eur, solve_s) VALUES (?, ?, ?, ?)",
                (utc_text(self.clock()), reason, plan.cost_eur, plan.solve_s),
            ).lastrowid
            rows = []
            for k, (t, c, d, soc) in enumerate(zip(plan.times, plan.charge, plan.discharge, plan.soc, strict=True)):
                action = "charge" if c > MIN_KW else "discharge" if d > MIN_KW else "idle"
                rows.append((plan_id, utc_text(t), "battery", action, c - d))
                rows.append((plan_id, utc_text(t), "battery_soc", "level", soc))
                for device_id, planned in plan.devices.items():
                    kw = planned["kw"][k]
                    rows.append((plan_id, utc_text(t), device_id, "on" if kw > MIN_KW else "off", kw))
            db.executemany("INSERT INTO plan_steps (plan_id, ts, device, action, value) VALUES (?, ?, ?, ?, ?)", rows)
        return plan_id

    def keep_advice(self, db, plan_id, advice):
        with db:
            db.executemany(
                "INSERT INTO advice (plan_id, created_at, device, text, at) VALUES (?, ?, ?, ?, ?)",
                [(plan_id, utc_text(self.clock()), a.device, a.text, utc_text(a.at)) for a in advice],
            )
