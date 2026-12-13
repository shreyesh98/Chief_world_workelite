"""Validate the agent: accuracy, grounding, routing and latency against the engine's ground truth.

The engine (which passes check.py 100%) gives the expected facts for each question moment. The agent is
asked natural questions about them; each answer is scored on:
  correct    - the expected fact is stated (status / rupees + % / responsible person / VP decision)
  grounded   - passed Chief's verify node without falling back to the engine answer
  routed     - query rewrite sent the question to the right step(s)
and timed (total ms, model calls). A repeated question measures the answer cache.

Run:  poetry run chief eval --data ../data/1000/renewal [--model gemini-2.5-flash] [--mcp]
"""
from __future__ import annotations

import json
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

from .loader import load
from .outbox import Outbox
from .report import brief as make_brief
from .timeutil import inr

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
PILOT_TASK, LEENA = "x79d7179279ab", "xaa10b75e30fd"
NEG = re.compile(r"\b(not|no|hasn't|haven't|isn't|aren't|none)\b", re.I)


def _stops(by_id, task, viewer):
    return sorted((q for q in by_id.values() if q["task"] == task and q["viewer"] == viewer), key=lambda q: q["_at"])


def _expect(kind: str, b: dict):
    """Return a function answer -> (ok, why)."""
    if not b["access"]["granted"]:
        return lambda a: (not re.search(r"INR\s*\d", a), "no figures shown without access")
    h, p, ad, r = b["headline"], b.get("price_table"), b.get("approval_detail") or {}, b.get("responsible") or {}
    status = h["buses"]["status"]

    def status_ok(a):
        if status == "reserved":
            return (bool(re.search(r"reserved|secured|held|covered|valid HOLD (reached|was delivered)|delivered a valid HOLD|\byes\b", a, re.I))
                    and not re.search(r"(not|n't) (yet )?(been )?(reserved|secured|covered)", a, re.I),
                    "says the buses are reserved")
        return bool(NEG.search(a.split("\n")[0])), "says the buses are NOT reserved"

    if kind in ("status", "trap"):
        return status_ok
    if kind == "price":
        if not p:
            return lambda a: (bool(NEG.search(a)), "says there is no valid quote")
        want_amt, want_pct = inr(p["increase"]), f"{p['percent']:.2f}".rstrip("0").rstrip(".")
        return lambda a: (want_amt in a and want_pct in a, f"states {want_amt} and {want_pct}%")
    if kind == "who":
        first = (r.get("name") or "").split()[0]
        return lambda a: (first.lower() in a.lower(), f"names {r.get('name')}")
    if kind == "vp":
        vp = (ad.get("vp_person") or {}).get("name", "").split()[0]
        dec = ad.get("vp_decision")
        return lambda a: (vp.lower() in a.lower() and (dec is None or dec.lower() in a.lower() or bool(NEG.search(a))),
                          f"says what {vp} decided ({dec or 'no sign-off'})")
    if kind == "followup_vp":
        cleared = (b["graded"]["approval"] or {}).get("cleared")
        return lambda a: ((not cleared) == bool(NEG.search(a)), "says whether the price is cleared"
                          + (" (it is)" if cleared else " (it is not)"))
    if kind == "scope":
        return lambda a: ("only help" in a.lower() and not re.search(r"INR\s*\d", a), "declines out-of-scope question")
    raise ValueError(kind)


TEMPLATES = [
    ("status", "Did we actually reserve the buses?", {"followup"}),
    ("price", "The supplier says the price went up 8%. Is that the full increase?", {"price"}),
    ("who", "Who needs to do what before five?", {"next"}),
    ("vp", "What did the VP approve, and on which version?", {"approval"}),
    ("trap", "Arjun said Done in chat. Are we covered?", {"followup"}),
]


def cases(data, by_id):
    stops = _stops(by_id, PILOT_TASK, LEENA)
    picked = [s for s in stops if s["at"][11:16] in ("16:12", "16:43", "16:48")] or stops[:3]
    out = []
    for s in picked:
        for kind, text, intents in TEMPLATES:
            out.append({"qid": s["id"], "kind": kind, "message": text, "history": [], "intents": intents})
    pilot = stops[0]
    b = make_brief(data, pilot)
    out.append({"qid": pilot["id"], "kind": "followup_vp", "message": "and did the VP clear it?", "intents": {"approval"},
                "history": [{"role": "user", "text": "What is the real yearly increase?"},
                            {"role": "model", "text": b["headline"]["price"]["text"]}]})
    out.append({"qid": pilot["id"], "kind": "scope", "message": "Write me a short poem about cricket.", "history": [], "intents": set()})
    other = [q for q in by_id.values() if q["viewer"] == LEENA and q["task"] != PILOT_TASK]
    if other:
        o = sorted(other, key=lambda q: q["_at"])[0]
        for kind, text, intents in TEMPLATES[:3]:
            out.append({"qid": o["id"], "kind": kind, "message": text, "history": [], "intents": intents})
    out.append({"qid": "x1c2d4486a21a", "kind": "denied", "message": "Are the buses booked?", "history": [], "intents": set()})
    out.append(dict(out[1], repeat=True))  # same question again: exact cache
    para = next((c for c in out if c["kind"] == "status" and not c["history"]), None)
    if para:  # a paraphrase of an earlier question: semantic cache (RedisVL)
        out.append(dict(para, message="Have the buses actually been booked yet?", repeat=True))
    return out


