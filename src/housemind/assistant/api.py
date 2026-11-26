"""The assistant's internal API for the pages (D-47): limits of a device from brand and model (D-35)."""

import sqlite3

from housemind.assistant.limits import Limits, LlmUnavailable
from housemind.common.api import Api, ApiError


class AssistantApi:
    def __init__(self, settings, limits=None):
        self.settings = settings
        self.limits = limits or Limits()

    def build(self, key):
        api = Api(key)
        api.route("POST", "/limits", self.propose)
        api.route("GET", "/spend", self.spend)
        return api

    def db(self):
        db = sqlite3.connect(self.settings.database("assistant"))
        db.row_factory = sqlite3.Row
        return db

    def propose(self, request):
        body = request.body or {}
        db = self.db()
        try:
            return self.limits.propose(db, body.get("kind"), body.get("brand"), body.get("model"))
        except LlmUnavailable as e:
            raise ApiError(503, f"{e}: inserisci i valori a mano") from None
        finally:
            db.close()

    def spend(self, request):
        db = self.db()
        try:
            return {"months": [dict(r) for r in db.execute("SELECT * FROM llm_spend ORDER BY month DESC LIMIT 12")]}
        finally:
            db.close()
