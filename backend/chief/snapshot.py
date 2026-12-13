"""Access gate and the as-of snapshot every engine reads.

Rules (GUIDE.md, "Who can ask?" and "Time matters"):
- trust the question's org and viewer; find the task inside that org to get its room;
- the latest access entry for this viewer in that room at question time must be a grant;
- every record used afterwards belongs to the same org and room and has at <= question time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .loader import Dataset


@dataclass
class Trace:
    """Evidence the answer relies on, and records rejected on the way (the 'tempting mistakes')."""

    used: list = field(default_factory=list)
    rejected: list = field(default_factory=list)

    def use(self, step: str, record: dict | None, table: str, claim: str):
        if record is not None:
            self.used.append({"step": step, "id": record["id"], "table": table, "claim": claim})

    def reject(self, step: str, record: dict, table: str, reason: str):
        self.rejected.append({"step": step, "id": record["id"], "table": table, "reason": reason})


@dataclass
class Snapshot:
    data: Dataset
    question: dict
    org: str
    t: datetime
    task: dict
    room: str
    tables: dict
    access: dict
    trace: Trace = field(default_factory=Trace)

    def table(self, name: str) -> list:
        return self.tables.get(name, [])

    def person(self, staff_id):
        return self.data.person(self.org, staff_id)

    def person_by_email(self, email):
        return self.data.person_by_email(self.org, email)


def open_snapshot(data: Dataset, question: dict) -> tuple[Snapshot | None, str]:
    """Return (snapshot, '') when the viewer may see the task, else (None, reason)."""
    org, t = question["org"], question["_at"]
    task = data.tasks.get((org, question["task"]))
    if task is None:
        return None, "task not found in this organisation"
    room = task["room"]
    room_tables = data.room(org, room)

    grants = [a for a in room_tables.get("access", []) if a["viewer"] == question["viewer"] and a["_at"] <= t]
    latest = grants[-1] if grants else None
    if latest is None or latest["state"] != "grant":
        return None, "no current access grant for this viewer in the task's room"

    # Everything visible at question time, inclusive. Records are pre-sorted by time.
    tables = {name: [r for r in records if r["_at"] <= t] for name, records in room_tables.items()}
    snap = Snapshot(data=data, question=question, org=org, t=t, task=task, room=room, tables=tables, access=latest)
    if task["_at"] > t:
        return None, "task did not exist yet"
    return snap, ""
