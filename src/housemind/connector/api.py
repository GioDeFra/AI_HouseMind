"""The connector's internal API for the pages (D-47): what Home Assistant has, and the user's data.

Each request opens its own connection to the connector's database, as the trainer API does: SQLite in WAL
mode lets the pages read while the five-minute job writes.
"""

import sqlite3
from datetime import UTC, datetime

from housemind.common.api import Api
from housemind.connector.setup import SetupReads, home_assistant_view, users


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


class ConnectorApi:
    def __init__(self, settings, config, home_assistant, clock=None):
        self.settings = settings
        self.config = config
        self.home_assistant = home_assistant
        self.clock = clock or (lambda: datetime.now(UTC))

    def db(self):
        return connect(self.settings.database("connector"))

    def build(self, key):
        api = Api(key)
        api.route("GET", "/setup/home-assistant", self.setup_view)
        api.route("GET", "/users", self.users)
        return api

    def setup_view(self, request):
        with self.home_assistant() as ha:
            return home_assistant_view(ha, self.clock())

    def users(self, request):
        with self.home_assistant() as ha:
            return {"users": users(SetupReads(ha))}
