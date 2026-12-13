# Chief · run it

Decision assistant for "Are the 12 buses booked?". Python 3.11–3.15 with Poetry for the backend, React + Vite for the UI. The graded answers (`chief run`) use no model, no network and no database: the JSONL folder is read once into memory and never written to. The chat agent adds Gemini, Redis and Postgres (sections below). Every message and reminder is simulated.

## Setup (once)

```sh
cd backend && poetry install          # FastAPI, Uvicorn, Pydantic; engine itself is stdlib only
cd ../frontend && npm install && npm run build   # optional: only needed to change the UI
```

## One command for any data folder

```sh
cd backend
poetry run chief run ../data/1000/renewal  -o ../pilot.jsonl
poetry run chief run ../data/10000/renewal -o ../rollout.jsonl
python3 ../check.py renewal 1000 ../pilot.jsonl      # PASS 605/605
python3 ../check.py renewal 10000 ../rollout.jsonl   # PASS 6005/6005
```

`chief run <folder>` accepts any folder that contains `questions.jsonl` and the record tables.

## Run backend and frontend on your own ports

```sh
# Terminal 1 - backend (API; also serves the built UI)
cd backend
BACKEND_PORT=9100 poetry run chief serve --data ../data/1000/renewal
# or: poetry run chief serve --data ../data/1000/renewal --port 9100 --host 0.0.0.0

# Terminal 2 - frontend dev server (proxies /api to BACKEND_PORT)
cd frontend
FRONTEND_PORT=5300 BACKEND_PORT=9100 npm run dev
```

Open http://localhost:5300. Both ports must be free (`strictPort`). Use `../data/10000/renewal` for the rollout data.

## The workspace UI (this folder)

The UI is laid out like an office suite with Chief beside it, following the PDF's story. Leena opens the workspace, sees the messages, and asks Chief:

- **Rail of apps:** Hub (Start my day: Needs you / Slipping / Handled, each with its reason, plus the live-test stops), Brief (the five steps, price table, what changed, the checker row), Mail, Chat, Docs, Tasks, Sign-offs and Outbox. Every app shows only this room's records with `at <= question time`. Each record carries a tag: Chief used it, rejected it, or it looks right but isn't, with the reason.
- **Chief panel:** answers Leena's question, then offers one chip per step. Every answer lists the records it read; click one to open it in its app.
- **Asks first:** the reminder and the capacity-only supplier draft wait on an approval card. **Approve** records them in the simulated outbox (nothing is ever sent). Chief then re-reads the outbox and lists its checks: nothing sent, at most one visible reminder, the ring time, the privacy filter, and the `HOLD <lot> / ` prefix. **Replay same event** shows that a duplicate creates nothing.
- **Clock bar:** 4:12 → 5:01 stops for the live test.

New endpoints: `GET /api/workspace/{qid}`, `GET /api/day/{qid}`, `POST /api/approve/{qid}`.

`data` in this folder is a link to `../data`, the shared dataset, which is read-only and not copied.

## People, sign-in and data isolation (Postgres)

Who the users are comes from the data folder, never from a name: the people of each renewal case in
`staff.jsonl` (lead, buyer, VP, finance, analyst, backup), identified by staff id. Names repeat (the pilot case
alone has two Vikram Shahs), ids do not.

What each person sees comes from the data too:
- `questions.jsonl`: you can open only your own questions. Anyone else's question answers 404 (as if it did not exist) and is written to your audit log.
- `access.jsonl`: the task is visible only while your latest access row for its room is a grant ("an authorised viewer is the procurement lead", GUIDE.md). No grant → no task details.

| Pilot case person | Role | What they see |
|---|---|---|
| Leena Das | lead | her 11 questions; access granted |
| Kavya Rao | internal analyst | her 2 questions; access revoked → no details |
| Arjun Mehta | buyer (task owner) | no questions of his own → nothing |
| Vikram Shah ×2 | VP and a namesake | nothing |
| Neha Iyer | finance | nothing |
| Nisha Paul | backup | nothing |

