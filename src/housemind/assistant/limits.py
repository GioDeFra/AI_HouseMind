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

from housemind.assistant.llm import LlmUnavailable, headers
from housemind.common.devices import KINDS, within

log = logging.getLogger(__name__)
MAX_NAME = 80
COST_PER_1K_TOKENS_EUR = 0.001  # order of magnitude of the cheap chat models, for the monthly total


def clean(text):
    """Brand or model as plain short text: it ends up inside a prompt."""
    text = " ".join(str(text or "").split())
    return "".join(ch for ch in text if ch.isprintable())[:MAX_NAME]


# what each kind is and what each field means, in the words of a datasheet: a bare "ev_charger" with the name of a
# car, or "max_kw" of a heat pump, left the model unsure, and it answered null (HOUSE-158)
WHAT = {
    "battery": "a home battery storage system",
    "heat_pump": "a heat pump or air conditioner that heats and cools the home",
    "water_heater": "an electric water heater, with a resistance or a heat pump",
    "shiftable_cycle": "a household appliance that runs a programme, such as a washing machine, dishwasher or dryer",
    "dehumidifier": "a dehumidifier",
    "ev_charger": "an electric car charged at home (the brand and model are those of the car, or of its wall charger)",
}
MEANS = {
    ("battery", "capacity_kwh"): "usable energy capacity",
    ("battery", "max_charge_kw"): "maximum continuous charging power",
    ("battery", "max_discharge_kw"): "maximum continuous discharging power",
    ("heat_pump", "max_kw"): "maximum electrical input power, not the heating or cooling output",
    ("heat_pump", "min_kw"): "lowest electrical input power while running; 0 if it only switches on and off",
    ("water_heater", "max_kw"): "electrical power of the resistance or of the compressor",
    ("water_heater", "tank_litres"): "volume of the tank",
    ("water_heater", "cop"): "coefficient of performance; 1 for a plain electric resistance",
    ("shiftable_cycle", "max_kw"): "average electrical power over a standard programme, not the peak",
    ("shiftable_cycle", "cycle_hours"): "length of the standard (eco) programme",
    ("dehumidifier", "max_kw"): "rated electrical input power",
    ("ev_charger", "max_kw"): "highest AC charging power the car takes at home (its on-board charger)",
    ("ev_charger", "min_kw"): "lowest AC charging power, usually 6 A on one phase (about 1.4 kW)",
    ("ev_charger", "capacity_kwh"): "usable capacity of the battery",
}


# any other device, or a field not described above, is told from its label and its unit: a new kind of device
# needs no new words here to get a clear question
UNITS = {
    "kW": "electrical power it draws from (or gives to) the home, not a heating or cooling output",
    "kWh": "usable energy",
    "h": "duration in hours",
    "L": "volume in litres",
    "COP": "coefficient of performance",
}


def meaning(kind, name, unit):
    found = MEANS.get((kind, name))
    if found:
        return found
    words = name.removesuffix(f"_{unit.lower()}").replace("_", " ")
    return f"{words}, {UNITS[unit]}" if unit in UNITS else words


def prompt(kind, brand, model):
    what = WHAT.get(kind) or f"a household device of the kind {KINDS[kind]['label'].lower()}"
    fields = "\n".join(
        f'- "{name}" ({unit}): {meaning(kind, name, unit)}' for name, (unit, *_rest) in KINDS[kind]["fields"].items()
    )
    return (
        f"Device: {what}. Brand: {brand}. Model: {model}.\n"
        "The brand and model may name the device itself or the product it belongs to: answer for this device.\n"
        f"Give these values of this model, from its datasheet:\n{fields}\n"
        "Answer only with a JSON object with those keys and numbers. If the model has several versions, give the "
        "values of the most common one. Use null only for a value this model does not have, or that you cannot give "
        "within about 20 %."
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
        if not (self.url and self.model):
            raise LlmUnavailable("the assistant has no LLM configured (LLM_API_URL, LLM_MODEL)")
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
            headers=headers(self.key),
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
