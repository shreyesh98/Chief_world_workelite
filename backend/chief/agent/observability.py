"""Tracing (Langfuse) + local metrics.

Langfuse: one trace per chat run ("chief-chat", an agent observation) with typed children: guardrail (gate),
chain (rewrite), retriever (semantic cache, RAG search), tool (engine/MCP calls), generation (each Gemini call
with model, token usage, time to first token and the prompt version), evaluator (verify). Scores: verified,
engine_fallback, cache, latency_ms, within_budget, citations. Trace attributes: session, user (viewer id),
tags (tier, model).

Keys come from LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL (environment or the .env above
the backend). Without keys every call here is a no-op, so tracing can never break or slow an answer.
Local metrics (always on) feed /api/metrics and the Quality page.
"""
from __future__ import annotations

import contextlib
import os
import threading
from collections import Counter, deque
from pathlib import Path

from dotenv import dotenv_values


def _env(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    for folder in [Path.cwd(), *Path(__file__).resolve().parents]:
        env = folder / ".env"
        if env.is_file():
            v = dotenv_values(env).get(name)
            if v:
                return v
    return None


class _Null:
    """Stands in for a Langfuse observation when tracing is off."""

    id = None
    trace_id = None

    def update(self, **_):
        return self

    def end(self, **_):
        return self

    def start_observation(self, **_):
        return _Null()

    def score(self, **_):
        return None

    def score_trace(self, **_):
        return None


class Tracer:
    def __init__(self):
        self.client = None
        self.error = None
        pk, sk = _env("LANGFUSE_PUBLIC_KEY"), _env("LANGFUSE_SECRET_KEY")
        base = _env("LANGFUSE_BASE_URL") or _env("LANGFUSE_HOST") or "https://cloud.langfuse.com"
        if pk and sk:
            try:
                from langfuse import Langfuse
                self.client = Langfuse(public_key=pk, secret_key=sk, base_url=base, environment="chief-local")
            except Exception as err:  # noqa: BLE001 - tracing must never block answers
                self.error = str(err)[:200]

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def root(self, name: str, **kw):
        if not self.client:
            return _Null()
        try:
            return self.client.start_observation(name=name, as_type="agent", **kw)
        except Exception:  # noqa: BLE001
            return _Null()

    @contextlib.contextmanager
    def attributes(self, **kw):
        if not self.client:
            yield
            return
        from langfuse import propagate_attributes
        with propagate_attributes(**kw):
            yield

    def child(self, parent, name: str, as_type: str = "span", **kw):
        try:
            return parent.start_observation(name=name, as_type=as_type, **kw)
        except Exception:  # noqa: BLE001
            return _Null()

    def score(self, root, name: str, value, data_type: str, comment: str | None = None):
        try:
            root.score_trace(name=name, value=value, data_type=data_type, comment=comment)
        except Exception:  # noqa: BLE001
            pass

    def url(self, trace_id: str | None) -> str | None:
        if not (self.client and trace_id):
            return None
        try:
            return self.client.get_trace_url(trace_id=trace_id)
        except Exception:  # noqa: BLE001
            return None

    def flush(self):
        if self.client:
            try:
                self.client.flush()
            except Exception:  # noqa: BLE001
                pass


class Metrics:
    """In-process counters for /api/metrics (last 500 answers)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.rows: deque = deque(maxlen=500)
        self.counts: Counter = Counter()

    def record(self, view: dict):
        with self.lock:
            self.rows.append({k: view.get(k) for k in ("total_ms", "ttft_ms", "tier", "cache", "llm_calls")}
                             | {"tokens_in": view["tokens"]["input"], "tokens_out": view["tokens"]["output"],
                                "verified": bool((view.get("verified") or {}).get("ok")),
                                "fallback": bool((view.get("verified") or {}).get("fallback"))})
            self.counts["answers"] += 1
            self.counts[f"tier:{view.get('tier')}"] += 1
            self.counts[f"cache:{view.get('cache')}"] += 1

    def summary(self, budget_ms: int) -> dict:
        with self.lock:
            rows = list(self.rows)
        if not rows:
            return {"answers": 0}

        def pct(vals, q):
            vals = sorted(v for v in vals if v is not None)
            return vals[min(len(vals) - 1, int(round(q * (len(vals) - 1))))] if vals else None
        lat = [r["total_ms"] for r in rows]
        return {
            "answers": len(rows),
            "latency_ms_p50": pct(lat, .5), "latency_ms_p95": pct(lat, .95),
            "ttft_ms_p50": pct([r["ttft_ms"] for r in rows], .5),
            "within_budget": round(sum(1 for v in lat if v is not None and v <= budget_ms) / len(rows), 3),
            "verified_rate": round(sum(r["verified"] for r in rows) / len(rows), 3),
            "fallback_rate": round(sum(r["fallback"] for r in rows) / len(rows), 3),
            "avg_tokens_in": round(sum(r["tokens_in"] for r in rows) / len(rows)),
            "avg_tokens_out": round(sum(r["tokens_out"] for r in rows) / len(rows)),
            "tiers": {k[5:]: v for k, v in self.counts.items() if k.startswith("tier:")},
            "cache": {k[6:]: v for k, v in self.counts.items() if k.startswith("cache:")},
        }


tracer = Tracer()
metrics = Metrics()
