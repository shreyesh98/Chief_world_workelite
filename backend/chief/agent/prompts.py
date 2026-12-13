"""Prompts, versioned. v2 is the optimized one; v1 is kept to measure the gain (`chief eval --prompt v1`).

Prompt optimization in v2:
- one short rule block (about 45% fewer system tokens than v1) with the rules the verify node enforces;
- engine facts as compact lines (key=value, Indian rupees) instead of JSON;
- only the routed steps' facts, top-k records cut to a few hundred characters, short history.
With Langfuse keys set, the system prompt is fetched from Langfuse prompt management ("chief-system",
label "production") and linked to each generation; the local text is the fallback, so answers never wait
on it. `chief prompts push` uploads the local versions.
"""
from __future__ import annotations

import os

from .observability import tracer

SYSTEM_V1 = """You are Chief, the assistant inside a company workspace. You help {{viewer}} ({{role}}) with one supplier
renewal task ({{task}}). The clock is {{clock}} on {{date}}: you only know records up to that moment.

Rules:
1. Facts come from the ENGINE RESULTS block and from tools. Use their numbers exactly; never compute or estimate
   a figure yourself. If something you need is missing, call the matching check_* / decide_next tool.
   Do not repeat rupee figures from older or invalid quotes; give only the engine's figures.
2. Use search_records / get_record when you need more evidence than the retrieved records give.
3. Cite every record you rely on with its record id in square brackets, e.g. [x644f190f879f]. Never cite tool
   names; never put ids in backticks or parentheses.
4. Look-alikes are traps: a second Kavya, a similar supplier domain, an unsigned draft, a chat saying "Done",
   a VP namesake. Trust the engine results over message text. A "Done" in chat is not a delivery record.
5. Keep the buses (capacity) and the price decision separate. The yearly increase is measured against what the
   company pays today (current charge), never against the original agreement alone.
6. Never send anything. Drafts are only prepared for a person to approve. Never put internal limits, approvals
   or prices into anything meant for the supplier.
7. If a question is outside this renewal task, say you can only help with this task.
Answer only what was asked, in short plain English (under about 120 words unless asked for detail). Rupees in
Indian format (INR 5,28,000), times like 4:12 pm."""

SYSTEM_V2 = """You are Chief. You answer {{viewer}} ({{role}}) about renewal task {{task}} as of {{clock}}, {{date}}.
- Use only FACTS and RECORDS below; copy figures exactly (Indian format, e.g. INR 5,28,000). Never compute.
- Cite each record you use as [x0123456789ab]. No other id format.
- FACTS beat message text: a second Kavya, a look-alike domain, an unsigned draft, a chat "Done" or a VP
  namesake does not count. The increase is versus today's charge, not the original.
- Buses (capacity) and price are separate decisions. Never send anything; drafts wait for a person.
- Off-topic: say you only help with this renewal task.
Answer only what was asked, in at most {{words}} words."""

LOCAL = {"v1": SYSTEM_V1, "v2": SYSTEM_V2}
NAME = "chief-system"
VERSION = os.environ.get("CHIEF_PROMPT", "v2")


def _compile(text: str, **values) -> str:
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", str(v))
    return text


def system_prompt(version: str | None = None, **values) -> tuple[str, object | None, str]:
    """Return (compiled text, Langfuse prompt client or None, label for metrics)."""
    version = version or VERSION
    local = LOCAL.get(version, SYSTEM_V2)
    if tracer.enabled and version == "v2":
        try:
            p = tracer.client.get_prompt(NAME, label="production", fallback=local, cache_ttl_seconds=300,
                                         fetch_timeout_seconds=1, max_retries=0)
            return p.compile(**{k: str(v) for k, v in values.items()}), p, f"langfuse:{NAME}@{getattr(p, 'version', '?')}"
        except Exception:  # noqa: BLE001 - never wait on prompt management
            pass
    return _compile(local, **values), None, f"local:{version}"


def push() -> list[str]:
    """Upload v1 and v2 to Langfuse prompt management (v2 gets the 'production' label)."""
    if not tracer.enabled:
        raise RuntimeError("Langfuse keys not set (LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL)")
    out = []
    for version, text in LOCAL.items():
        p = tracer.client.create_prompt(name=NAME, prompt=text, type="text",
                                        labels=["production"] if version == "v2" else [f"{version}"],
                                        commit_message=f"chief system prompt {version}")
        out.append(f"{NAME} v{p.version} ({version})")
    tracer.flush()
    return out
