"""The assistant on an LLM chosen by the user (HOUSE-112, D-71, D-23), against a fake HTTP server."""

import json
import stat
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_setup import FakeConnector, ask, web_settings

from housemind.assistant.api import AssistantApi
from housemind.assistant.explain import answer, context_of, write
from housemind.assistant.limits import Limits
from housemind.assistant.llm import Llm, LlmUnavailable, load_settings, save_settings, secret_file
from housemind.assistant.schema import MIGRATIONS
from housemind.common.api import Client
from housemind.common.store import open_store
from housemind.web.server import Web

NOW = datetime(2026, 3, 5, 10, tzinfo=UTC)
DASHBOARD = {
    "plan": {"hours": ["2026-03-05T10:00:00+00:00"], "devices": {"battery": [1.2]}, "saving_eur": 0.8},
    "advice": [{"device": "battery", "text": "Carica la batteria 11:00-14:00."}],
    "saving_today_eur": 0.3,
    "comfort": {"temperature": 21.0},
}
RULES = {
    "rules": [{"type": "battery_reserve", "device": "battery", "params": {"percent": 10}}],
    "comfort_level": "balanced",
}
FORECASTS = {"forecasts": {"consumption": {"source": "model-v1", "steps": [{"p50": 0.51234}] * 30}}}


class FakeLlm:
    """An OpenAI-compatible chat-completions server: remembers what it got, answers with a fixed text."""

    def __init__(self, content="La batteria si carica a mezzogiorno col sole.", tokens=1000):
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.requests.append({"path": self.path, "auth": self.headers["Authorization"], "body": body})
                reply = {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": tokens}}
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def fake():
    server = FakeLlm()
    yield server
    server.close()


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "assistant.sqlite", MIGRATIONS)


def configured(tmp_path, fake, **extra):
    save_settings(tmp_path, {"base_url": fake.url, "model": "any-model", "key": "secret-key-123", **extra}, env={})
    return Llm(tmp_path, env={}, clock=lambda: NOW)