Postgres keeps each person's own state: accounts, sessions, chat history, approvals/outbox, audit log. Every
table has **Row-Level Security** (forced); the app connects as `chief_app`, which owns nothing, and sets
`app.user_id` per request, so the database itself refuses another person's rows. Passwords are scrypt
hashes; sessions are random tokens (only their SHA-256 is stored) in an HttpOnly, SameSite=Strict cookie,
8 h; 5 failed logins per email in 5 min → 429. If Postgres is down, nothing is shown (503): it fails closed.

```sh
cd backend
poetry run chief db init                       # creates database `chief`, role `chief_app`, RLS, 120 accounts
poetry run chief db users --task x79d7179279ab # the pilot case's people, emails and what each may see
```
The demo password for every account is `CHIEF_DEMO_PASSWORD` in `paytm demo/.env`. Sign in at the UI with
e.g. `leena.das.e46014dc@tamarind.example` (pilot Leena) or `vikram.shah.751fe61d@tamarind.example` (VP: sees nothing).
Settings: `CHIEF_DATABASE_URL` (default `postgresql://chief_app@/chief?host=/tmp`), `CHIEF_DATABASE_ADMIN_URL` (for `db init`).

## Chief agent: agentic RAG + LangGraph + Gemini + MCP

The graded answers (`chief run`, `check.py`) still come from the offline engine, with no AI involved. The agent is a chat layer on top of it: it explains, searches and prepares drafts, but every fact it states is checked against the engine.

**Key:** the backend reads `TEST_KEY` from the `.env` above the project (`paytm demo/.env`). The key is never logged or returned. If the key is missing, the UI falls back to the offline engine answers.

```
gate -> rewrite + route -(exact / semantic cache hit, out of scope)-> END
          |
       retrieve (RRF hybrid search with the one query vector + engine facts for the routed steps)
          |
        agent <-> tools   small: gemini-3.1-flash-lite, no tools | big: gemini-2.5-flash, tools
          |               answer tokens streamed to the UI (SSE)
        verify -(miss: retry once if >1.6 s of the 5 s budget is left)-> agent   (else engine answer)
          |
   drafts? -> propose [LangGraph interrupt: a person approves] -> act (simulated outbox, re-checked)
```

| Concern | How |
|---|---|
| Query rewrite | Keyword routing to the 5 steps plus term expansion on every message; `gemini-3.1-flash-lite` rewrites follow-ups and very short questions into standalone ones (capped at 1.2 s) |
| Model routing | Rules, no model call: one step + short question → **small** model, 3 records, 60 words, no tool declarations; several steps / action / follow-up / "explain" → **big** model, 5 records, tools. `auto` in the UI; any model can still be picked |
| Streaming | `POST /api/chat/stream/{qid}` sends server-sent events: `step` (graph progress), `token` (answer text), `reset` (a retry or the engine answer replaces it), `final` (checked result). First word in ~0.9–1.1 s |
| 5 s budget | `CHIEF_BUDGET_S=5` per answer, enforced on our side (Gemini refuses server deadlines under 10 s). Retry only if time is left; otherwise the engine's answer, which is always correct and instant |
| Semantic cache | Level 1: exact LRU (4 ms). Level 2: **RedisVL** `SemanticCache` on local Redis 8 (index `chief-semcache`), cosine distance ≤ 0.2, filtered by question moment (qid) and routed steps, TTL 1 h. Only verified or engine answers are stored. Redis down → level 1 only |
| Prompt optimization | Prompt **v2**: one short rule block, facts as `key=value` lines (not JSON), top-k records cut to 260–380 chars, short history. `chief eval --prompt v1` compares: same accuracy, 1,620 vs 1,726 input tokens per answer |
| Token optimization | Small tier sends no tool schemas; output caps (220 / 450 tokens); thinking off for 2.5 Flash; one embedding per question reused for cache and search; cache hits use 0 tokens |
| Langfuse | One trace per answer: `agent` root with `guardrail` (gate), `chain` (rewrite+route), `retriever` (cache, hybrid search with record ids = citations), `tool` (engine / MCP calls), `generation` (model, tokens, first-token time, prompt version), `evaluator` (verify). Scores: verified, engine_fallback, citations, cache, tier, latency_ms, within_budget. Session = chat run, user = viewer id. Prompt management: `chief prompts` uploads v1/v2 as `chief-system`; v2 (`production`) is fetched with the local text as fallback |
| Accuracy | Rupee figures may only come from engine results. Verify checks amounts, Indian format, percentages, cited ids, responsible person, bus status, "increase vs original" |
| Fault tolerance | Retries with backoff, a circuit breaker per dependency (`llm:<model>`, `embed`, `mcp`, `redis`), model fallback chain. Degradation: embeddings → keyword search, Redis → exact cache, MCP → in-process tools, model or budget → engine answer, Langfuse missing → tracing off |
| MCP | `chief mcp` serves the JSON data as access-checked tools. `CHIEF_TOOLS=mcp` makes the agent use it |
| Validation | Pydantic request models (422). `chief eval` scores accuracy, grounding, routing, latency, budget, first token, tokens, tiers, cache; the UI **Quality** page shows it; `GET /api/metrics` gives live numbers |

