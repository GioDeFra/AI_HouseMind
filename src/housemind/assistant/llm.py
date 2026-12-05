"""The LLM the user chooses (D-71): an HTTP API that speaks the chat-completions format most providers and local
servers accept (D-23). No provider is written in the code: address, model and key come from the setup.

The key is a secret of the add-on: it is kept in a file of the assistant's data folder that only the add-on reads
(mode 600), never in the home file, never sent back to the pages, and hidden in the logs. A model on a machine of
the home (Ollama, llama.cpp) needs no key: then no Authorization header is sent. Every call counts its tokens at the price per
1000 tokens the user sets; once the month's spending reaches the limit, the assistant stops calling until the next
month and HouseMind keeps working with plain templates.
"""

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from urllib.request import Request, urlopen

PRICE_PER_1K_EUR = 0.001  # order of magnitude of the cheap chat models, until the user sets the real one
MONTHLY_LIMIT_EUR = 5.0  # RNF-06


class LlmUnavailable(RuntimeError):
    """No LLM set, no network, the month's limit reached or an answer that cannot be read: use a template."""


@dataclass
class LlmSettings:
    base_url: str | None = None
    model: str | None = None
    key: str | None = None
    price_per_1k_eur: float = PRICE_PER_1K_EUR
    monthly_limit_eur: float = MONTHLY_LIMIT_EUR

    @property
    def ready(self):
        return bool(self.base_url and self.model)

    def shown(self):
        """What the pages may see: everything but the key."""
        found = {k: v for k, v in asdict(self).items() if k != "key"}
        return {**found, "has_key": bool(self.key)}

    def url(self):
        """The chat-completions address: the base URL of the API, or the full address of older settings."""
        base = (self.base_url or "").rstrip("/")
        return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def secret_file(data_dir):
    return data_dir / "secrets" / "llm.json"


def load_settings(data_dir=None, env=None):
    """The settings saved from the setup; without them, the add-on options LLM_API_URL, LLM_MODEL, LLM_API_KEY."""
    env = os.environ if env is None else env
    path = secret_file(data_dir) if data_dir is not None else None
    if path is not None and path.exists():
        return LlmSettings(**json.loads(path.read_text()))
    return LlmSettings(env.get("LLM_API_URL"), env.get("LLM_MODEL"), env.get("LLM_API_KEY"))


def save_settings(data_dir, values, env=None):
    """Keep what the setup sends; an empty key keeps the one already saved. Return what the pages may see."""
    current = load_settings(data_dir, env)
    base_url = values.get("base_url", current.base_url)
    if base_url and not str(base_url).startswith(("http://", "https://")):
        raise ValueError("the address of the LLM must start with http:// or https://")
    found = LlmSettings(
        base_url=base_url or None,
        model=values.get("model", current.model) or None,
        # an empty key keeps the saved one; "no key" removes it, for a model of the home
        key=None if values.get("no_key") else values.get("key") or current.key,
        price_per_1k_eur=float(values.get("price_per_1k_eur", current.price_per_1k_eur)),
        monthly_limit_eur=float(values.get("monthly_limit_eur", current.monthly_limit_eur)),
    )
    if found.price_per_1k_eur < 0 or found.monthly_limit_eur < 0:
        raise ValueError("price and limit cannot be negative")
    path = secret_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(found)))
    temporary.chmod(0o600)
    temporary.replace(path)
    return found.shown()


def month_spend(db, month):
    row = db.execute("SELECT cost_eur FROM llm_spend WHERE month = ?", (month,)).fetchone()
    return row[0] if row else 0.0


def headers(key):
    """The headers of a call: the key only when there is one."""
    found = {"Content-Type": "application/json"}
    if key:
        found["Authorization"] = f"Bearer {key}"
    return found


class Llm:
    def __init__(self, data_dir=None, env=None, opener=urlopen, clock=None, timeout_s=30, redact=None):
        self.data_dir, self.env = data_dir, env
        self.redact = redact  # the service's log filter, told of the key saved from the setup
        self.opener = opener
        self.clock = clock or (lambda: datetime.now(UTC))
        self.timeout_s = timeout_s

    def settings(self):
        found = load_settings(self.data_dir, self.env)
        if self.redact is not None:
            self.redact.add(found.key)
        return found

    def month(self):
        return self.clock().strftime("%Y-%m")

    def available(self, db):
        """Why the LLM cannot be called now, or None."""
        settings = self.settings()
        if not settings.ready:
            return "no LLM set"
        if month_spend(db, self.month()) >= settings.monthly_limit_eur:
            return "monthly spending limit reached"
        return None

    def chat(self, db, messages, temperature=0.2):
        """The answer's text; raises LlmUnavailable."""
        why = self.available(db)
        if why:
            raise LlmUnavailable(why)
        settings = self.settings()
        body = {"model": settings.model, "messages": messages, "temperature": temperature}
        request = Request(  # noqa: S310 - address from the setup, http(s) only
            settings.url(),
            data=json.dumps(body).encode(),
            headers=headers(settings.key),
            method="POST",
        )
        if not request.full_url.startswith(("http://", "https://")):
            raise LlmUnavailable("the LLM address must be http or https")
        try:
            with self.opener(request, timeout=self.timeout_s) as response:
                reply = json.loads(response.read())
        except (OSError, ValueError) as e:
            raise LlmUnavailable(f"the LLM did not answer ({type(e).__name__})") from None
        self.count(db, (reply.get("usage") or {}).get("total_tokens", 0), settings.price_per_1k_eur)
        try:
            return reply["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LlmUnavailable("unexpected answer from the LLM") from None

    def count(self, db, tokens, price_per_1k):
        with db:
            db.execute(
                "INSERT INTO llm_spend (month, requests, tokens, cost_eur) VALUES (?, 1, ?, ?)"
                " ON CONFLICT (month) DO UPDATE SET requests = requests + 1, tokens = tokens + excluded.tokens,"
                " cost_eur = cost_eur + excluded.cost_eur",
                (self.month(), tokens, tokens / 1000 * price_per_1k),
            )
