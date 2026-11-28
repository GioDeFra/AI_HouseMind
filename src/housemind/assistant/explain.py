"""The assistant's answers (D-71): questions of the family about the plan, each decision explained.

Only what the answer needs leaves the home: the plan of the next 24 hours, the advice, the forecasts in use (one
value an hour), the rules and the comfort now; never the history of the readings (RNF-01). Without an LLM, over the
month's limit or offline, the answer is a plain text built from the same plan.
"""

import json
import logging

from housemind.assistant.llm import LlmUnavailable

log = logging.getLogger(__name__)
SYSTEM = (
    "Sei l'assistente di HouseMind, che pianifica i consumi di una casa. Rispondi in italiano, in modo breve e "
    "concreto, usando solo i dati del contesto JSON: il piano delle prossime 24 ore per dispositivo (kW per ora), "
    "i consigli, le previsioni, le regole della casa e il comfort. Se il contesto non basta, dillo."
)
MAX_QUESTION = 500
HOURS = 24


def rounded(values, digits=2):
    return [None if v is None else round(float(v), digits) for v in values[:HOURS]]


def context_of(dashboard, rules, forecasts):
    """The context of an answer: what the plan decided and why, nothing of the past."""
    plan = (dashboard or {}).get("plan") or {}
    return {
        "piano": {
            "ore": (plan.get("hours") or [])[:HOURS],
            "dispositivi_kw": {d: rounded(kw) for d, kw in (plan.get("devices") or {}).items()},
            "batteria_kwh": rounded(plan.get("soc_kwh") or []),
            "risparmio_previsto_eur": plan.get("saving_eur"),
            "piano_di_sicurezza": plan.get("reason") if plan.get("fallback") else None,
        },
        "consigli": [a.get("text") for a in (dashboard or {}).get("advice") or []],
        "risparmio_oggi_eur": (dashboard or {}).get("saving_today_eur"),
        "comfort": (dashboard or {}).get("comfort"),
        "previsioni_kw": {
            quantity: rounded([s.get("p50") for s in found.get("steps", [])])
            for quantity, found in ((forecasts or {}).get("forecasts") or {}).items()
        },
        "regole": [
            {"tipo": r.get("type"), "dispositivo": r.get("device"), **(r.get("params") or {})}
            for r in (rules or {}).get("rules") or []
        ],
        "livello_di_comfort": (rules or {}).get("comfort_level"),
    }


def template_answer(context):
    """The answer without an LLM: the plan in a few plain sentences."""
    advice = context.get("consigli") or []
    parts = ["Ecco cosa prevede il piano: " + " ".join(advice)] if advice else ["Per ora il piano non chiede nulla."]
    saving = (context.get("piano") or {}).get("risparmio_previsto_eur")
    if saving is not None:
        parts.append(f"Risparmio previsto nelle prossime 24 ore: {saving:.2f} €.".replace(".", ",", 1))
    if (context.get("piano") or {}).get("piano_di_sicurezza"):
        parts.append("Il piano è quello di sicurezza: ogni dispositivo resta sul suo controllo.")
    parts.append(
        "HouseMind sposta i consumi nelle ore con più sole o con il prezzo più basso, nei limiti delle regole."
    )
    return " ".join(parts)


def answer(llm, db, question, context):
    """{"answer", "source"}: from the LLM, or ``template`` when it cannot be used."""
    question = " ".join(str(question or "").split())[:MAX_QUESTION]
    if not question:
        raise ValueError("a question is needed")
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Contesto: {json.dumps(context, ensure_ascii=False)}\n\nDomanda: {question}"},
    ]
    try:
        return {"answer": llm.chat(db, messages).strip(), "source": "llm"}
    except LlmUnavailable as e:
        log.info("answer from the template: %s", e)
        return {"answer": template_answer(context), "source": "template", "why": str(e)}


def write(llm, db, template, facts):
    """A notification's text (D-72): the rules decided it and wrote ``template``; the LLM may only reword it."""
    messages = [
        {
            "role": "system",
            "content": "Riscrivi in italiano questa notifica di HouseMind in una o due frasi chiare, senza aggiungere "
            "fatti e senza cambiare numeri o orari.",
        },
        {"role": "user", "content": f"Notifica: {template}\nDati: {json.dumps(facts, ensure_ascii=False)}"},
    ]
    try:
        text = llm.chat(db, messages).strip()
        return {"text": text or template, "source": "llm" if text else "template"}
    except LlmUnavailable:
        return {"text": template, "source": "template"}
