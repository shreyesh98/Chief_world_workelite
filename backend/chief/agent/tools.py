"""Tools the agent may call. Search tools (RAG) find evidence; step tools return the engine's exact
answer for each of the five steps. The model never computes a figure itself."""
from __future__ import annotations

import json
import re
import time

from .rag import Retriever

RECORD_ID = re.compile(r"\bx[0-9a-f]{12}\b")

STEP_TOOLS = {
    "check_agreement": ("agreement", "Step 1. The signed agreement for this task, riders in effect, booking desk, "
                                     "allowed supplier address, cut-off, original and current yearly charge."),
    "check_price": ("price", "Step 2. Latest valid supplier quote, yearly increase in rupees and percent, "
                             "recurring vs one-time charges, year-one total."),
    "check_approval": ("approval", "Step 3. What the VP and Finance each signed on the exact quote, policy limit, "
                                   "whether the price is cleared, and whether supplier contact is paused."),
    "check_followup": ("followup", "Step 4. Who owned the follow-up, whether a valid HOLD reached the desk in time, "
                                   "the delivery record or what is missing."),
    "decide_next": ("next", "Step 5. The next action, the responsible person, and the reminder operation."),
}


def declarations():
    from google.genai import types

    decl = [
        types.FunctionDeclaration(
            name="search_records",
            description="Semantic search over this task's room (mail, chat, documents, tasks, sign-offs, handoffs, "
                        "policy, reminders), only records visible at the question time. Use it to find and quote evidence.",
            parameters_json_schema={"type": "object", "properties": {
                "query": {"type": "string", "description": "What to look for, in plain words."},
                "table": {"type": "string", "enum": ["mail", "chat", "documents", "tasks", "signoffs", "handoffs",
                                                     "policy", "reminders"], "description": "Optional: one table only."}},
                "required": ["query"]}),
        types.FunctionDeclaration(
            name="get_record", description="Read one record in full by its id (only records visible at question time).",
            parameters_json_schema={"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}),
        types.FunctionDeclaration(
            name="list_tempting_mistakes",
            description="Records that look decisive but would mislead (wrong sender, wrong card, wrong VP, partial %).",
            parameters_json_schema={"type": "object", "properties": {}}),
        types.FunctionDeclaration(
            name="prepare_next_step",
            description="Prepare (never send) the internal reminder and, if appropriate, the capacity-only supplier "
                        "draft, for a person to approve. Call only when the user asks what to do, to remind someone, "
                        "to draft or to secure the buses.",
            parameters_json_schema={"type": "object", "properties": {}}),
    ]
    for name, (_, desc) in STEP_TOOLS.items():
        decl.append(types.FunctionDeclaration(name=name, description=desc,
                                              parameters_json_schema={"type": "object", "properties": {}}))
    return [types.Tool(function_declarations=decl)]


class Toolkit:
    def __init__(self, brief: dict, retriever: Retriever, remote=None):
        self.brief = brief
        self.rag = retriever
        self.remote = remote              # MCPBridge or None (in-process)
        self.seen: set[str] = set()       # record ids the agent has read
        self.facts: list[str] = []        # every tool output (records included), for the verify node
        self.engine_facts: list[str] = [] # engine outputs only: the sole source of rupee figures
        self.proposal: dict | None = None
        self.notes: list[str] = []        # degradations (e.g. MCP down -> in-process)
        self.calls: list[dict] = []       # name, backend, ms

    def call(self, name: str, args: dict) -> dict:
        """Run a tool through MCP when configured; on any MCP failure use the in-process tool."""
        t0 = time.time()
        args = {k: v for k, v in (args or {}).items() if v is not None}
        out, backend = None, "local"
        if self.remote is not None:
            try:
                out = self.remote.call(name, dict(args, qid=self.brief["question"]["id"]))
                backend = "mcp"
                self.seen.update(RECORD_ID.findall(json.dumps(out)))
                if name == "prepare_next_step" and out.get("prepared"):
                    self.proposal = {k: out.get(k) for k in ("action", "reminder_operation", "ring", "reminder",
                                                              "supplier_draft", "privacy_block")}
                self.facts.append(json.dumps(out, ensure_ascii=False))
            except Exception as err:  # noqa: BLE001
                self.notes.append(f"MCP {name} failed ({str(err)[:80]}); used the in-process tool")
                out = None
        if out is None:
            out = self.local(name, args)
        if name in STEP_TOOLS or name in ("prepare_next_step", "list_tempting_mistakes"):
            self.engine_facts.append(json.dumps(out, ensure_ascii=False))
        self.calls.append({"tool": name, "backend": backend, "ms": int((time.time() - t0) * 1000)})
        return out

    def local(self, name: str, args: dict) -> dict:
        fn = getattr(self, "_" + name, None)
        if name in STEP_TOOLS:
            out = self._step(STEP_TOOLS[name][0])
        elif fn is None:
            out = {"error": f"unknown tool {name}"}
        else:
            try:
                out = fn(**(args or {}))
            except TypeError as err:
                out = {"error": str(err)}
        self.facts.append(json.dumps(out, ensure_ascii=False))
        return out

    # --- RAG ---
    def _search_records(self, query: str, table: str | None = None):
        hits = self.rag.search(query, k=6, table=table)
        self.seen.update(h["id"] for h in hits)
        return {"mode": self.rag.mode, "results": [{"id": h["id"], "table": h["table"], "clock": h["clock"],
                                                    "text": h["text"][:900]} for h in hits]}

    def _get_record(self, id: str):
        d = self.rag.by_id.get(id)
        if not d:
            return {"error": "no such record visible to this viewer at this time"}
        self.seen.add(id)
        return {"id": id, "table": d["table"], "text": d["text"]}

    def _list_tempting_mistakes(self):
        items = self.brief.get("tempting") or []
        self.seen.update(t["id"] for t in items)
        return {"items": items}

    # --- engine ---
    def _step(self, key: str):
        b = self.brief
        step = next(s for s in b["steps"] if s["key"] == key)
        self.seen.update(e["id"] for e in step["evidence"])
        out = {"answer": step["values"], "evidence": step["evidence"], "rejected": step["rejected"][:8],
               "rejected_total": len(step["rejected"])}
        h, p = b["headline"], b.get("price_table")
        if key == "agreement":
            out["detail"] = dict(b["agreement"], original_per_year=p and p["original"], current_per_year=p and p["current"],
                                 rider_lines=p and p["rider_lines"])
        elif key == "price":
            out["detail"] = dict(p or {}, summary=h["price"]["text"], percent_text=p and f"{p['percent']:.2f}%")
            if p:
                out["how_to_read"] = (f"The increase is measured against what the company pays TODAY "
                                      f"(INR {p['current']:,} a year, original agreement plus signed riders), not against the "
                                      f"original agreement alone (INR {p['original']:,}). Offer: INR {p['offer_annual']:,} a year. "
                                      f"Increase: INR {p['increase']:,} = {p['percent']:.2f}% of today's charge. "
                                      f"One-time charges are not part of the yearly increase.")
        elif key == "approval":
            out["detail"] = dict(b["approval_detail"], limit_bps=p and p["limit_bps"], year_one_limit=p and p["year_one_limit"])
        elif key == "followup":
            out["detail"] = {"responsible": b["responsible"], "buses": h["buses"], "minutes_left": h["minutes_left"],
                             "cutoff": h["cutoff"]}
        elif key == "next":
            out["detail"] = {"action_text": h["action_text"], "responsible": b["responsible"]}
        return out

    def _prepare_next_step(self):
        d = self.brief["drafts"]
        nxt = self.brief["graded"]["next"]
        self.proposal = {
            "action": nxt["action"], "reminder_operation": nxt["reminder"], "ring": nxt["ring"],
            "reminder": d["internal_reminder"], "supplier_draft": d["supplier"], "privacy_block": d["privacy_block"],
        }
        return {"prepared": True, "status": "waiting for a person to approve; nothing is sent", **self.proposal}
