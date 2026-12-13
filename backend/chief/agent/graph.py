"""Chief as a LangGraph agent: agentic RAG on top of the deterministic engine.

    START -> gate -> rewrite + route --(exact / semantic cache hit, out of scope)--> END
                        |
                     retrieve (hybrid RAG with the one query vector + engine facts for the routed steps)
                        |
                      agent <-> tools     (small tier: flash-lite, no tools; big tier: flash, tools allowed)
                        |                 tokens are streamed to the UI as they arrive
                      verify --(miss, retry once if the budget allows)--> agent
                        |
           (drafts prepared?) -> propose [interrupt: a person approves] -> act -> END

Accuracy:  numbers come only from engine tools; verify checks amounts, %, Indian format, record ids, the
           responsible person, bus status, and "increase vs original"; one self-correction, then the
           engine's own answer.
Latency:   5 s budget per answer (CHIEF_BUDGET_S). Small model for small questions, big model for big ones;
           exact + RedisVL semantic cache; one embedding per question reused for cache and retrieval;
           facts prefetched so most answers need ONE streamed model call; retry only if time is left,
           otherwise the engine's answer (always correct, instant).
Tokens:    compact prompt v2, facts as short lines, top-k records cut to a few hundred characters, short
           history, tool declarations only for the big tier, output caps, thinking off on 2.5 Flash.
Tracing:   Langfuse trace per answer (agent / guardrail / chain / retriever / tool / generation / evaluator)
           with tokens, citations and scores; no keys -> no-op.
Faults:    retries/backoff, breakers and model fallback in llm.py; embeddings -> lexical; Redis -> exact cache
           only; MCP -> in-process tools; any model failure or spent budget -> the engine's answer.
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Iterator, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..loader import Dataset
from ..outbox import Outbox
from ..report import brief as make_brief
from ..snapshot import open_snapshot
from ..timeutil import inr
from ..workspace import verify as verify_outbox
from . import llm, rag
from . import resilience as rz
from .observability import metrics, tracer
from .prompts import system_prompt
from .rag import Retriever
from .rewrite import rewrite as rewrite_query
from .router import route
from .semcache import AnswerCache
from .tools import STEP_TOOLS, Toolkit, declarations

MAX_TOOL_ROUNDS = 3
BUDGET_S = float(os.environ.get("CHIEF_BUDGET_S", "5"))
RETRY_MIN_S = 1.6      # a self-correction needs about this much time left; otherwise the engine answers
TOOLS_MIN_S = 2.2      # below this, the next model call gets no tools and must answer
REWRITE_MAX_S = 1.2    # the model rewrite may use at most this much of the budget
NO_THINKING = {"gemini-2.5-flash"}                      # thinking_budget=0 is accepted and saves time
FAST_MODELS = {"gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite"}  # no hidden thinking
STEP_TOOL_FOR = {v[0]: k for k, v in STEP_TOOLS.items()}

OUT_OF_SCOPE = "I can only help with this renewal task: the buses, the price, the approvals, the follow-up and the next step."

AMOUNT = re.compile(r"(?:INR|Rs\.?|₹)\s*(\d(?:[\d,]*\d)?)", re.I)  # never ends on a comma
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
RECORD_ID = re.compile(r"\bx[0-9a-f]{12}\b")
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
CLAIM_RESERVED = re.compile(r"\b(?:are|is|were|was|have been|has been)\s+(?:now\s+|already\s+)?(?:reserved|secured|booked|held)\b", re.I)


class State(TypedDict, total=False):
    thread: str
    qid: str
    message: str
    history: list[dict]
    model: str
    granted: bool
    reason: str
    rewrite: dict
    tier: dict
    contents: list[str]
    rounds: int
    retries: int
    llm_calls: int
    model_used: str
    trace: list[dict]
    timings: dict
    degraded: list[str]
    cache: str
    answer: str
    verified: dict
    proposal: dict | None
    decision: str | None
    result: dict | None


def _content(role: str, text: str):
    from google.genai import types
    return types.Content(role=role, parts=[types.Part.from_text(text=text)])


def _dump(c) -> str:
    return c.model_dump_json(exclude_none=True)


def _load(s: str):
    from google.genai import types
    return types.Content.model_validate_json(s)


def _compact(v) -> str:
    """Token-lean rendering of an engine value: key=value pairs instead of pretty JSON."""
    if isinstance(v, dict):
        return "; ".join(f"{k}={_compact(x)}" for k, x in v.items() if x not in (None, "", [], {}))
    if isinstance(v, list):
        return "[" + ", ".join(_compact(x) for x in v) + "]"
    return str(v)


def _emit(event: dict):
    try:
        get_stream_writer()(event)
    except Exception:  # noqa: BLE001 - not streaming (or no runnable context): nothing to emit
        pass


class Chief:
    def __init__(self, data: Dataset, outbox: Outbox, by_id: dict, mcp=None, use_rewrite_model: bool = True,
                 semantic_cache: bool = True, prompt_version: str | None = None):
        self.data, self.outbox, self.by_id = data, outbox, by_id
        self.mcp = mcp                      # MCPBridge when CHIEF_TOOLS=mcp
        self.use_rewrite_model = use_rewrite_model
        self.prompt_version = prompt_version
        self.runs: dict[str, dict] = {}     # thread -> live objects (brief, retriever, toolkit, deadline, trace)
        self.cache = AnswerCache(enabled=semantic_cache)
        self.graph = self._build()

    def _note(self, state: State, node: str, detail: str, **extra) -> list[dict]:
        return [*state.get("trace", []), {"node": node, "detail": detail, **extra}]

    def _tool(self, run: dict, name: str, args: dict, parent=None):
        """Run one tool through the toolkit (MCP or in-process) and trace it with the records it returned."""
        obs = tracer.child(parent or run["lf"], name, "tool", input=args or None)
        out = run["kit"].call(name, args)
        ids = sorted({e["id"] for e in out.get("evidence", [])} | {r["id"] for r in out.get("results", [])})
        obs.update(output={"answer": out.get("answer"), "record_ids": ids[:20]},
                   metadata={"backend": run["kit"].calls[-1]["backend"], "ms": run["kit"].calls[-1]["ms"]})
        obs.end()
        return out, ids

    # ---------- nodes ----------
    def gate(self, state: State):
        q = self.by_id[state["qid"]]
        run = self.runs[state["thread"]]
        obs = tracer.child(run["lf"], "access-gate", "guardrail", input={"qid": state["qid"]})
        snap, reason = open_snapshot(self.data, q)
        if snap is None:
            obs.update(output={"granted": False, "reason": reason}, level="WARNING")
            obs.end()
            return {"granted": False, "reason": reason,
                    "answer": f"I can't answer this: {reason}. I show no task details and every result stays null.",
                    "trace": self._note(state, "gate", f"denied: {reason}")}
        b = make_brief(self.data, q)
        boost = {e["id"] for s in b["steps"] for e in s["evidence"]}
        run["brief"], run["rag"] = b, Retriever(snap, boost)
        run["kit"] = Toolkit(b, run["rag"], remote=self.mcp)
        obs.update(output={"granted": True, "visible_records": len(run["rag"].docs), "retrieval": run["rag"].mode})
        obs.end()
        deg = [] if run["rag"].mode == "hybrid" else ["embeddings unavailable: lexical search only"]
        cached = f", embedded {run['rag'].embedded_now} new" if run["rag"].embedded_now else ", embeddings from cache"
        return {"granted": True, "degraded": deg, "trace": self._note(
            state, "gate", f"access granted; {len(run['rag'].docs)} records visible at {b['question']['clock']}"
                           f" ({run['rag'].mode}{cached})")}

    def rewrite(self, state: State):
        run = self.runs[state["thread"]]
        obs = tracer.child(run["lf"], "rewrite-and-route", "chain", input={"message": state["message"],
                                                                         "history_turns": len(state.get("history") or [])})
        sub = rz.Deadline(min(REWRITE_MAX_S, run["deadline"].remaining()))
        rw = rewrite_query(state["message"], state.get("history") or [], sub, self.use_rewrite_model)
        tier = route(rw, state["message"], state.get("history") or [], state.get("model"))
        deg = list(state.get("degraded", []))
        if rw.get("error"):
            deg.append("query-rewrite model unavailable: rules used")
        obs.update(output={k: v for k, v in rw.items() if k != "error"} | {"tier": tier["tier"], "model": tier["model"],
                                                                         "why": tier["why"]})
        obs.end()
        out = {"rewrite": rw, "tier": tier, "degraded": deg, "cache": "miss", "trace": self._note(
            state, "rewrite", f"[{rw['mode']}] intents: {', '.join(rw['intents'])}"
                              f"{' · wants action' if rw['wants_action'] else ''} · “{rw['standalone_question'][:90]}”")}
        out["trace"].append({"node": "route", "detail": f"{tier['tier']} → {tier['model']} ({tier['why']})"})
        if not rw["in_scope"]:
            _emit({"type": "token", "text": OUT_OF_SCOPE})
            out.update(answer=OUT_OF_SCOPE, verified={"ok": True, "fallback": False, "checks": ["out of scope: no facts given"]})
            return out
        if not rw["wants_action"]:  # exact repeat: answer before spending an embedding call
            hit, kind = self.cache.get(state["qid"], rw["standalone_question"], rw["intents"], None)
            if hit:
                return self._served(run, out, hit, kind)
        # one query embedding, reused by the semantic cache and by retrieval
        run["qvec"] = None
        if run["rag"].mode == "hybrid":
            try:
                run["qvec"] = rag._embed([rw["standalone_question"]], "RETRIEVAL_QUERY")[0]
            except Exception:  # noqa: BLE001
                deg.append("query embedding failed: semantic cache skipped, lexical search")
        if not rw["wants_action"]:
            cobs = tracer.child(run["lf"], "answer-cache", "retriever", input={"question": rw["standalone_question"]})
            hit, kind = self.cache.get(state["qid"], rw["standalone_question"], rw["intents"], run["qvec"])
            cobs.update(output={"result": kind, "matched": (hit or {}).get("matched"), "distance": (hit or {}).get("distance")})
            cobs.end()
            if hit:
                return self._served(run, out, hit, kind)
        return out

    def _served(self, run, out, hit, kind):
        _emit({"type": "token", "text": hit["answer"]})
        detail = "same question" if kind == "exact" else f"similar to “{hit.get('matched', '')[:60]}” (distance {hit.get('distance')})"
        out.update(answer=hit["answer"], verified=hit["verified"], cache=kind, model_used=hit.get("model_used"))
        out["trace"].append({"node": "cache", "detail": f"{kind} cache hit: {detail}; no model call"})
        return out

    def retrieve(self, state: State):
        run, rw, tier = self.runs[state["thread"]], state["rewrite"], state["tier"]
        kit, b = run["kit"], run["brief"]
        robs = tracer.child(run["lf"], "hybrid-search", "retriever", input={"query": rw["search_query"], "k": tier["k"]})
        hits = run["rag"].search(rw["search_query"], k=tier["k"], qvec=run.get("qvec"))
        kit.seen.update(h["id"] for h in hits)
        kit.facts.extend(h["text"] for h in hits)
        robs.update(output=[{"id": h["id"], "table": h["table"], "score": h["score"]} for h in hits],
                    metadata={"mode": run["rag"].mode})
        robs.end()
        lines = []
        for step in rw["intents"]:  # prefetch: exact facts for the routed steps, no model round trip
            out, _ = self._tool(run, STEP_TOOL_FOR[step], {})
            lines.append(f"[{step}] {out.get('answer')}")
            if out.get("detail"):
                lines.append(f"  detail: {_compact(out['detail'])}")
            if out.get("how_to_read"):
                lines.append(f"  read: {out['how_to_read']}")
            for e in out.get("evidence", [])[:4]:
                lines.append(f"  evidence {e['id']} ({e['table']}): {e['claim']}")
            for r in out.get("rejected", [])[: (2 if tier["tier"] == "small" else 4)]:
                lines.append(f"  not valid {r['id']}: {r['reason']}")
        if rw["wants_action"]:
            self._tool(run, "prepare_next_step", {})
            lines.append("[drafts] prepared for a person to approve; nothing is sent: " + _compact(
                {k: v for k, v in (kit.proposal or {}).items() if k in ("action", "reminder_operation", "ring")}))
        q = b["question"]
        run["system"], run["prompt"], run["prompt_label"] = system_prompt(
            self.prompt_version, viewer=q["viewer"]["name"], role=q["viewer"]["role"], task=q["task"],
            clock=q["clock"], date=q["at"][:10], words=60 if tier["tier"] == "small" else 120)
        context = "\n".join(f"[{h['id']}] {' '.join(h['text'].split())[:tier['record_chars']]}" for h in hits)
        contents = [_dump(_content("user" if m["role"] == "user" else "model", m["text"][:400]))
                    for m in (state.get("history") or [])[-tier["history"]:]]
        contents.append(_dump(_content("user",
            f"FACTS (exact):\n" + "\n".join(lines) + f"\n\nRECORDS (visible at {q['clock']}):\n{context}\n\n"
            f"Question: {rw['standalone_question']}")))
        deg = list(state.get("degraded", [])) + [n for n in kit.notes if n not in state.get("degraded", [])]
        backends = sorted({c["backend"] for c in kit.calls}) or ["local"]
        return {"contents": contents, "rounds": 0, "retries": 0, "llm_calls": 0, "degraded": deg,
                "trace": self._note(state, "retrieve",
                                    f"{run['rag'].mode} RRF search: top {len(hits)} records; prefetched "
                                    f"{', '.join(rw['intents'])} via {'/'.join(backends)}", ids=[h["id"] for h in hits])}

    def agent(self, state: State):
        from google.genai import types
        run, tier = self.runs[state["thread"]], state["tier"]
        contents = [_load(c) for c in state["contents"]]
        model = tier["model"]
        left = run["deadline"].remaining()
        use_tools = tier["tools"] and state.get("rounds", 0) < MAX_TOOL_ROUNDS and left > TOOLS_MIN_S
        cfg = types.GenerateContentConfig(
            system_instruction=run["system"], temperature=0.1,
            max_output_tokens=tier["max_tokens"] + (0 if model in FAST_MODELS else 1024),
            tools=declarations() if use_tools else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=types.ThinkingConfig(thinking_budget=0) if model in NO_THINKING else None)
        if run.get("streamed"):
            _emit({"type": "reset"})  # a retry replaces what was shown
            run["streamed"] = False
        calls = state.get("llm_calls", 0) + 1
        gen = tracer.child(run["lf"], f"answer-{tier['tier']}", "generation", model=model,
                           input={"system_prompt": run["prompt_label"], "messages": [c.model_dump(exclude_none=True) for c in contents[-2:]]},
                           model_parameters={"temperature": 0.1, "max_output_tokens": cfg.max_output_tokens,
                                             "tools": bool(use_tools)},
                           prompt=run.get("prompt"))

        def on_text(t):
            if not run.get("first_token"):
                run["first_token"] = time.time()
            run["streamed"] = True
            _emit({"type": "token", "text": t})
        try:
            r = llm.stream_generate(model, contents, cfg, deadline=run["deadline"], on_text=on_text)
        except Exception as err:  # every model failed or the budget is spent
            gen.update(level="ERROR", status_message=str(err)[:200])
            gen.end()
            return {"answer": "", "llm_calls": calls, "contents": state["contents"],
                    "degraded": [*state.get("degraded", []), f"model unavailable: {str(err)[:140]}"],
                    "trace": self._note(state, "agent", f"model unavailable: {str(err)[:140]}")}
        run["tokens"]["input"] += r["usage"]["input"]
        run["tokens"]["output"] += r["usage"]["output"]
        run["tokens"]["thinking"] += r["usage"]["thinking"]
        gen.update(model=r["model"], output=r["text"] or [{"function_call": c.name, "args": dict(c.args or {})} for c in r["calls"]],
                   usage_details={"input": r["usage"]["input"], "output": r["usage"]["output"] + r["usage"]["thinking"]},
                   completion_start_time=datetime.fromtimestamp(run["first_token"], timezone.utc) if run.get("first_token") else None,
                   metadata={"ttft_ms": int(r["ttft"] * 1000) if r["ttft"] else None, "notes": r["notes"]})
        gen.end()
        new = state["contents"] + ([_dump(r["content"])] if r["content"] else [])
        deg = [*state.get("degraded", []), *r["notes"]] if r["notes"] else state.get("degraded", [])
        base = {"contents": new, "llm_calls": calls, "model_used": r["model"], "degraded": deg}
        tok = f"{r['usage']['input']} in / {r['usage']['output']} out tokens"
        if r["calls"]:
            return {**base, "answer": "", "trace": self._note(
                state, "agent", f"{r['model']} asked for {', '.join(c.name for c in r['calls'])} ({tok})", ms=r["ms"])}
        ttft = f", first token {int(r['ttft'] * 1000)} ms" if r["ttft"] else ""
        return {**base, "answer": r["text"], "trace": self._note(
            state, "agent", f"{r['model']} streamed an answer ({tok}{ttft})", ms=r["ms"])}

    def tools(self, state: State):
        from google.genai import types
        run = self.runs[state["thread"]]
        last = _load(state["contents"][-1])
        parts, trace = [], state.get("trace", [])
        for p in last.parts or []:
            if p.function_call:
                fc = p.function_call
                args = dict(fc.args or {})
                out, ids = self._tool(run, fc.name, args)
                parts.append(types.Part.from_function_response(name=fc.name, response={"result": out}))
                trace = [*trace, {"node": "tools", "detail": fc.name + (f"({json.dumps(args, ensure_ascii=False)})" if args else "")
                                  + f" via {run['kit'].calls[-1]['backend']}", "ids": ids[:12]}]
        reply = types.Content(role="user", parts=parts)
        return {"contents": state["contents"] + [_dump(reply)], "rounds": state.get("rounds", 0) + 1, "trace": trace}

    def verify(self, state: State):
        run = self.runs[state["thread"]]
        obs = tracer.child(run["lf"], "verify", "evaluator", input={"answer": state.get("answer", "")})
        out = self._check(state)
        kit = run["kit"]
        v = out.get("verified")
        obs.update(output=v or {"retry": out["trace"][-1]["detail"]}, level=None if (v is None or v["ok"]) else "WARNING")
        obs.end()
        if out.get("answer", state.get("answer")) and kit.proposal:
            out["proposal"] = kit.proposal  # must be in graph state before `propose` pauses
        if v and v.get("fallback"):
            _emit({"type": "reset"})
            _emit({"type": "token", "text": out["answer"]})
        if v and (v["ok"] or v.get("fallback")) and not kit.proposal:  # model answers that passed, or the engine's
            rw = state["rewrite"]
            self.cache.put(state["qid"], rw["standalone_question"], rw["intents"], run.get("qvec"), {
                "answer": out.get("answer") or state["answer"], "verified": v,
                "model_used": "engine" if v.get("fallback") else state.get("model_used")})
        return out

    def _check(self, state: State):
        run = self.runs[state["thread"]]
        b, kit = run["brief"], run["kit"]
        answer = state.get("answer", "")
        facts = "\n".join(kit.facts)
        problems = []
        if not answer:
            problems.append("no answer from the model")
        engine = "\n".join(kit.engine_facts)
        engine_amounts = {int(n.replace(",", "")) for n in NUM.findall(engine) if "." not in n}
        engine_pct = {round(float(n.replace(",", "")), 2) for n in NUM.findall(engine)}
        record_pct = {round(float(n.replace(",", "")), 2) for n in NUM.findall(facts)}
        for a in AMOUNT.findall(answer):
            value = int(a.replace(",", ""))
            if value not in engine_amounts:
                problems.append(f"amount INR {a} is not an engine figure")
            elif inr(value) != f"INR {a}":
                problems.append(f"INR {a} should be written {inr(value)}")
        real = b.get("price_table") and round(b["price_table"]["percent"], 2)
        said = [round(float(p), 2) for p in PERCENT.findall(answer)]
        for p in said:
            if p in engine_pct:
                continue
            if p in record_pct and real in said:
                continue  # quoting a claim from a message, next to the real figure
            problems.append(f"{p:g}% is not the engine's figure" + (" (quote it only next to the real one)" if p in record_pct else ""))
        known = set(run["rag"].by_id) | set(RECORD_ID.findall(facts)) | {b["question"]["task"]}
        cited = set(RECORD_ID.findall(answer))
        for rid in cited - known:
            problems.append(f"cites {rid}, which is not a visible record")
        if answer and not cited and not re.search(r"only help with this", answer, re.I):
            problems.append("no record cited")
        p = b.get("price_table")
        if p:
            for a, z in re.findall(r"from\s+(?:INR|Rs\.?|₹)\s*([\d,]+\d)\s+to\s+(?:INR|Rs\.?|₹)\s*([\d,]+\d)", answer, re.I):
                if int(a.replace(",", "")) == p["original"] and int(z.replace(",", "")) == p["offer_annual"]:
                    problems.append("compares the offer with the original agreement instead of today's charge")
        status = b["headline"]["buses"]["status"]
        if status != "reserved":
            for m in CLAIM_RESERVED.finditer(answer):
                before = answer[max(0, m.start() - 25):m.start()].lower()
                if "not" not in before and "n't" not in before and "no " not in before:
                    problems.append(f"says '{m.group(0)}' but no valid HOLD reached the desk")
        if status == "reserved" and re.search(r"\bnot (?:yet )?(?:reserved|secured|booked)\b", answer, re.I):
            problems.append("says the buses are not reserved, but a valid HOLD was delivered")
        who = (b.get("responsible") or {}).get("name")
        if who and answer and "next" in state["rewrite"]["intents"] and re.search(r"\bwho\b|responsib|next", state["message"], re.I):
            if who.split()[0].lower() not in answer.lower():
                problems.append(f"does not name the responsible person ({who})")

        if not problems:
            return {"verified": {"ok": True, "fallback": False, "checks": [
                f"{len(AMOUNT.findall(answer))} amounts and {len(PERCENT.findall(answer))} percentages match engine results",
                f"{len(cited)} cited records are visible at {b['question']['clock']}",
                "bus status agrees with the delivery record"]},
                "trace": self._note(state, "verify", "passed")}
        left = run["deadline"].remaining()
        if state.get("retries", 0) < 1 and answer and left > RETRY_MIN_S:
            fix = _content("user", "Your answer failed Chief's check: " + "; ".join(problems) +
                           ". Rewrite it using only numbers and record ids from FACTS and RECORDS, and cite records.")
            return {"retries": 1, "answer": "", "contents": state["contents"] + [_dump(fix)],
                    "trace": self._note(state, "verify", "failed, agent asked to fix: " + "; ".join(problems))}
        why = "" if state.get("retries", 0) >= 1 or not answer else f" (only {left:.1f} s of the budget left, no retry)"
        return {"answer": self._safe_answer(b), "verified": {"ok": False, "fallback": True, "checks": problems},
                "trace": self._note(state, "verify", f"failed: replaced by the engine's answer{why}")}

    def _safe_answer(self, b: dict) -> str:
        h, r = b["headline"], b["responsible"]
        ids = [e["id"] for s in b["steps"] for e in s["evidence"]][:4]
        return (f"{h['buses']['text']}\n\n{h['price']['text']}\n\n{r.get('name')} is responsible now ({r['why']}). "
                f"{h['action_text']} " + " ".join(f"[{i}]" for i in ids))

    def propose(self, state: State):
        decision = interrupt({"proposal": state["proposal"], "question": state["qid"]})
        return {"decision": "approve" if decision == "approve" else "reject",
                "trace": self._note(state, "propose", f"a person chose: {decision}")}

    def act(self, state: State):
        run = self.runs[state["thread"]]
        obs = tracer.child(run["lf"], "simulated-outbox", "tool", input={"decision": state.get("decision")})
        b = make_brief(self.data, self.by_id[state["qid"]])
        if state.get("decision") != "approve":
            obs.update(output={"recorded": False})
            obs.end()
            return {"result": {"recorded": False, "text": "Nothing recorded. The drafts were discarded."},
                    "trace": self._note(state, "act", "rejected: nothing recorded")}
        box = run.get("outbox") or self.outbox
        outcome = box.apply(b)
        st = box.state()
        checks = verify_outbox(b, st)
        obs.update(output={"recorded": True, "outcome": outcome, "checks": checks})
        obs.end()
        return {"result": {"recorded": True, "outcome": outcome, "checks": checks, "outbox": st},
                "trace": self._note(state, "act", "recorded in the simulated outbox (nothing sent); re-checked")}

    # ---------- edges ----------
    def _after_gate(self, state: State):
        return "rewrite" if state.get("granted") else END

    def _after_rewrite(self, state: State):
        return END if state.get("answer") else "retrieve"

    def _after_agent(self, state: State):
        if state.get("answer"):
            return "verify"
        last = _load(state["contents"][-1]) if state.get("contents") else None
        has_calls = last is not None and any(p.function_call for p in (last.parts or []))
        run = self.runs[state["thread"]]
        if has_calls and state.get("rounds", 0) < MAX_TOOL_ROUNDS and not run["deadline"].expired():
            return "tools"
        return "verify"

    def _after_verify(self, state: State):
        if not state.get("answer"):
            return "agent"
        return "propose" if self.runs[state["thread"]]["kit"].proposal else END

    def _timed(self, name, fn):
        def node(state: State):
            t0 = time.time()
            out = fn(state)
            timings = dict(state.get("timings") or {})
            ms = int((time.time() - t0) * 1000)
            timings[name] = timings.get(name, 0) + ms
            new = (out.get("trace") or [])[len(state.get("trace") or []):]
            for step in new:
                _emit({"type": "step", "node": step["node"], "detail": step["detail"], "ms": ms})
            return {**out, "timings": timings}
        return node

    def _build(self):
        g = StateGraph(State)
        for name in ("gate", "rewrite", "retrieve", "agent", "tools", "verify", "act"):
            g.add_node(name, self._timed(name, getattr(self, name)))
        g.add_node("propose", self.propose)  # interrupt() must run unwrapped
        g.add_edge(START, "gate")
        g.add_conditional_edges("gate", self._after_gate, ["rewrite", END])
        g.add_conditional_edges("rewrite", self._after_rewrite, ["retrieve", END])
        g.add_edge("retrieve", "agent")
        g.add_conditional_edges("agent", self._after_agent, ["tools", "verify"])
        g.add_edge("tools", "agent")
        g.add_conditional_edges("verify", self._after_verify, ["agent", "propose", END])
        g.add_edge("propose", "act")
        g.add_edge("act", END)
        return g.compile(checkpointer=InMemorySaver())

    # ---------- public ----------
    def stream(self, qid: str, message: str, history: list[dict], model: str | None,
               owner: str | None = None, outbox: Outbox | None = None) -> Iterator[dict]:
        """Events: step (graph progress), token (answer text), reset (discard shown text), final (full result).
        The graph runs in one worker thread so tracing context stays in one place."""
        thread = uuid.uuid4().hex[:12]
        # owner: the logged-in person (only they may resume this run); outbox: their own simulated outbox
        self.runs[thread] = {"t0": time.time(), "owner": owner, "outbox": outbox, "qid": qid}
        self._prune()
        inp = {"qid": qid, "message": message, "history": history, "model": model or "auto",
               "thread": thread, "trace": [], "degraded": [], "timings": {}}
        return self._pump(lambda emit: self._run(thread, inp, emit, "chief-chat"))

    def resume_stream(self, thread: str, decision: str) -> Iterator[dict]:
        if thread not in self.runs:
            raise KeyError(thread)
        self.runs[thread]["t0"] = time.time()
        return self._pump(lambda emit: self._run(thread, Command(resume=decision), emit, "chief-approval"))

    def ask(self, qid: str, message: str, history: list[dict], model: str | None,
            owner: str | None = None, outbox: Outbox | None = None) -> dict:
        return self._final(self.stream(qid, message, history, model, owner, outbox))

    def resume(self, thread: str, decision: str) -> dict:
        return self._final(self.resume_stream(thread, decision))

    @staticmethod
    def _final(events) -> dict:
        final = None
        for ev in events:
            if ev["type"] == "final":
                final = ev["result"]
            elif ev["type"] == "error":
                raise RuntimeError(ev["error"])
        return final

    @staticmethod
    def _pump(work) -> Iterator[dict]:
        q: queue.Queue = queue.Queue()

        def runner():
            try:
                q.put({"type": "final", "result": work(q.put)})
            except Exception as err:  # noqa: BLE001
                q.put({"type": "error", "error": str(err)[:300]})
            finally:
                q.put(None)
        threading.Thread(target=runner, daemon=True).start()
        while (ev := q.get()) is not None:
            yield ev

    def _run(self, thread: str, inp, emit, trace_name: str) -> dict:
        run = self.runs[thread]
        run.update(deadline=rz.Deadline(BUDGET_S), first_token=None, streamed=False,
                   tokens={"input": 0, "output": 0, "thinking": 0})
        config = {"configurable": {"thread_id": thread}, "recursion_limit": 40}
        q = self.by_id.get(inp["qid"]) if isinstance(inp, dict) else None
        viewer = q.get("viewer") if q else run.get("viewer")
        run["viewer"] = viewer
        vid = viewer.get("id") if isinstance(viewer, dict) else viewer
        with tracer.attributes(session_id=thread, user_id=str(vid) if vid else None,
                               trace_name=trace_name, tags=["chief", "renewal"]):
            run["lf"] = tracer.root(trace_name, input={"question": inp["message"], "qid": inp["qid"],
                                                       "history_turns": len(inp["history"])}
                                    if isinstance(inp, dict) else {"decision": inp.resume})
            for chunk in self.graph.stream(inp, config, stream_mode="custom"):
                if chunk.get("type") == "token" and not run.get("first_token"):
                    run["first_token"] = time.time()
                emit(chunk)
            snap = self.graph.get_state(config)
            view = self._view(thread, snap.values, waiting=bool(snap.next))
            self._finish_trace(run, view)
        if trace_name == "chief-chat":
            metrics.record(view)
        return view

    def _finish_trace(self, run: dict, view: dict):
        root = run["lf"]
        root.update(output={"answer": view["answer"], "citations": view["citations"], "verified": view["verified"],
                            "result": view.get("result")},
                    metadata={k: view[k] for k in ("tier", "model_used", "cache", "tokens", "timings", "degraded",
                                                    "llm_calls", "prompt", "ttft_ms")})
        v = view.get("verified") or {}
        if view.get("granted"):
            tracer.score(root, "verified", 1 if v.get("ok") else 0, "BOOLEAN", "; ".join(v.get("checks", []))[:500])
            tracer.score(root, "engine_fallback", 1 if v.get("fallback") else 0, "BOOLEAN")
            tracer.score(root, "citations", len(view["citations"]), "NUMERIC")
            tracer.score(root, "cache", view["cache"] or "miss", "CATEGORICAL")
            tracer.score(root, "tier", view["tier"] or "none", "CATEGORICAL")
        tracer.score(root, "latency_ms", view["total_ms"], "NUMERIC")
        tracer.score(root, "within_budget", 1 if view["within_budget"] else 0, "BOOLEAN")
        root.end()
        view["trace_url"] = tracer.url(getattr(root, "trace_id", None))

    def _prune(self, keep: int = 200):
        for t in list(self.runs)[:-keep]:
            self.runs.pop(t, None)

    def _view(self, thread: str, state: dict, waiting: bool) -> dict:
        run = self.runs.get(thread, {})
        kit, rg = run.get("kit"), run.get("rag")
        cited = RECORD_ID.findall(state.get("answer", ""))
        total = int((time.time() - run["t0"]) * 1000) if "t0" in run else None
        tier = state.get("tier") or {}
        return {
            "thread": thread, "answer": state.get("answer", ""), "granted": state.get("granted", False),
            "model": state.get("model"), "model_used": state.get("model_used"),
            "tier": tier.get("tier"), "route": tier.get("why"),
            "verified": state.get("verified"), "trace": state.get("trace", []),
            "rewrite": {k: v for k, v in (state.get("rewrite") or {}).items() if k != "error"},
            "cache": state.get("cache"), "cache_hit": state.get("cache") in ("exact", "semantic"),
            "degraded": state.get("degraded", []),
            "timings": state.get("timings", {}), "llm_calls": state.get("llm_calls", 0),
            "tokens": dict(run.get("tokens") or {"input": 0, "output": 0, "thinking": 0}),
            "prompt": run.get("prompt_label"),
            "total_ms": total, "budget_ms": int(BUDGET_S * 1000),
            "within_budget": total is not None and total <= BUDGET_S * 1000,
            "ttft_ms": int((run["first_token"] - run["t0"]) * 1000) if run.get("first_token") else None,
            "tools_backend": sorted({c["backend"] for c in kit.calls}) if kit else [],
            "citations": [{"id": i, "table": rg.by_id[i]["table"]} for i in dict.fromkeys(cited) if rg and i in rg.by_id],
            "proposal": kit.proposal if kit and waiting else None,
            "waiting_for_approval": waiting, "result": state.get("result"),
            "trace_url": None,
        }