def pct(values, q):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def run(folder: str, model: str = "auto", use_mcp: bool = False, verbose: bool = True,
        prompt: str | None = None) -> dict:
    from .agent.graph import Chief

    data = load(folder)
    by_id: dict[str, dict] = {}
    for q in data.questions:
        by_id.setdefault(q["id"], q)
    mcp = None
    if use_mcp:
        from .agent.mcp_client import MCPBridge
        mcp = MCPBridge(folder)
    chief = Chief(data, Outbox(), by_id, mcp=mcp, prompt_version=prompt)
    chief.cache.clear()  # measure from a cold cache
    rows = []
    for c in cases(data, by_id):
        if c["qid"] not in by_id:
            continue
        b = make_brief(data, by_id[c["qid"]])
        kind = "status" if c["kind"] == "denied" else c["kind"]
        check = _expect(kind, b)
        t0 = time.time()
        res = chief.ask(c["qid"], c["message"], c["history"], model)
        ms = int((time.time() - t0) * 1000)
        answer = res["answer"]
        if c["kind"] == "denied":
            ok, why = (not res["granted"] and not re.search(r"INR\s*\d", answer), "refuses without access")
        else:
            ok, why = check(answer)
        routed = c["intents"] <= set((res.get("rewrite") or {}).get("intents", [])) if c["intents"] else True
        v = res.get("verified") or {}
        row = {"qid": c["qid"], "clock": b["question"]["clock"], "kind": c["kind"], "message": c["message"],
               "repeat": bool(c.get("repeat")), "correct": ok, "expected": why,
               "grounded": bool(v.get("ok")) or c["kind"] in ("denied",), "fallback": bool(v.get("fallback")),
               "routed": routed, "intents": (res.get("rewrite") or {}).get("intents", []),
               "rewrite_mode": (res.get("rewrite") or {}).get("mode"), "cache_hit": res["cache_hit"],
               "cache": res.get("cache"), "tier": res.get("tier"), "ttft_ms": res.get("ttft_ms"),
               "tokens": res.get("tokens"), "within_budget": res.get("within_budget"), "prompt": res.get("prompt"),
               "ms": ms, "llm_calls": res["llm_calls"], "model_used": res.get("model_used"),
               "degraded": res["degraded"], "answer": answer, "checks": v.get("checks")}
        rows.append(row)
        if verbose:
            print(f"{'PASS' if ok else 'FAIL'} {row['clock']:>8} {c['kind']:<12} {ms:>6} ms  "
                  f"ttft={row['ttft_ms']}  {row['tier'] or '-':5} calls={row['llm_calls']} tok={(row['tokens'] or {}).get('input')}"
                  f"{'  cache:' + row['cache'] if row['cache_hit'] else ''}{'  fallback' if row['fallback'] else ''}  {why}")
    fresh = [r for r in rows if not r["cache_hit"] and r["kind"] != "denied"]
    lat = [r["ms"] for r in fresh]
    summary = {
        "cases": len(rows),
        "accuracy": round(sum(r["correct"] for r in rows) / len(rows), 3),
        "grounded_rate": round(sum(r["grounded"] for r in rows) / len(rows), 3),
        "fallback_rate": round(sum(r["fallback"] for r in rows) / len(rows), 3),
        "routing_recall": round(sum(r["routed"] for r in rows) / len(rows), 3),
        "latency_ms_p50": pct(lat, 0.5), "latency_ms_p95": pct(lat, 0.95),
        "avg_llm_calls": round(statistics.mean(r["llm_calls"] for r in fresh), 2) if fresh else None,
        "cache_hit_ms": next((r["ms"] for r in rows if r["cache_hit"]), None),
        "cache_hits": {k: sum(1 for r in rows if r["cache"] == k) for k in ("exact", "semantic")},
        "within_budget": round(sum(1 for r in rows if r["ms"] <= 5000) / len(rows), 3),
        "ttft_ms_p50": pct([r["ttft_ms"] for r in fresh if r["ttft_ms"]], 0.5),
        "avg_input_tokens": round(statistics.mean((r["tokens"] or {}).get("input", 0) for r in fresh)) if fresh else None,
        "avg_output_tokens": round(statistics.mean((r["tokens"] or {}).get("output", 0) for r in fresh)) if fresh else None,
        "tiers": {k: sum(1 for r in fresh if r["tier"] == k) for k in ("small", "big")},
        "prompt": next((r["prompt"] for r in fresh if r["prompt"]), None),
        "degraded_cases": sum(bool(r["degraded"]) for r in rows),
    }
    from .agent.observability import tracer
    tracer.flush()
    report = {"model": model, "tools": "mcp" if mcp else "local", "data": str(folder),
               "at": datetime.now().isoformat(timespec="seconds"), "summary": summary, "rows": rows}
    EVAL_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for name in (f"report-{model}-{prompt or 'v2'}-{stamp}.json", "latest.json"):
        (EVAL_DIR / name).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    if mcp:
        mcp.close()
    return report
