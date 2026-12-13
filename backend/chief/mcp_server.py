"""MCP server: the renewal JSON data, exposed as tools any MCP client can call (the Chief agent, Claude Desktop,
an IDE ...).

Every tool takes a question id. The question fixes the org, the viewer and the time, so the same access gate
and as-of snapshot as the engine apply: no grant -> an error and no data; never a record from the future.
Nothing here can send anything; prepare_next_step only returns drafts for a person to review.

Run:  poetry run chief mcp --data ../data/1000/renewal      (stdio transport)
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

from .agent.rag import Retriever
from .agent.tools import STEP_TOOLS, Toolkit
from .loader import load
from .report import brief as make_brief
from .snapshot import open_snapshot


def build(folder: str | Path) -> MCPServer:
    data = load(folder)
    by_id: dict[str, dict] = {}
    for q in data.questions:
        by_id.setdefault(q["id"], q)
    kits: dict[str, Toolkit] = {}

    def kit(qid: str) -> Toolkit:
        if qid in kits:
            return kits[qid]
        q = by_id.get(qid)
        if q is None:
            raise ValueError(f"unknown question {qid}")
        snap, reason = open_snapshot(data, q)
        if snap is None:
            raise PermissionError(reason)
        b = make_brief(data, q)
        boost = {e["id"] for s in b["steps"] for e in s["evidence"]}
        kits[qid] = Toolkit(b, Retriever(snap, boost))
        return kits[qid]

    server = MCPServer(
        name="chief-renewal", log_level="WARNING",
        instructions="Supplier-renewal records for one question at a time. Pass the question id to every tool. "
                     "Engine tools (check_*, decide_next) give exact values; search tools give evidence.")

    @server.tool(description="List the questions in this data folder (who asks, about which task, when).")
    def list_questions() -> dict:
        return {"questions": [{"id": q["id"], "org": q["org"], "viewer": q["viewer"], "task": q["task"],
                               "at": q["at"], "text": q["text"]} for q in by_id.values()]}

    @server.tool(description="Search this task's records visible at the question time.")
    def search_records(qid: str, query: str,
                       table: Literal["mail", "chat", "documents", "tasks", "signoffs", "handoffs", "policy",
                                      "reminders"] | None = None) -> dict:
        return kit(qid).call("search_records", {"query": query, "table": table})

    @server.tool(description="Read one record by id (only if visible to the asker at the question time).")
    def get_record(qid: str, id: str) -> dict:
        return kit(qid).call("get_record", {"id": id})

    @server.tool(description="Records that look decisive but would mislead.")
    def list_tempting_mistakes(qid: str) -> dict:
        return kit(qid).call("list_tempting_mistakes", {})

    @server.tool(description="Prepare (never send) the reminder and the capacity-only supplier draft.")
    def prepare_next_step(qid: str) -> dict:
        return kit(qid).call("prepare_next_step", {})

    def step_tool(name: str, desc: str):
        def fn(qid: str) -> dict:
            return kit(qid).call(name, {})
        fn.__name__ = name
        server.tool(name=name, description=desc)(fn)

    for name, (_, desc) in STEP_TOOLS.items():
        step_tool(name, desc)
    return server


def main(folder: str) -> None:
    build(folder).run("stdio")
