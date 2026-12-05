"""The forecaster's internal API for the control page (D-38, D-49, D-51): what each forecast uses and how good
it is, the drift, the trainings that wait for the administrator, and the studies on a paired PC (D-59): the code
that pairs a new PC and the drift report (Evidently, D-56) of each forecast's last study.

The administrator's answer does not come through here: it is an event (housemind/training/decision), handled
on the forecaster's own thread.
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from housemind.common.store import BUSY_S
from housemind.common.times import utc_text
from housemind.common.api import Api, ApiError, Raw
from housemind.forecaster.ev import answer
from housemind.forecaster.model import champion
from housemind.forecaster.monitor import BASELINE, active_source, model_source
from housemind.forecaster.pairing import CODE_VALID, forget_pc, new_code
from housemind.forecaster.studies import due, last_study, waiting_for_pc
from housemind.forecaster.trainer_api import HORIZONS, report_path, tried_battery, try_battery

DAYS = 7
STUDYING_FOR = timedelta(hours=3)  # a study takes at most two hours on the PC
REPORTS = "study-reports"  # under the data folder: the last drift report of each forecast


class StatusApi:
    def __init__(self, settings, quantities, clock=lambda: datetime.now(UTC)):
        self.settings = settings
        self.quantities = quantities
        self.clock = clock

    def report_path(self, quantity, horizon):
        """Where the last drift report of a forecast is kept; None without a data folder."""
        data_dir = getattr(self.settings, "data_dir", None)
        return report_path(Path(data_dir) / REPORTS, quantity, horizon) if data_dir else None

    def db(self):
        db = sqlite3.connect(self.settings.database("forecaster"), timeout=BUSY_S)
        db.row_factory = sqlite3.Row
        return db

    def build(self, key):
        api = Api(key)
        api.route("GET", "/status", self.status)
        api.route("GET", "/forecasts", self.forecasts)
        api.route("GET", "/questions", self.questions)
        api.route("POST", "/questions/{kind}", self.answer)
        api.route("POST", "/pairing", self.pairing)
        api.route("POST", "/pcs/disconnect", self.disconnect)
        api.route("POST", "/replay/battery", self.replay_battery)
        api.route("GET", "/studies/{quantity}/{horizon}/drift", self.drift_report)
        return api

    def replay_battery(self, request):
        """A battery to try in the one-year replay only (HOUSE-151): the PC plays the year again with it."""
        body = request.body or {}
        db = self.db()
        try:
            return {"tried_battery": try_battery(db, body.get("capacity_kwh"), body.get("power_kw"), self.clock())}
        except (TypeError, ValueError) as e:
            raise ApiError(400, str(e)) from None
        finally:
            db.close()

    def pairing(self, request):
        """A six-digit code, valid ten minutes, for a PC of the home (D-54)."""
        db = self.db()
        try:
            code = new_code(db, self.clock())
        finally:
            db.close()
        return {
            "code": code,
            "valid_minutes": int(CODE_VALID.total_seconds() // 60),
            "port": getattr(self.settings, "trainer_port", 0),
        }

    def disconnect(self, request):
        """A paired PC disconnected from the control page (HOUSE-162): it asks for nothing more until paired again."""
        name = (request.body or {}).get("name")
        db = self.db()
        try:
            if not name or not forget_pc(db, name):
                raise ApiError(404, "no paired PC by that name")
        finally:
            db.close()
        return {"disconnected": name}

    def drift_report(self, request):
        quantity, horizon = request.params["quantity"], request.params["horizon"]
        if quantity not in self.quantities or horizon not in HORIZONS:
            raise ApiError(404, "unknown forecast")
        path = self.report_path(quantity, horizon)
        if path is None or not path.exists():
            raise ApiError(404, "no drift report yet: it comes with the next study of a paired PC")
        return Raw(path.read_bytes(), "text/html; charset=utf-8")

    def quantity(self, db, quantity):
        best = champion(db, quantity)
        model = model_source(best) if best is not None else None
        evaluations = [
            dict(r)
            for r in db.execute(
                "SELECT day, source, pinball, mae, coverage FROM evaluations WHERE quantity = ?"
                " ORDER BY day DESC, source LIMIT ?",
                (quantity, DAYS * 2),
            )
        ]
        drift = db.execute(
            "SELECT checked_at, feature, psi FROM drift WHERE quantity = ?"
            " AND checked_at = (SELECT MAX(checked_at) FROM drift WHERE quantity = ?)",
            (quantity, quantity),
        ).fetchall()
        return {
            "quantity": quantity,
            "in_use": active_source(db, quantity),
            "champion": None if best is None else {"source": model, "trained_at": best["trained_at"]},
            "evaluations": evaluations,
            "drift": [dict(r) for r in drift],
        }

    def studies(self, db):
        """Studies due, the PCs paired and when they last asked, the last study of each quantity (D-59)."""
        last = {}
        for quantity in self.quantities:
            for horizon in sorted(HORIZONS, reverse=True):  # 24h, then 2h
                row = last_study(db, quantity, horizon)
                if row is None:
                    continue
                report = json.loads(row["report"] or "{}")
                cv = report.get("cv") or {}
                name = quantity if horizon == "24h" else f"{quantity} {horizon}"
                last[name] = {
                    "quantity": quantity,
                    "horizon": horizon,
                    "drift_report": bool((path := self.report_path(quantity, horizon)) and path.exists()),
                    "finished_at": row["finished_at"],
                    "window": report.get("window"),
                    "pinball": (cv.get("model") or {}).get("pinball"),
                    "baseline_pinball": (cv.get("baseline") or {}).get("pinball"),
                    "coverage": (report.get("coverage") or {}).get("calibrated"),
                }
        pcs = [dict(r) for r in db.execute("SELECT name, created_at, last_seen_at FROM trainer_tokens ORDER BY name")]
        # at work: taken by a PC in the last hours; a PC switched off mid-study does not stay "studying" (HOUSE-150)
        studying = [
            dict(r)
            for r in db.execute(
                "SELECT quantity, horizon, started_at FROM studies WHERE status = 'due' AND started_at > ?",
                (utc_text(self.clock() - STUDYING_FOR),),
            )
        ]
        skipped = [
            dict(r)
            for r in db.execute(
                "SELECT quantity, horizon, skipped_at FROM studies WHERE status = 'due' AND skipped_at IS NOT NULL"
                " ORDER BY skipped_at DESC"
            )
        ]
        return {
            "due": due(db),
            "studying": studying,  # due and taken by a PC: it is at work (HOUSE-147)
            "skipped": skipped,  # due, but too little recent data for the PC to study (HOUSE-150)
            "replay": self.replay(db),  # the one-year replay of the first study (HOUSE-151)
            "tried_battery": tried_battery(db),
            "waiting_for_pc": bool(waiting_for_pc(db, self.clock())),
            "pcs": pcs,
            "last": last,
            "trainer_port": getattr(self.settings, "trainer_port", 0),  # 0: the add-on's "trainer" option is off
        }

    def replay(self, db):
        row = db.execute("SELECT received_at, report FROM replays ORDER BY id DESC LIMIT 1").fetchone()
        return {"received_at": row["received_at"], **json.loads(row["report"])} if row else None

    def questions(self, request):
        """The questions the data raise for the administrator, and their answers (HOUSE-115)."""
        db = self.db()
        try:
            rows = db.execute("SELECT * FROM questions ORDER BY created_at").fetchall()
            return {"questions": [{**dict(r), "details": json.loads(r["details"])} for r in rows]}
        finally:
            db.close()

    def answer(self, request):
        db = self.db()
        try:
            found = answer(db, request.params["kind"], bool((request.body or {}).get("yes")), self.clock())
            return {**found, "details": json.loads(found["details"])}
        finally:
            db.close()

    def forecasts(self, request):
        """The latest 24-hour forecast of each quantity the planner gets, with its P10-P90 band (HOUSE-111)."""
        db = self.db()
        try:
            found = {}
            for quantity in self.quantities:
                source = active_source(db, quantity)
                rows = db.execute(
                    "SELECT valid_at, p10, p50, p90 FROM forecasts WHERE quantity = ? AND horizon = '24h' AND source = ?"
                    " AND issued_at = (SELECT MAX(issued_at) FROM forecasts WHERE quantity = ? AND horizon = '24h'"
                    " AND source = ?) ORDER BY valid_at",
                    (quantity, source, quantity, source),
                ).fetchall()
                found[quantity] = {"source": source, "steps": [dict(r) for r in rows]}
            return {"forecasts": found}
        finally:
            db.close()

    def status(self, request):
        db = self.db()
        try:
            pending = [
                dict(r)
                for r in db.execute(
                    "SELECT id, quantity, reason, created_at, kind, since FROM training_requests WHERE status = 'pending'"
                    " ORDER BY id"
                )
            ]
            return {
                "baseline": BASELINE,
                "quantities": [self.quantity(db, q) for q in self.quantities],
                "pending": pending,
                "studies": self.studies(db),
            }
        finally:
            db.close()
