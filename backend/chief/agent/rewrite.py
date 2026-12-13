"""Query rewrite + intent routing.

1. Rules (always, instant): route the question to the five steps by keywords and expand the search query
   with the words the records actually use ("booked" -> HOLD, delivered, booking desk ...).
2. Model (only when it helps: there is chat history to resolve, or the question is very short): a small
   Gemini model rewrites a follow-up like "and who signed it?" into a standalone question and adds intents.
   If the model fails or is slow, the rule result is used. Intents are the UNION of both, for recall.
"""
from __future__ import annotations

import json
import re

from . import llm
from . import resilience as rz

STEPS = ["agreement", "price", "approval", "followup", "next"]

RULES = {
    "agreement": r"agreement|contract|rider|schedule|lot\b|address|desk|which supplier|which kavya|sender|signed|clause|terms",
    "price": r"price|increase|cost|%|percent|rupee|\binr\b|quote|expensive|fee|charge|tariff|year.?one|recurring|deposit|mobilis",
    "approval": r"approv|\bvp\b|vikram|finance|sign.?off|cleared|exception|pause|limit|policy|budget",
    "followup": r"\bdone\b|\bbus(es)?\b|reserv|book|secur|hold|deliver|sent|reply|replied|owner|owned|arjun|promise|receipt|follow",
    "next": r"next|what should|who needs|do now|before (five|5)|remind|draft|prepare|action|responsible|what now",
}
ACTION = r"\b(prepare|draft|remind|set (a|the) reminder|write (to|the)|send (a|the)|secure them|hold them)\b"
EXPAND = {
    "followup": "HOLD request delivered booking desk receipt sent",
    "price": "quotation tariff letter fleet dispatch mobilisation",
    "approval": "sign-off exception approved cleared VP Finance policy",
    "agreement": "signed agreement rider amendment schedule booking clause",
    "next": "reminder owner handoff due",
}
SCHEMA = {
    "type": "object",
    "properties": {
        "standalone_question": {"type": "string"},
        "search_query": {"type": "string"},
        "intents": {"type": "array", "items": {"type": "string", "enum": STEPS}},
        "wants_action": {"type": "boolean"},
        "in_scope": {"type": "boolean"},
    },
    "required": ["standalone_question", "search_query", "intents", "wants_action", "in_scope"],
}
PROMPT = """You rewrite questions for a search over one supplier-renewal task (12 night-shift buses, a booking HOLD
before 5 pm, a price increase, VP/Finance approvals, who owns the follow-up).
Conversation so far:
{history}
Latest message: {message}
Return JSON: standalone_question (resolve pronouns using the conversation), search_query (keywords the records
would contain), intents (which of agreement, price, approval, followup, next are needed), wants_action (the user
wants a reminder or draft prepared), in_scope (false only if unrelated to this renewal)."""


def rules(message: str) -> dict:
    text = message.lower()
    intents = [s for s in STEPS if re.search(RULES[s], text)]
    if not intents:
        intents = list(STEPS)  # unclear question: run every step (recall over speed)
    wants_action = bool(re.search(ACTION, text))
    if wants_action and "next" not in intents:
        intents.append("next")
    query = message + " " + " ".join(EXPAND[s] for s in intents)
    return {"standalone_question": message, "search_query": query, "intents": intents,
            "wants_action": wants_action, "in_scope": True, "mode": "rules"}


def needs_model(message: str, history: list[dict]) -> bool:
    return bool(history) or len(message.split()) < 4


def rewrite(message: str, history: list[dict], deadline: rz.Deadline | None = None, use_model: bool = True) -> dict:
    base = rules(message)
    if not use_model or not needs_model(message, history):
        return base
    from google.genai import types
    convo = "\n".join(f"{h['role']}: {h['text'][:400]}" for h in history[-6:]) or "(none)"
    try:
        resp, used, notes = llm.generate(
            llm.REWRITE_MODEL, PROMPT.format(history=convo, message=message),
            types.GenerateContentConfig(temperature=0, response_mime_type="application/json",
                                        response_json_schema=SCHEMA), deadline=deadline)
        out = json.loads(resp.text)
        intents = [s for s in STEPS if s in set(out.get("intents", [])) | set(base["intents"])]
        merged = rules(out.get("standalone_question") or message)
        return {
            "standalone_question": out.get("standalone_question") or message,
            "search_query": (out.get("search_query") or "") + " " + merged["search_query"],
            "intents": intents or base["intents"],
            "wants_action": bool(out.get("wants_action")) or base["wants_action"],
            "in_scope": bool(out.get("in_scope", True)),
            "mode": f"model:{used}",
        }
    except Exception as err:  # noqa: BLE001 - fall back to rules
        return dict(base, mode="rules (model unavailable)", error=str(err)[:120])
