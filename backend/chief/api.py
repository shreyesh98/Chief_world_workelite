"""API for the UI. Every data route needs a logged-in person and serves only that person's own questions.

Who sees what (from the data folder, never from a name or a role):
- questions.jsonl says which questions belong to which staff id: a person can open only their own (anyone
  else's answers 404, as if it did not exist, and the attempt is written to the audit log);
- access.jsonl decides, per room and time, whether that person may see the task (the engine's gate):
  no current grant -> no task details, every result null.
Each person's chat, approvals/outbox and audit log live in Postgres under Row-Level Security (chief/db.py).
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import llm
from .agent import resilience as rz
from .agent.graph import BUDGET_S, Chief
from .agent.observability import metrics, tracer
from .agent.router import TIERS
from .db import DB, Unavailable
from .loader import load
from .outbox import Outbox
from .report import brief, changes
from .workspace import start_my_day, verify, workspace

UI_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
COOKIE = "chief_session"


class Turn(BaseModel):
    role: Literal["user", "model"]
    text: str = Field(max_length=6000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    model: str | None = None
    history: list[Turn] = Field(default_factory=list, max_length=40)


class ResumeRequest(BaseModel):
    decision: Literal["approve", "reject"]


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class Throttle:
    """At most 5 failed logins per email, and 30 per client address, in 5 minutes."""

    def __init__(self, window: float = 300):
        self.window = window
        self.fails: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def blocked(self, *keys: str) -> bool:
        now = time.time()
        with self.lock:
            for k in keys:
                q = self.fails[k]
                while q and now - q[0] > self.window:
                    q.popleft()
                if len(q) >= (5 if "@" in k else 30):
                    return True
        return False

    def fail(self, *keys: str):
        with self.lock:
            for k in keys:
                self.fails[k].append(time.time())


def create_app(folder: str | Path, db: DB | None = None) -> FastAPI:
    data = load(folder)
    by_id = {}
    for q in data.questions:
        by_id.setdefault(q["id"], q)  # duplicates in the feed are the same event
    db = db or DB()
    throttle = Throttle()
    boxes: dict[str, Outbox] = {}        # one simulated outbox per person, rebuilt from Postgres
    boxes_lock = threading.Lock()
    app = FastAPI(title="Chief - the 5 pm decision", version="0.2.0")

    @app.exception_handler(Unavailable)
    def _db_down(_req, _err):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "the account database is unavailable; nothing is shown until it is back"}, 503)

    # ---------- who is asking ----------
    def me(request: Request) -> dict:
        token = request.cookies.get(COOKIE)
        if not token:
            raise HTTPException(401, "log in first")
        user = db.session_user(token)
        if not user:
            raise HTTPException(401, "session expired: log in again")
        return user

    def own(qid: str, user: dict, action: str = "open") -> dict:
        """The question must be this person's own (same staff id and org). Anything else looks like 404."""
        q = by_id.get(qid)
        if q is None or q["viewer"] != user["id"] or q["org"] != user["org"]:
            db.audit(user["id"], action, qid[:40], False)
            raise HTTPException(404, "unknown question")
        return q

    def outbox_of(user: dict) -> Outbox:
        with boxes_lock:
            box = boxes.get(user["id"])
            if box is None:
                box = Outbox()
                for qid in db.outbox_events(user["id"]):  # replay this person's own approvals, in order
                    if qid in by_id:
                        box.apply(brief(data, by_id[qid]))
                boxes[user["id"]] = box
            return box

    # ---------- public ----------
    @app.get("/api/health")
    def health():
        return {"ok": True, "database": db.ok()}

    @app.post("/api/login")
    def login(req: LoginRequest, request: Request, response: Response):
        email = req.email.strip().lower()
        client = request.client.host if request.client else "?"
        if throttle.blocked(email, client):
            raise HTTPException(429, "too many failed attempts; wait a few minutes")
        got = db.login(email, req.password)
        if not got:
            throttle.fail(email, client)
            raise HTTPException(401, "wrong email or password")
        token, user = got
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=8 * 3600, path="/")
        return user

    @app.post("/api/logout")
    def logout(request: Request, response: Response, user: dict = Depends(me)):
        db.logout(user["id"], request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def whoami(user: dict = Depends(me)):
        mine = [q for q in by_id.values() if q["viewer"] == user["id"] and q["org"] == user["org"]]
        return {**user, "questions": len(mine)}

    # ---------- this person's questions ----------
    @app.get("/api/questions")
    def questions(user: dict = Depends(me)):
        """Only the logged-in person's own questions (who asked, when). Task details still need a grant."""
        out = [{"id": q["id"], "at": q["at"], "task": q["task"], "text": q["text"], "viewer": user["name"],
                "viewer_role": user["role"], "viewer_id": user["id"]}
               for q in by_id.values() if q["viewer"] == user["id"] and q["org"] == user["org"]]
        out.sort(key=lambda x: (x["task"], x["at"]))
        return out

    @app.get("/api/brief/{qid}")
    def get_brief(qid: str, user: dict = Depends(me)):
        return brief(data, own(qid, user))

    @app.get("/api/timeline/{qid}")
    def timeline(qid: str, user: dict = Depends(me)):
        """All clock stops for the same task and viewer, with what changed at each stop."""
        q = own(qid, user)
        stops = sorted((x for x in by_id.values() if x["task"] == q["task"] and x["viewer"] == q["viewer"]),
                       key=lambda x: x["_at"])
        out, prev = [], None
        for s in stops:
            b = brief(data, s)
            out.append({
                "id": s["id"], "clock": b["question"]["clock"], "at": s["at"],
                "granted": b["access"]["granted"],
                "action": (b["graded"]["next"] or {}).get("action"),
                "state": (b["graded"]["followup"] or {}).get("state"),
                "buses": b.get("headline", {}).get("buses", {}).get("status"),
                "leena_must_act": bool(b["access"]["granted"] and b["graded"]["next"]
                                        and b["graded"]["next"]["action"] != "closed"),
                "changes": changes(prev, b["graded"]),
            })
            prev = b["graded"]
        return out

    @app.post("/api/replay/{qid}")
    def replay(qid: str, user: dict = Depends(me)):
        """Process the question as an event. A second replay is detected and changes nothing."""
        box = outbox_of(user)
        outcome = box.apply(brief(data, own(qid, user, "replay")))
        if not outcome["duplicate"]:
            db.add_outbox_event(user["id"], qid, "replay", outcome)
        return {"outcome": outcome, "outbox": box.state()}

    @app.get("/api/workspace/{qid}")
    def get_workspace(qid: str, user: dict = Depends(me)):
        """The room's mail, chat, docs, tasks, approvals and reminders as of the question time."""
        return workspace(data, own(qid, user))

    @app.get("/api/day/{qid}")
    def get_day(qid: str, user: dict = Depends(me)):
        """Start my day: every case this viewer asks about, at this clock. Needs you / slipping / handled."""
        return start_my_day(data, own(qid, user), by_id)

    @app.post("/api/approve/{qid}")
    def approve(qid: str, user: dict = Depends(me)):
        """Chief asks first: only an explicit approval records the prepared actions (simulated, never sent)."""
        b = brief(data, own(qid, user, "approve"))
        box = outbox_of(user)
        outcome = box.apply(b)
        if not outcome["duplicate"]:
            db.add_outbox_event(user["id"], qid, "approve", outcome)
        db.audit(user["id"], "approve", qid, True)
        state = box.state()
        return {"outcome": outcome, "outbox": state, "checks": verify(b, state)}

    @app.get("/api/outbox")
    def get_outbox(user: dict = Depends(me)):
        return outbox_of(user).state()

    @app.post("/api/outbox/reset")
    def reset_outbox(user: dict = Depends(me)):
        db.clear_outbox(user["id"])
        with boxes_lock:
            boxes.pop(user["id"], None)
        return outbox_of(user).state()

    @app.get("/api/audit")
    def get_audit(user: dict = Depends(me)):
        """This person's own audit trail (logins, approvals, refused requests)."""
        return db.audit_rows(user["id"])

    # ---------- the agent ----------
    mcp = None
    if os.environ.get("CHIEF_TOOLS", "local") == "mcp":
        from .agent.mcp_client import MCPBridge
        mcp = MCPBridge(folder)  # if it fails to start, every tool call falls back to in-process
    chief = Chief(data, Outbox(), by_id, mcp=mcp)
    app.state.chief = chief

    @app.get("/api/agent")
    def agent_info(user: dict = Depends(me)):
        """Agent status: key found, models, routing tiers, tool backend, breakers, cache, tracing."""
        return {"available": llm.available(), "models": ["auto", *llm.MODELS], "default": "auto",
                "tiers": {k: v["model"] for k, v in TIERS.items()}, "budget_ms": int(BUDGET_S * 1000),
                "rewrite_model": llm.REWRITE_MODEL, "embedding": llm.EMBED_MODEL, "key_name": llm.KEY_NAME,
                "tools": "mcp" if mcp else "local", "mcp_up": bool(mcp and mcp.up), "mcp_error": mcp.error if mcp else None,
                "breakers": rz.breaker_states(), "cache": chief.cache.stats(),
                "tracing": {"langfuse": tracer.enabled, "error": tracer.error}}

    @app.get("/api/metrics")
    def get_metrics(user: dict = Depends(me)):
        """Live answer metrics (numbers only, no answers): latency, first token, tokens, tiers, cache."""
        return {"budget_ms": int(BUDGET_S * 1000), **metrics.summary(int(BUDGET_S * 1000)),
                "cache": chief.cache.stats(), "langfuse": tracer.enabled}

    def _checked(qid: str, req: ChatRequest, user: dict):
        own(qid, user, "chat")
        model = req.model or "auto"
        if model != "auto" and model not in llm.MODELS:
            raise HTTPException(422, f"unknown model; choose auto or one of {llm.MODELS}")
        if not llm.available():
            raise HTTPException(503, f"{llm.KEY_NAME} not found in .env")
        return model, [h.model_dump() for h in req.history[-8:]]

    def _remember(user: dict, qid: str, message: str, res: dict):
        try:
            db.add_message(user["id"], qid, res.get("thread"), "user", message)
            db.add_message(user["id"], qid, res.get("thread"), "model", res.get("answer", ""),
                           {"verified": (res.get("verified") or {}).get("ok"), "citations": res.get("citations"),
                            "tier": res.get("tier"), "ms": res.get("total_ms")})
        except Exception:  # noqa: BLE001 - history is a convenience; never lose the answer over it
            pass

    @app.post("/api/chat/{qid}")
    def chat(qid: str, req: ChatRequest, user: dict = Depends(me)):
        """Run the LangGraph agent for one message (whole reply). It may pause at 'propose' for a person."""
        model, history = _checked(qid, req, user)
        res = chief.ask(qid, req.message.strip(), history, model, owner=user["id"], outbox=outbox_of(user))
        _remember(user, qid, req.message.strip(), res)
        return res

    @app.post("/api/chat/stream/{qid}")
    def chat_stream(qid: str, req: ChatRequest, user: dict = Depends(me)):
        """Same run, streamed as server-sent events: step, token, reset, final."""
        model, history = _checked(qid, req, user)
        message = req.message.strip()

        def events():
            for ev in chief.stream(qid, message, history, model, owner=user["id"], outbox=outbox_of(user)):
                if ev["type"] == "final":
                    _remember(user, qid, message, ev["result"])
                yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/api/chat/history/{qid}")
    def chat_history(qid: str, user: dict = Depends(me)):
        own(qid, user)
        return db.messages(user["id"], qid)

    @app.post("/api/chat/resume/{thread}")
    def chat_resume(thread: str, req: ResumeRequest, user: dict = Depends(me)):
        """Resume a paused run of YOUR OWN: 'approve' records the drafts (simulated), 'reject' discards them."""
        run = chief.runs.get(thread)
        if not run or run.get("owner") != user["id"]:
            db.audit(user["id"], "resume", thread[:40], False)
            raise HTTPException(404, "unknown or finished run")
        res = chief.resume(thread, req.decision)
        result = res.get("result") or {}
        if result.get("recorded") and not (result.get("outcome") or {}).get("duplicate"):
            db.add_outbox_event(user["id"], run.get("qid", ""), "approve", result.get("outcome") or {})
        db.audit(user["id"], f"resume:{req.decision}", thread, True)
        return res

    @app.get("/api/eval")
    def get_eval(user: dict = Depends(me)):
        """The latest evaluation: aggregate numbers, and answer rows only for this person's own questions."""
        path = EVAL_DIR / "latest.json"
        if not path.exists():
            raise HTTPException(404, "no evaluation yet: run `poetry run chief eval`")
        rep = json.loads(path.read_text())
        rep["rows"] = [r for r in rep.get("rows", []) if by_id.get(r.get("qid"), {}).get("viewer") == user["id"]]
        return rep

    if UI_DIST.exists():
        app.mount("/assets", StaticFiles(directory=UI_DIST / "assets"), name="assets")

        @app.get("/")
        def index():
            return FileResponse(UI_DIST / "index.html")

    return app