@pytest.mark.requirement("RNF-01")
def test_the_key_is_a_secret_of_the_add_on_and_never_shown(tmp_path, fake):
    shown = save_settings(tmp_path, {"base_url": fake.url, "model": "m", "key": "secret-key-123"}, env={})
    assert "key" not in shown and shown["has_key"]
    path = secret_file(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = save_settings(tmp_path, {"model": "other", "key": ""}, env={})  # an empty key keeps the saved one
    assert again["model"] == "other" and load_settings(tmp_path, {}).key == "secret-key-123"
    with pytest.raises(ValueError, match="http"):
        save_settings(tmp_path, {"base_url": "ftp://x"}, env={})
    assert load_settings(tmp_path / "none", {"LLM_API_URL": "https://a/v1", "LLM_MODEL": "m", "LLM_API_KEY": "k"}).ready


@pytest.mark.requirement("RNF-01")
def test_an_answer_sends_only_the_plan_and_the_rules(tmp_path, fake, db):
    llm = configured(tmp_path, fake)
    context = context_of(DASHBOARD, RULES, FORECASTS)
    found = answer(llm, db, "Perché carica la batteria a mezzogiorno?", context)
    assert found == {"answer": "La batteria si carica a mezzogiorno col sole.", "source": "llm"}
    (sent,) = fake.requests
    assert sent["path"] == "/v1/chat/completions" and sent["auth"] == "Bearer secret-key-123"
    assert sent["body"]["model"] == "any-model"
    text = sent["body"]["messages"][1]["content"]
    assert "Carica la batteria 11:00-14:00." in text and "battery_reserve" in text
    assert len(context["previsioni_kw"]["consumption"]) == 24 and context["previsioni_kw"]["consumption"][0] == 0.51
    assert "readings" not in text and "observations" not in text  # never the history


@pytest.mark.requirement("RNF-06")
def test_the_monthly_limit_stops_the_llm_and_the_template_answers(tmp_path, fake, db):
    llm = configured(tmp_path, fake, price_per_1k_eur=1.0, monthly_limit_eur=2.0)
    context = context_of(DASHBOARD, RULES, FORECASTS)
    assert answer(llm, db, "Quanto risparmio?", context)["source"] == "llm"
    assert answer(llm, db, "Quanto risparmio?", context)["source"] == "llm"  # 2 € spent: the limit is reached
    over = answer(llm, db, "Quanto risparmio?", context)
    assert over["source"] == "template" and "limite di spesa" in over["why"]
    assert "Carica la batteria 11:00-14:00." in over["answer"] and len(fake.requests) == 2


@pytest.mark.requirement("RNF-04")
def test_without_an_llm_or_offline_everything_answers_with_templates(tmp_path, db):
    context = context_of(DASHBOARD, RULES, FORECASTS)
    unset = answer(Llm(tmp_path, env={}), db, "Che cosa fa oggi la casa?", context)
    assert unset["source"] == "template" and unset["why"] == "nessun LLM impostato"
    save_settings(tmp_path, {"base_url": "http://127.0.0.1:9/v1", "model": "m", "key": "k"}, env={})
    offline = Llm(tmp_path, env={}, timeout_s=1)
    assert answer(offline, db, "Che cosa fa oggi la casa?", context)["source"] == "template"
    assert (
        write(offline, db, "Arriva il sole: avvia la lavatrice.", {})["text"] == "Arriva il sole: avvia la lavatrice."
    )
    with pytest.raises(ValueError):
        answer(offline, db, "   ", context)
    with pytest.raises(LlmUnavailable):
        Limits(llm=Llm(tmp_path / "none", env={})).propose(db, "battery", "Tesla", "Powerwall")


class Planner:
    def get(self, path):
        return {"/dashboard": DASHBOARD, "/rules": RULES, "/forecasts": FORECASTS}[path]


@pytest.mark.requirement("RF-12")
def test_the_family_asks_from_the_dashboard_and_the_administrator_sets_the_llm(tmp_path, fake):
    settings = SimpleNamespace(
        data_dir=tmp_path, database=lambda name: tmp_path / f"{name}.sqlite", api_key=lambda: "k" * 32, api_urls={}
    )
    open_store(tmp_path / "assistant.sqlite", MIGRATIONS).close()
    assistant = AssistantApi(
        settings, llm=Llm(tmp_path, env={}), clients={"planner": Planner(), "forecaster": Planner()}
    )
    server = assistant.build("k" * 32).serve(0, host="127.0.0.1")
    clients = {"connector": FakeConnector(), "assistant": Client(f"http://127.0.0.1:{server.server_port}", "k" * 32)}
    web = Web(web_settings(tmp_path), clients=clients).serve(0, host="127.0.0.1")
    url = f"http://127.0.0.1:{web.server_port}"
    try:
        status, found = ask(url, "/api/chat", user="u2", body={"question": "Che fa la casa?"}, method="POST")
        assert status == 200 and found["source"] == "template"  # nothing set yet
        assert ask(url, "/api/llm", user="u2")[0] == 403  # only an administrator sets the LLM
        body = {"base_url": fake.url, "model": "any-model", "key": "secret-key-123"}
        assert ask(url, "/api/llm", user="u1", body=body, method="PUT")[0] == 200
        status, shown = ask(url, "/api/llm", user="u1")
        assert status == 200 and shown["has_key"] and "secret-key-123" not in json.dumps(shown)
        status, found = ask(url, "/api/chat", user="u2", body={"question": "Che fa la casa?"}, method="POST")
        assert found["source"] == "llm" and fake.requests
        home = Path(settings.data_dir) / "home.yaml"
        assert not home.exists() or "secret-key-123" not in yaml.safe_dump(yaml.safe_load(home.read_text()))
    finally:
        web.shutdown()
        server.shutdown()
