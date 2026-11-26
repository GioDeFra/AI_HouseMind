"""The planner's internal API for the pages (D-47): the rules of the home as they are kept (D-37, D-41).

Changes do not come through here: they arrive as an event (housemind/rules/changed), so the planner plans
again on its own thread.
"""

import sqlite3

from housemind.common.api import Api
from housemind.common.rules import PROFILE_LABELS
from housemind.planner.job import stored_rules


class PlannerApi:
    def __init__(self, settings, config):
        self.settings = settings
        self.config = config

    def db(self):
        db = sqlite3.connect(self.settings.database("planner"))
        db.row_factory = sqlite3.Row
        return db

    def build(self, key):
        api = Api(key)
        api.route("GET", "/rules", self.rules)
        return api

    def rules(self, request):
        db = self.db()
        try:
            profile, rules, presence = stored_rules(db, self.config.devices)
            changed = db.execute("SELECT MAX(changed_at) AS at, MAX(changed_by) AS by FROM rules").fetchone()
        finally:
            db.close()
        return {
            "profile": profile,
            "profiles": PROFILE_LABELS,
            "rules": rules,
            "presence": presence,
            "changed_at": changed["at"],
            "changed_by": changed["by"],
        }
