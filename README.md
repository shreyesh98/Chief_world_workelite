# Chief_world_workelite

**Chief** answers Leena Das at 4:12 pm: *are the 12 Copperleaf buses booked, is 8% the full price increase, and who must do what before 5 pm?* It uses only what she could see at that moment. It shows the evidence and prepares the next step for a person to approve. Nothing is ever sent.

This builds the WorkElate exercise "The 5 pm decision" (brief: [TASK.md](TASK.md), story: [STORY.md](STORY.md), data rules: [GUIDE.md](GUIDE.md)).

## How it solves the task

Two layers:

| Layer | What it does | Uses AI? |
|---|---|---|
| **Rule engine** (`backend/chief/engines`) | Runs the five steps of the brief: find the right agreement, show the real increase, check what the VP approved, find out what "done" meant, decide what happens next. Produces `pilot.jsonl` / `rollout.jsonl`. | No. Passes `check.py` at 100% (605/605 and 6005/6005). |
| **Chief agent** (`backend/chief/agent`) | Answers Leena's questions in plain English, cites records and prepares drafts for approval. Built as agentic RAG on LangGraph with Gemini. Every number it says is checked against the engine. | Yes |

One chat question flows through:

```
gate (access + time cut) → rewrite & route (step, small/big model) → cache (exact / semantic)
   → retrieve (hybrid search + engine facts) → agent (Gemini, streamed) → verify (numbers, sources)
   → drafts? → ask Leena (approve / reject) → act (simulated outbox, re-checked)
```

## What it uses

| Area | Technology |
|---|---|
| Backend | Python 3.11–3.15, Poetry, FastAPI, Pydantic |
| Agent | LangGraph (graph, interrupt for approval), Gemini via `google-genai` (small model `gemini-3.1-flash-lite`, big model `gemini-2.5-flash`), `gemini-embedding-001` |
| Retrieval | Hybrid search: keyword + embedding ranks merged with Reciprocal Rank Fusion |
| Speed | Streaming (server-sent events), 5-second budget per answer, exact cache + RedisVL semantic cache, compact prompts |
| Tools | MCP server (`chief mcp`) exposing the data as access-checked tools |
| Accounts & isolation | Postgres with Row-Level Security, scrypt passwords, HttpOnly session cookie |
| Observability | Langfuse traces and scores (optional), `chief eval`, `/api/metrics` |
| Fault tolerance | Retries with backoff, circuit breakers, model fallback chain; the engine's answer if anything fails |
| Frontend | React, Vite, TypeScript: a workspace (mail, chat, docs, tasks, sign-offs, outbox) with the Chief panel |

## Who can see what

Users are the people of each renewal case in the data, identified by staff id: lead, buyer, VP, finance, internal analyst and backup (120 accounts). Visibility comes from the data folder:

- you can open **only your own questions** (`questions.jsonl`); anyone else's answers 404 and is logged;
- you see a task only while your latest **access** row for its room is a grant (`access.jsonl`). In the data only the procurement lead (Leena) has one. The analyst's access is revoked, and the VP, Finance, buyer and backup have none.

Each person's chat, approvals, outbox and audit log are stored in Postgres behind Row-Level Security. The database itself refuses another person's rows.

## Quick start

Prerequisites: Python 3.11–3.15 with Poetry, Node 18+, PostgreSQL 15+, Redis 8 (or Redis Stack) with search. You also need the dataset in a `data` folder next to `backend` (here a link to `../data`, never committed).

Create a `.env` in this folder or any parent folder:

```sh
TEST_KEY=<your Gemini API key>
CHIEF_DEMO_PASSWORD=<password given to every demo account>
# optional, for tracing:
LANGFUSE_PUBLIC_KEY=...  LANGFUSE_SECRET_KEY=...  LANGFUSE_BASE_URL=https://cloud.langfuse.com
```

```sh
# 1. backend
cd backend
poetry install
poetry run chief run ../data/1000/renewal -o ../pilot.jsonl      # graded answers, no AI
python3 ../check.py renewal 1000 ../pilot.jsonl                  # PASS
poetry run chief db init                                         # Postgres database, RLS, accounts
CHIEF_TOOLS=mcp BACKEND_PORT=9101 poetry run chief serve --data ../data/1000/renewal

# 2. frontend (second terminal)
cd frontend
npm install
FRONTEND_PORT=5301 BACKEND_PORT=9101 npm run dev
```

Open http://localhost:5301 and sign in as `leena.das.e46014dc@tamarind.example` (pilot question `x29e267e6f08b`) with `CHIEF_DEMO_PASSWORD`. To list any case's people and emails, run `poetry run chief db users --task x79d7179279ab`.

## Useful commands

| Command (in `backend`) | What it does |
|---|---|
| `poetry run chief run <folder> -o out.jsonl` | Graded answers for any data folder |
| `poetry run chief explain <folder> <qid>` | One answer in plain text with evidence |
| `poetry run chief eval --mcp` | Live agent evaluation: accuracy, grounding, latency, tokens, cache |
| `poetry run chief mcp --data <folder>` | The MCP server on its own (stdio) |
| `poetry run chief prompts` | Upload the system prompts to Langfuse |
| `poetry run pytest -q` | 46 tests (offline; API tests use a throwaway `chief_test` database) |

## Results

- `check.py`: **PASS** on 1,000 (605/605) and 10,000 (6005/6005).
- Live agent eval (23 questions): 100% correct, 100% within 5 s, median 1.5 s, first word at about 1.1 s.

## Project layout

```
backend/chief/
  engines/        the five steps (agreement, price, approval, followup, next_action)
  agent/          LangGraph agent: graph, router, rag, rewrite, tools, prompts, semcache, llm, resilience, observability
  api.py          FastAPI: sign-in, per-person routes, streaming chat
  db.py           Postgres accounts, sessions, RLS, audit
  people.py       who belongs to each case and what they may see
  mcp_server.py   MCP tools over the data
  evaluate.py     agent evaluation
backend/tests/    engine, agent, tracing, resilience, workspace and security tests
frontend/src/     workspace UI and Chief panel
eval/             latest evaluation reports
RUN.md            detailed run guide and design notes
```

All people, companies and amounts are fictional. Every action is simulated.
