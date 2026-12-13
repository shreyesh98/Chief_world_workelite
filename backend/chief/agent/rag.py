"""Retrieval over ONE snapshot: the task's room, the asker's org, records with at <= question time.

Nothing outside the snapshot is ever indexed for a question, so search can't surface another
team's mail or a message from the future. Ranking is hybrid (Gemini embeddings + lexical, fused with RRF).
If embeddings fail, lexical only. Embeddings are cached on disk by text hash, so each record is embedded once.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from pathlib import Path

from ..snapshot import Snapshot
from ..timeutil import clock
from . import llm

TABLES = ["mail", "chat", "documents", "tasks", "signoffs", "handoffs", "policy", "reminders"]
DIM = 768
_lock = threading.Lock()
WORD = re.compile(r"[a-z0-9][a-z0-9.@_-]*", re.I)


def _name(snap: Snapshot, staff_id):
    p = snap.person(staff_id) if staff_id else None
    return f"{p['name']} ({p['role']})" if p else (staff_id or "unknown")


def _email(snap: Snapshot, email):
    p = snap.person_by_email(email)
    return f"{p['name']} ({p['role']}) <{email}>" if p else f"<{email}> (not on staff list)"


def record_text(snap: Snapshot, table: str, r: dict) -> str:
    when = f"{clock(r['_at'])} ({r['at']})"
    if table == "mail":
        files = ", ".join(r.get("files") or []) or "none"
        return (f"EMAIL {r['id']} at {when}, {r['delivery']}. From {_email(snap, r['sender'])} to {_email(snap, r['to'])}. "
                f"Subject: {r['subject']}. Attachments: {files}.\n{r['body']}")
    if table == "chat":
        return f"CHAT {r['id']} at {when} by {_name(snap, r['writer'])} on task {r.get('link')}: {r['text']}"
    if table == "documents":
        meta = ", ".join(f"{k} {r[k]}" for k in ("kind", "status", "effective", "access_ends", "parent", "series", "docket") if r.get(k))
        return f"DOCUMENT {r['id']} at {when}: '{r['title']}' ({meta}).\n{r['text']}"
    if table == "tasks":
        return (f"TASK {r['id']} at {when}: '{r['title']}', owner {_name(snap, r.get('owner'))}, due {r.get('due')}, "
                f"source {r.get('source')}. {r.get('summary', '')}")
    if table == "signoffs":
        return f"SIGN-OFF {r['id']} at {when}: {_name(snap, r['by'])} decided '{r['decision']}' on quote {r['quote']}"
    if table == "handoffs":
        return f"HANDOFF {r['id']} at {when}: task {r['task']} to {_name(snap, r['to'])}, status {r['status']}"
    if table == "policy":
        return (f"POLICY {r['id']} at {when}: VP {_name(snap, r['vp'])}, Finance {_name(snap, r['finance'])}, "
                f"max {r['max_bps']} bps, year-one limit INR {r['year_one_limit']:,}. Note: {r.get('note', '')}")
    if table == "reminders":
        return f"REMINDER {r['id']} at {when}: task {r['task']}, owner {_name(snap, r.get('owner'))}, due {r['due']}, {r['status']}"
    return f"{table.upper()} {r['id']} at {when}"


def corpus(snap: Snapshot) -> list[dict]:
    out = []
    for table in TABLES:
        for r in snap.table(table):
            out.append({"id": r["id"], "table": table, "clock": clock(r["_at"]), "text": record_text(snap, table, r)})
    return out


CACHE_FILE = Path(__file__).resolve().parents[2] / ".cache" / f"embeddings-{DIM}.json"
_disk_loaded = False


def _load_disk():
    global _disk_loaded
    if _disk_loaded:
        return
    _disk_loaded = True
    try:
        for k, v in json.loads(CACHE_FILE.read_text()).items():
            _vec[k] = v
    except (OSError, ValueError):
        pass


def _save_disk():
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_vec))
        tmp.replace(CACHE_FILE)  # atomic: a crash never leaves a half-written cache
    except OSError:
        pass


_vec: dict[str, list[float]] = {}   # sha1(text) -> unit vector, shared by all rooms, persisted to disk


def _key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:20]


def _norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [round(x / n, 5) for x in v]


def _embed(texts: list[str], task: str) -> list[list[float]]:
    out = []
    for i in range(0, len(texts), 100):
        out += llm.embed(texts[i:i + 100], task, DIM)
    return out


def _lexical(query: str, text: str) -> float:
    q = {w.lower() for w in WORD.findall(query) if len(w) > 2} - STOP
    if not q:
        return 0.0
    t = {w.lower() for w in WORD.findall(text)}
    exact = sum(1 for w in q if ("@" in w or (w.startswith("x") and len(w) == 13)) and w in t)
    return len(q & t) / len(q) + exact


STOP = {"the", "and", "for", "did", "was", "what", "who", "how", "are", "our", "has", "have", "with", "this", "that",
        "does", "is", "any", "anyone", "should", "would", "could", "we", "you", "it"}
RRF_K = 60


class Retriever:
    """Hybrid retrieval: semantic rank and lexical rank fused with Reciprocal Rank Fusion (RRF).
    Records the engine used as evidence get a small boost, so look-alikes rank below the real ones."""

    def __init__(self, snap: Snapshot, boost_ids: set[str] | None = None):
        self.snap = snap
        self.docs = corpus(snap)
        self.by_id = {d["id"]: d for d in self.docs}
        self.boost = boost_ids or set()
        self.mode = "hybrid"
        self.embedded_now = 0
        with _lock:
            _load_disk()
        try:
            missing = [d for d in self.docs if _key(d["text"]) not in _vec]
            if missing:
                vecs = _embed([d["text"][:4000] for d in missing], "RETRIEVAL_DOCUMENT")
                with _lock:
                    for d, v in zip(missing, vecs):
                        _vec[_key(d["text"])] = _norm(v)
                    _save_disk()
                self.embedded_now = len(missing)
        except Exception:  # network, quota or open breaker: lexical only
            self.mode = "lexical"

    def search(self, query: str, k: int = 6, table: str | None = None, qvec: list[float] | None = None) -> list[dict]:
        """qvec: an embedding of the question computed once upstream (saves an embedding call per answer)."""
        pool = [d for d in self.docs if not table or d["table"] == table]
        lex = sorted(pool, key=lambda d: _lexical(query, d["text"]), reverse=True)
        ranks = [lex]
        if self.mode == "hybrid":
            try:
                qv = _norm(qvec) if qvec is not None else _norm(_embed([query], "RETRIEVAL_QUERY")[0])
                sem = sorted(pool, key=lambda d: -sum(a * b for a, b in zip(qv, _vec.get(_key(d["text"]), []))))
                ranks.append(sem)
            except Exception:
                self.mode = "lexical"
        score = {d["id"]: 0.0 for d in pool}
        for ranking in ranks:
            for r, d in enumerate(ranking):
                score[d["id"]] += 1.0 / (RRF_K + r + 1)
        for i in self.boost:
            if i in score:
                score[i] += 0.5 / RRF_K
        best = sorted(pool, key=lambda d: score[d["id"]], reverse=True)[:k]
        return [dict(d, score=round(score[d["id"]] * RRF_K, 3)) for d in best]
