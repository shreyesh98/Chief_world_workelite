"""Model routing: a small model for small questions, a big model for big answers.

Pure rules on the rewrite result (no model call, < 1 ms):
  small  - one step, no action, short question, no "why / explain / compare / everything"
           -> gemini-3.1-flash-lite, no tools (facts are prefetched), 3 records, short output
  big    - several steps, an action, a follow-up, or an explanation
           -> gemini-2.5-flash with tools, 5 records, longer output
Measured here: first token about 0.6 s (small) vs about 0.7-0.8 s (big); gemini-2.5-pro needs about 3.6 s of
thinking before its first token, so it is never routed to (a person can still pick it).
"""
from __future__ import annotations

import os
import re

SMALL = os.environ.get("CHIEF_SMALL_MODEL", "gemini-3.1-flash-lite")
BIG = os.environ.get("CHIEF_BIG_MODEL", "gemini-2.5-flash")
BIG_WORDS = re.compile(r"\b(why|explain|compare|summar|everything|all of|detail|walk me|step by step|full picture|what changed)\b", re.I)

TIERS = {
    "small": {"model": SMALL, "tools": False, "k": 3, "record_chars": 260, "max_tokens": 220, "history": 2},
    "big": {"model": BIG, "tools": True, "k": 5, "record_chars": 380, "max_tokens": 450, "history": 4},
}


def route(rewrite: dict, message: str, history: list[dict], requested: str | None) -> dict:
    """Return the tier config plus why it was chosen."""
    big_reasons = []
    if len(rewrite["intents"]) > 1:
        big_reasons.append(f"{len(rewrite['intents'])} steps")
    if rewrite["wants_action"]:
        big_reasons.append("action requested")
    if history:
        big_reasons.append("follow-up")
    if len(message.split()) > 16:
        big_reasons.append("long question")
    if BIG_WORDS.search(message):
        big_reasons.append("asks for an explanation")
    tier = "big" if big_reasons else "small"
    cfg = dict(TIERS[tier], tier=tier, why=", ".join(big_reasons) or "one step, short factual question")
    if requested and requested != "auto":
        cfg.update(model=requested, why=f"chosen by user ({cfg['why']})")
    return cfg