**Langfuse keys** (optional): add `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL` (e.g. `https://cloud.langfuse.com`) to `paytm demo/.env`, restart, then `poetry run chief prompts` once. Without keys tracing is a no-op.
**Redis:** needs Redis 8 (or Redis Stack) with search on `redis://localhost:6379` (`CHIEF_REDIS_URL`); `CHIEF_SEMCACHE=off` disables level 2.

```sh
cd backend
poetry run pytest -q                                            # 46 tests (API tests use a throwaway `chief_test` database), offline (stand-in Gemini, in-memory Langfuse)
CHIEF_TOOLS=mcp poetry run chief eval --mcp                     # live eval -> eval/latest.json
poetry run chief eval --mcp --prompt v1                         # compare prompt versions
CHIEF_TOOLS=mcp BACKEND_PORT=9101 poetry run chief serve --data ../data/1000/renewal
poetry run chief mcp --data ../data/1000/renewal                # MCP server alone (stdio)
```

Settings (env): `CHIEF_BUDGET_S` (5), `CHIEF_SMALL_MODEL` (gemini-3.1-flash-lite), `CHIEF_BIG_MODEL` (gemini-2.5-flash), `CHIEF_REWRITE_MODEL`, `CHIEF_PROMPT` (v2), `CHIEF_TOOLS=local|mcp`, `CHIEF_REDIS_URL`, `CHIEF_SEMCACHE=on|off`, `CHIEF_SEMCACHE_DISTANCE` (0.2), `CHIEF_KEY_NAME` (TEST_KEY).

API: `GET /api/agent`, `GET /api/metrics`, `POST /api/chat/{qid}`, `POST /api/chat/stream/{qid}` (SSE), `POST /api/chat/resume/{thread}`, `POST /api/agent/cache/clear`, `GET /api/eval`.

Last live eval (auto routing, tools via MCP, 23 cases): **accuracy 100%, within 5 s 100%, verified 95.7% (1 engine fallback, caught by verify), routing 100%, p50 1.5 s, p95 2.9 s, first word p50 1.1 s, 1.25 model calls, 1,620 input / 122 output tokens per answer, exact cache 4 ms, semantic cache hit 386 ms.**

## Other commands

| Command | What it does |
| --- | --- |
| `poetry run chief explain ../data/1000/renewal x29e267e6f08b` | Leena's answer in plain text: verdict, evidence, rejected records, tempting mistakes, drafts |
| `poetry run chief serve --data ../data/1000/renewal` | API + UI on http://127.0.0.1:8000 (clock stops, evidence, replay, outbox) |
| `poetry run chief bench ../data/10000/renewal [--baseline]` | time, peak memory, cost after one record update |
| `poetry run pytest -q` | pilot answer, clock stops, duplicate replay, privacy, access gate |

## Layout

```
backend/chief/
  loader.py      JSONL -> records indexed by (org, room); times parsed with offsets
  snapshot.py    access gate + "records at or before t" snapshot + evidence trace
  parsing.py     contract clauses and "Item | INR x | term" lines
  engines/       agreement, price, approval, followup, next_action (one per PDF step)
  core.py        runs the five engines; strips internal fields for JSONL
  report.py      Leena's brief: verdicts, evidence, tempting mistakes, changes between stops
  drafts.py      internal reminder + capacity-only supplier draft, privacy filter
  outbox.py      simulated, idempotent outbox (one reminder per org + task)
  api.py         read-only FastAPI + static UI
frontend/src/    App.tsx (single screen), types.ts, index.css
```
