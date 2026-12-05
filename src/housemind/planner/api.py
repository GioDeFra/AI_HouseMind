"""The planner's internal API for the pages (D-47): the rules as they are kept (D-37, D-41), the mode of each
device and the commands log (D-36, D-38).

Rule changes do not come through here: they arrive as an event (housemind/rules/changed), so the planner plans
again on its own thread. Modes are only rows of the planner's database and change here.
"""

import json
import logging
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from housemind.common.store import BUSY_S
from housemind.common.api import Api
from housemind.common.rules import COMFORT_LABELS, PROFILE_LABELS
from housemind.planner.dashboard import view
from housemind.planner.job import stored_comfort_level, stored_rules
from housemind.planner.rule_savings import rule_costs
from housemind.planner.modes import all_to_advice, missing_for_automatic, modes, set_mode, would_have_sent


log = logging.getLogger(__name__)


class PlannerApi:
    def __init__(self, settings, config, planner=None, clock=None):
        self.computing = threading.Event()
        self.settings = settings
        self.config = config
        self.planner = planner
        self.clock = clock or (lambda: datetime.now(UTC))

    def model_in_use(self):
        """A trained model feeds the plan: the forecasts the planner received are not the baseline rule (D-43)."""
        forecasts = self.planner.forecasts.values() if self.planner else []
        return any(f.method != "baseline" for f in forecasts)

    def db(self):
        db = sqlite3.connect(self.settings.database("planner"), timeout=BUSY_S)
        db.row_factory = sqlite3.Row
        return db

    def build(self, key):
        api = Api(key)
        api.route("GET", "/rules", self.rules)
        api.route("GET", "/modes", self.modes)
        api.route("PUT", "/modes/{device}", self.change_mode)
        api.route("POST", "/modes/advice", self.advice_all)
        api.route("GET", "/dashboard", self.dashboard)
        api.route("GET", "/rules/costs", self.rule_costs)
        api.route("POST", "/rules/costs", self.compute_rule_costs)
        return api

    def rules(self, request):
        db = self.db()
        try:
            profile, rules, presence = stored_rules(db, self.config.devices)
            level = stored_comfort_level(db)
            changed = db.execute("SELECT MAX(changed_at) AS at, MAX(changed_by) AS by FROM rules").fetchone()
        finally:
            db.close()
        return {
            "profile": profile,
            "profiles": PROFILE_LABELS,
            "rules": rules,
            "presence": presence,
            "comfort_level": level,
            "comfort_levels": COMFORT_LABELS,
            "changed_at": changed["at"],
            "changed_by": changed["by"],
        }

    def modes(self, request):
        db = self.db()
        try:
            now, in_use = self.clock(), self.model_in_use()
            devices = []
            for device_id, row in modes(db, self.config, now).items():
                device = self.config.device(device_id)
                trial = would_have_sent(db, device, row["trial_started_at"]) if row["mode"] == "trial" else []
                missing = missing_for_automatic(db, device, in_use, now)
                devices.append({**row, "kind": str(device.kind), "missing_for_automatic": missing, "trial": trial})
            commands = [dict(r) for r in db.execute("SELECT * FROM commands ORDER BY id DESC LIMIT 100")]
            return {"devices": devices, "commands": commands, "model_in_use": in_use, "plans": self.plans(db, now)}
        finally:
            db.close()

    def plans(self, db, now):
        """How long the plans of the last day took to solve (D-70), and what the latest one moves."""
        since = (now - timedelta(days=1)).isoformat(timespec="seconds")
        rows = db.execute("SELECT solve_s FROM plans WHERE computed_at >= ? AND solve_s IS NOT NULL", (since,))
        times = sorted(r["solve_s"] for r in rows)
        last = getattr(self.planner, "last_plan", None)
        return {
            "count": len(times),
            "median_s": times[len(times) // 2] if times else None,
            "worst_s": times[-1] if times else None,
            "last_s": last.solve_s if last else None,
            "fallback": last.fallback if last else None,
            "reason": last.reason if last else None,
            "in_plan": sorted(last.devices) if last else [],
            "left_alone": last.left_alone if last else {},
            # measured or estimated, and the age of the last reading, for the battery and the tank (HOUSE-108)
            "state": getattr(self.planner, "state_source", {}),
        }

    def dashboard(self, request):
        """The plan, the advice, the saving of the day and of the month, the comfort (HOUSE-111)."""
        db = self.db()
        try:
            plan = getattr(self.planner, "last_plan", None)
            comfort = getattr(self.planner, "last_comfort", None)
            found = view(db, plan, comfort, self.clock(), ZoneInfo(self.config.home.timezone))
            # the devices of the home where the family put them, for the map (HOUSE-126), and why the plan leaves one
            left = plan.left_alone if plan else {}
            found["home_devices"] = [
                {"id": d.id, "kind": str(d.kind), "room": d.room, "floor": d.floor, "left_alone": left.get(d.id)}
                for d in self.config.devices
            ]
            # the map drawn in the setup (HOUSE-141); without one the page lays the rooms out by itself
            found["map"] = self.config.map.model_dump(mode="json", exclude_none=True) if self.config.map else None
            # what the family reads: the currency of the tariff and the unit system (HOUSE-145)
            found["currency"], found["units"] = self.config.home.currency, self.config.home.units
            return found
        finally:
            db.close()

    def rule_costs(self, request):
        """The latest estimate of what each rule costs, and whether a new one is being made (HOUSE-114)."""
        db = self.db()
        try:
            row = db.execute("SELECT result FROM rule_costs WHERE id = 1").fetchone()
            return {"result": json.loads(row["result"]) if row else None, "running": self.computing.is_set()}
        finally:
            db.close()

    def compute_rule_costs(self, request):
        """Start a new estimate in the background: it makes some hundred plans again."""
        if self.computing.is_set():
            return {"started": False, "running": True}
        self.computing.set()
        threading.Thread(target=self.costs_now, daemon=True).start()
        return {"started": True, "running": True}

    def costs_now(self):
        db = self.db()
        try:
            series = {}
            for row in db.execute("SELECT quantity, start, value FROM readings"):
                series.setdefault(row["quantity"], {})[datetime.fromisoformat(row["start"])] = row["value"]
            models = {r["device"]: json.loads(r["model"]) for r in db.execute("SELECT * FROM device_models")}
            rules = self.planner.rules if self.planner else stored_rules(db, self.config.devices)[1]
            result = rule_costs(db, self.config, models, rules, series, self.clock())
            with db:
                db.execute("INSERT OR REPLACE INTO rule_costs (id, result) VALUES (1, ?)", (json.dumps(result),))
        except Exception:
            log.exception("rule costs not computed")
        finally:
            db.close()
            self.computing.clear()

    def change_mode(self, request):
        body = request.body or {}
        db = self.db()
        try:
            device = request.params["device"]
            return set_mode(
                db, self.config, device, body.get("mode"), body.get("user"), self.model_in_use(), self.clock()
            )
        finally:
            db.close()

    def advice_all(self, request):
        db = self.db()
        try:
            return {"devices": all_to_advice(db, self.config, (request.body or {}).get("user"), self.clock())}
        finally:
            db.close()
