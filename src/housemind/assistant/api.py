"""The assistant's internal API for the pages (D-47): limits of a device from brand and model (D-35), the LLM the
user chooses (D-71), the answers to the family's questions and the text of the notifications (D-72)."""

import sqlite3
from zoneinfo import ZoneInfo

from housemind.common.store import BUSY_S
from housemind.assistant.explain import answer, context_of, write
from housemind.assistant.limits import Limits, LlmUnavailable
from housemind.assistant.llm import Llm, month_spend, save_settings
from housemind.common.api import Api, ApiError, Client
from housemind.common.config import ConfigError, load_config


class AssistantApi:
    def __init__(self, settings, limits=None, llm=None, clients=None, redact=None):
        self.settings = settings
        self.llm = llm or Llm(settings.data_dir, redact=redact)
        self.limits = limits or Limits(llm=self.llm)
        key = settings.api_key()
        self.clients = clients or {name: Client(url, key) for name, url in settings.api_urls.items()}

    def build(self, key):
        api = Api(key)
        api.route("POST", "/limits", self.propose)
        api.route("GET", "/spend", self.spend)
        api.route("GET", "/llm", self.llm_settings)
        api.route("PUT", "/llm", self.change_llm)
        api.route("POST", "/chat", self.chat)
        api.route("POST", "/write", self.write)
        return api

    def db(self):
        db = sqlite3.connect(self.settings.database("assistant"), timeout=BUSY_S)
        db.row_factory = sqlite3.Row
        return db

    def propose(self, request):
        body = request.body or {}
        db = self.db()
        try:
            return self.limits.propose(db, body.get("kind"), body.get("brand"), body.get("model"))
        except LlmUnavailable as e:
            raise ApiError(503, f"{e}: enter the values by hand") from None
        finally:
            db.close()

    def spend(self, request):
        db = self.db()
        try:
            return {"months": [dict(r) for r in db.execute("SELECT * FROM llm_spend ORDER BY month DESC LIMIT 12")]}
        finally:
            db.close()

    def llm_settings(self, request):
        """The LLM as set, without its key, and the spending of the month."""
        db = self.db()
        try:
            return {**self.llm.settings().shown(), "spent_eur": month_spend(db, self.llm.month())}
        finally:
            db.close()

    def change_llm(self, request):
        return save_settings(self.settings.data_dir, request.body or {})

    def part(self, service, path):
        """What a service answers, or None: an answer needs the plan, not every service."""
        try:
            return self.clients[service].get(path)
        except (KeyError, ApiError):
            return None

    def timezone(self):
        """The home's time zone, for the hours of the answers; None before the setup."""
        try:
            return ZoneInfo(load_config(self.settings.house_config).home.timezone)
        except (AttributeError, ConfigError, OSError, ValueError):
            return None

    def chat(self, request):
        """An answer to the family's question, from the plan of now. Only the question is read from the body."""
        context = context_of(
            self.part("planner", "/dashboard"),
            self.part("planner", "/rules"),
            self.part("forecaster", "/forecasts"),
            self.timezone(),
        )
        db = self.db()
        try:
            return answer(self.llm, db, (request.body or {}).get("question"), context)
        finally:
            db.close()

    def write(self, request):
        """The text of a notification the rules decided (D-72)."""
        body = request.body or {}
        db = self.db()
        try:
            return write(self.llm, db, str(body.get("template") or ""), body.get("facts") or {})
        finally:
            db.close()
