"""Command line: `chief run <folder>` writes JSON Lines; `chief bench`; `chief explain`; `chief serve`."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tracemalloc
from pathlib import Path

from .core import answer
from .loader import load


def _make_baseline(data):
    """Baseline: no (org, room) index - every question scans every record of every table."""
    flat = {}
    for (org, room), tables in data.rooms.items():
        for name, records in tables.items():
            flat.setdefault(name, []).extend(records)

    def scan(org, room):
        return {name: sorted((r for r in records if r["org"] == org and r["room"] == room), key=lambda r: r["_at"])
                for name, records in flat.items()}
    data.room = scan
    return data


def run(folder: Path, out, baseline: bool = False) -> int:
    data = load(folder)
    if baseline:
        _make_baseline(data)
    seen = set()
    count = 0
    for question in data.questions:
        if question["id"] in seen:  # replayed event: same answer already written once
            continue
        seen.add(question["id"])
        out.write(json.dumps(answer(data, question), allow_nan=False, ensure_ascii=False) + "\n")
        count += 1
    return count


def bench(folder: Path, baseline: bool = False) -> dict:
    import io
    import resource

    tracemalloc.start()
    started = time.perf_counter()
    count = run(folder, io.StringIO(), baseline)
    total = time.perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    # Cost of answering the same question again after one record changes:
    # reload is not needed - only that room's records are re-filtered.
    data = load(folder)
    if baseline:
        _make_baseline(data)
    q = data.questions[0]
    room = data.tasks[(q["org"], q["task"])]["room"]
    mails = data.room(q["org"], room).get("mail", [])
    if mails:
        mails[-1] = dict(mails[-1], body=mails[-1]["body"] + " ")
    started = time.perf_counter()
    answer(data, q)
    after_update = time.perf_counter() - started

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mib = rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024
    return {
        "folder": str(folder),
        "approach": "baseline (full scan)" if baseline else "entry (room index)",
        "questions": count,
        "total_seconds": round(total, 3),
        "peak_python_heap_mib": round(peak / (1024 * 1024), 2),
        "peak_rss_mib": round(rss_mib, 1),
        "seconds_after_one_update": round(after_update, 5),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="chief", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="answer every question in a folder as JSON Lines")
    p.add_argument("folder", type=Path)
    p.add_argument("-o", "--output", type=Path)
    p.add_argument("--baseline", action="store_true", help="full-scan baseline (same answers, slower)")
    b = sub.add_parser("bench", help="time and peak memory for one folder")
    b.add_argument("folder", type=Path)
    b.add_argument("--baseline", action="store_true", help="measure the full-scan baseline instead")
    e = sub.add_parser("explain", help="human-readable answer with evidence for one question")
    e.add_argument("folder", type=Path)
    e.add_argument("question")
    s = sub.add_parser("serve", help="start the read-only API and UI")
    s.add_argument("--data", type=Path, required=True, help="folder with questions.jsonl")
    s.add_argument("--host", default=os.environ.get("BACKEND_HOST", "127.0.0.1"))
    s.add_argument("--port", type=int, default=int(os.environ.get("BACKEND_PORT", "8000")),
                   help="port to listen on (default: $BACKEND_PORT or 8000)")
    m = sub.add_parser("mcp", help="run the MCP server (stdio) over a data folder")
    m.add_argument("--data", type=Path, required=True)
    v = sub.add_parser("eval", help="validate the agent: accuracy, grounding, routing, latency")
    v.add_argument("--data", type=Path, default=Path("../data/1000/renewal"))
    v.add_argument("--model", default=None)
    v.add_argument("--mcp", action="store_true", help="route agent tools through the MCP server")
    v.add_argument("--prompt", choices=["v1", "v2"], default=None, help="system prompt version (default v2)")
    sub.add_parser("prompts", help="upload the system prompts to Langfuse prompt management")
    d = sub.add_parser("db", help="Postgres: create the database and accounts, or list a case's people")
    d.add_argument("action", choices=["init", "users"])
    d.add_argument("--data", type=Path, default=Path("../data/1000/renewal"))
    d.add_argument("--task", default=None, help="users: only the people of this task's case")
    args = parser.parse_args(argv)

    if args.cmd == "run":
        if args.output:
            with args.output.open("w", encoding="utf-8") as fh:
                run(args.folder, fh, args.baseline)
        else:
            run(args.folder, sys.stdout, args.baseline)
    elif args.cmd == "bench":
        print(json.dumps(bench(args.folder, args.baseline), indent=2))
    elif args.cmd == "explain":
        from .report import explain
        print(explain(load(args.folder), args.question))
    elif args.cmd == "serve":
        import uvicorn
        from .api import create_app
        print(f"Chief API + UI on http://{args.host}:{args.port}  (data: {args.data})")
        uvicorn.run(create_app(args.data), host=args.host, port=args.port)
    elif args.cmd == "mcp":
        from .mcp_server import main as mcp_main
        mcp_main(str(args.data))
    elif args.cmd == "eval":
        from .evaluate import run as run_eval
        report = run_eval(str(args.data), args.model or "auto", use_mcp=args.mcp, prompt=args.prompt)
        print(json.dumps(report["summary"], indent=2))
    elif args.cmd == "db" and args.action == "init":
        import getpass
        from .db import init
        from .agent.observability import _env
        pw = _env("CHIEF_DEMO_PASSWORD") or getpass.getpass("Password for every demo account: ")
        if len(pw) < 8:
            sys.exit("use a password of at least 8 characters")
        print(json.dumps(init(args.data, pw)))
    elif args.cmd == "db" and args.action == "users":
        from .people import case_people
        for p in case_people(args.data, args.task):
            print(f"{p['role']:<8} {p['name']:<14} {p['email']:<44} {p['id']}  {p['sees']}")
    elif args.cmd == "prompts":
        from .agent.prompts import push
        for line in push():
            print("uploaded", line)


if __name__ == "__main__":
    main()
