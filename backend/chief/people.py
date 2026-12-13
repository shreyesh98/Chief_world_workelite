"""Who belongs to each renewal case, and what each of them may see — read only from the data folder.

The people of a case come from the records of the task's room:
  buyer   = tasks.owner            (Arjun Mehta: owns the follow-up task)
  vp      = policy.vp              (Vikram Shah: approves price exceptions)
  finance = policy.finance         (Neha Iyer: reviews the cost)
  backup  = handoffs.to            (Nisha Paul: may take over the task)
  lead / analyst = questions.viewer and access.viewer (Leena Das asks; Kavya Rao, internal analyst)
What they may see = the dataset's rule: their own questions, and only while their latest access row in the
task's room is a grant. Nobody else's questions are ever shown to them.
"""
from __future__ import annotations

import json
from pathlib import Path


def _rows(folder, name):
    p = Path(folder) / f"{name}.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []


def case_people(folder, task_id: str | None = None) -> list[dict]:
    staff = {s["id"]: s for s in _rows(folder, "staff")}
    tasks = {t["id"]: t for t in _rows(folder, "tasks")}
    questions, access = _rows(folder, "questions"), _rows(folder, "access")
    roots = [task_id] if task_id else sorted({q["task"] for q in questions})
    out, seen = [], set()
    for tid in roots:
        t = tasks.get(tid)
        if not t:
            continue
        room = t["room"]
        ids = {t.get("owner")}
        ids |= {p[k] for p in _rows(folder, "policy") if p["room"] == room for k in ("vp", "finance")}
        ids |= {h["to"] for h in _rows(folder, "handoffs") if h["room"] == room}
        ids |= {q["viewer"] for q in questions if q["task"] == tid}
        ids |= {a["viewer"] for a in access if a["room"] == room}
        for pid in sorted(i for i in ids if i in staff):
            if pid in seen:
                continue
            seen.add(pid)
            mine = [q for q in questions if q["viewer"] == pid]
            rows = sorted((a for a in access if a["room"] == room and a["viewer"] == pid), key=lambda a: a["at"])
            if not mine:
                sees = "no questions of their own: sees nothing"
            elif not rows:
                sees = f"{len(mine)} questions, no access row: every answer withheld"
            else:
                sees = f"{len(mine)} questions, access {' -> '.join(a['state'] for a in rows)}"
            out.append({**{k: staff[pid][k] for k in ("id", "name", "email", "role")}, "task": tid, "sees": sees})
    order = ["lead", "buyer", "vp", "finance", "analyst", "backup"]
    return sorted(out, key=lambda p: (p["task"], order.index(p["role"]) if p["role"] in order else 9))
