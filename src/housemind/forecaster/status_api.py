"""The forecaster's internal API for the control page (D-38, D-49, D-51): what each forecast uses and how good
it is, the drift, and the trainings that wait for the administrator.

The administrator's answer does not come through here: it is an event (housemind/training/decision), handled
on the forecaster's own thread.
"""

import sqlite3

from housemind.common.api import Api
from housemind.forecaster.model import champion
from housemind.forecaster.monitor import BASELINE, active_source, model_source

DAYS = 7


class StatusApi:
    def __init__(self, settings, quantities):
        self.settings = settings
        self.quantities = quantities

    def db(self):
        db = sqlite3.connect(self.settings.database("forecaster"))
        db.row_factory = sqlite3.Row
        return db

    def build(self, key):
        api = Api(key)
        api.route("GET", "/status", self.status)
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

    def status(self, request):
        db = self.db()
        try:
            pending = [
                dict(r)
                for r in db.execute(
                    "SELECT id, quantity, reason, created_at FROM training_requests WHERE status = 'pending' ORDER BY id"
                )
            ]
            return {
                "baseline": BASELINE,
                "quantities": [self.quantity(db, q) for q in self.quantities],
                "pending": pending,
            }
        finally:
            db.close()
