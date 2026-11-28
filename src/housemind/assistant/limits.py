"""Technical limits of a device from its brand and model, asked to the LLM (D-35).

Only the kind, the brand and the model leave the home: nothing about the home itself (RNF-01). The answer is
a proposal: only the fields of that kind are kept, only inside their plausible range (common/devices.py), and
the user confirms them in the setup. Without network or without a key the call fails and the user types the
values (D-07). Every call is counted in the month's spending (RNF-06).
"""

import json
import logging
import os
from datetime import UTC, datetime
from urllib.request import Request, urlopen

from housemind.assistant.llm import LlmUnavailable
from housemind.common.devices import KINDS, within

log = logging.getLogger(__name__)
MAX_NAME = 80
COST_PER_1K_TOKENS_EUR = 0.001  # order of magnitude of the cheap chat models, for the monthly total


def clean(text):
    """Brand or model as plain short text: it ends up inside a prompt."""
    text = " ".join(str(text or "").split())
    return "".join(ch for ch in text if ch.isprintable())[:MAX_NAME]


def prompt(kind, brand, model):
    fields = ", ".join(f'"{name}" ({unit})' for name, (unit, *_rest) in KINDS[kind]["fields"].items())
    return (
        f"Device kind: {kind}. Brand: {brand}. Model: {model}.\n"
        f"Give the manufacturer's technical data for these fields: {fields}. "
        "Answer only with a JSON object with those keys and numbers; use null for a value you do not know. "
        "Do not guess."
    )


def answer_json(text):
    """The JSON object in the model's answer, also when it comes inside a code block."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise LlmUnavailable("the answer holds no JSON object")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        raise LlmUnavailable(f"the answer is not valid JSON ({e})") from None


class Limits:
    def __init__(self, env=None, opener=urlopen, clock=None, timeout_s=30, llm=None):
        # with ``llm`` the LLM the user set in the setup, its price and its monthly limit (D-71)
        self.llm = llm
        env = os.environ if env is None else env
        self.url = env.get("LLM_API_URL")
        self.model = env.get("LLM_MODEL")
        self.key = env.get("LLM_API_KEY")
        self.opener = opener
        self.clock = clock or (lambda: datetime.now(UTC))
        self.timeout_s = timeout_s

    def ask(self, text):
        if not (self.url and self.model and self.key):
            raise LlmUnavailable("the assistant has no LLM configured (LLM_API_URL, LLM_MODEL, LLM_API_KEY)")
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": "You give technical data of household appliances, as JSON only."},
                {"role": "user", "content": text},
            ],
            "temperature": 0,
        }
        request = Request(  # noqa: S310 - address from the add-on options, http(s) only
            self.url,
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
            method="POST",
        )
        if not request.full_url.startswith(("http://", "https://")):
            raise LlmUnavailable("the LLM address must be http or https")
        try:
            with self.opener(request, timeout=self.timeout_s) as response:
                return json.loads(response.read())
        except (OSError, ValueError) as e:
            raise LlmUnavailable(f"the LLM did not answer ({type(e).__name__})") from None

    def propose(self, db, kind, brand, model):
        """{"values": {...}, "dropped": [...]} for a device; raises LlmUnavailable."""
        if kind not in KINDS:
            raise ValueError(f"unknown kind of device {kind!r}")
        brand, model = clean(brand), clean(model)
        if not brand or not model:
            raise ValueError("brand and model are needed")
        if self.llm is not None:
            messages = [
                {"role": "system", "content": "You give technical data of household appliances, as JSON only."},
                {"role": "user", "content": prompt(kind, brand, model)},
            ]
            raw = answer_json(self.llm.chat(db, messages, temperature=0))
        else:
            reply = self.ask(prompt(kind, brand, model))
            self.count(db, reply.get("usage", {}).get("total_tokens", 0))
            try:
                raw = answer_json(reply["choices"][0]["message"]["content"])
            except (KeyError, IndexError, TypeError):
                raise LlmUnavailable("unexpected answer from the LLM") from None
        values = within(kind, raw if isinstance(raw, dict) else {})
        dropped = sorted(k for k in KINDS[kind]["fields"] if raw.get(k) is not None and k not in values)
        log.info("limits proposed for a %s: %d values, %d dropped", kind, len(values), len(dropped))
        return {"kind": kind, "brand": brand, "model": model, "values": values, "dropped": dropped}

    def count(self, db, tokens):
        month = self.clock().strftime("%Y-%m")
        with db:
            db.execute(
                "INSERT INTO llm_spend (month, requests, tokens, cost_eur) VALUES (?, 1, ?, ?)"
                " ON CONFLICT (month) DO UPDATE SET requests = requests + 1, tokens = tokens + excluded.tokens,"
                " cost_eur = cost_eur + excluded.cost_eur",
                (month, tokens, tokens / 1000 * COST_PER_1K_TOKENS_EUR),
            )
