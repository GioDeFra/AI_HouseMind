"""The forecaster's internal API for the control page (D-38, D-49, D-51): what each forecast uses and how good
it is, the drift, the trainings that wait for the administrator, and the studies on a paired PC (D-59).

The administrator's answer does not come through here: it is an event (housemind/training/decision), handled
on the forecaster's own thread.
"""

import json
import sqlite3
from datetime import UTC, datetime

from housemind.common.api import Api
from housemind.forecaster.ev import answer
from housemind.forecaster.model import champion
from housemind.forecaster.monitor import BASELINE, active_source, model_source
from housemind.forecaster.studies import due, last_study, waiting_for_pc

DAYS = 7


class StatusApi:
    def __init__(self, settings, quantities, clock=lambda: datetime.now(UTC)):
        self.settings = settings
        self.quantities = quantities
        self.clock = clock

    def db(self):
        db = sqlite3.connect(self.settings.database("forecaster"))
        db.row_factory = sqlite3.Row
        return db

    def build(self, key):
        api = Api(key)
        api.route("GET", "/status", self.status)
        api.route("GET", "/forecasts", self.forecasts)
        api.route("GET", "/questions", self.questions)
        api.route("POST", "/questions/{kind}", self.answer)
        return api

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
            row = last_study(db, quantity)
            if row is not None:
                report = json.loads(row["report"] or "{}")
                cv = report.get("cv") or {}
                last[quantity] = {
                    "finished_at": row["finished_at"],
                    "window": report.get("window"),
                    "pinball": (cv.get("model") or {}).get("pinball"),
                    "baseline_pinball": (cv.get("baseline") or {}).get("pinball"),
                    "coverage": (report.get("coverage") or {}).get("calibrated"),
                }
        pcs = [dict(r) for r in db.execute("SELECT name, created_at, last_seen_at FROM trainer_tokens ORDER BY name")]
        return {"due": due(db), "waiting_for_pc": bool(waiting_for_pc(db, self.clock())), "pcs": pcs, "last": last}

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
