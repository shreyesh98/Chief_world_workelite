"""Load one company size into memory and index it by (org, room).

The input folder is never written to. `checks.jsonl` is never opened.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .timeutil import parse

ROOM_TABLES = ["access", "chat", "documents", "handoffs", "mail", "policy", "reminders", "signoffs", "tasks"]
TIME_FIELDS = ("at", "effective", "access_ends", "due")


def read_jsonl(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _stamp(record: dict) -> dict:
    """Attach parsed datetimes under '_<field>' so raw values stay untouched."""
    for name in TIME_FIELDS:
        if name in record:
            record["_" + name] = parse(record[name])
    return record


@dataclass
class Dataset:
    folder: Path
    # (org, room) -> table -> records sorted by time
    rooms: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(list)))
    # (org, task id) -> task record
    tasks: dict = field(default_factory=dict)
    # (org, staff id) -> staff, (org, email) -> staff
    staff: dict = field(default_factory=dict)
    staff_by_email: dict = field(default_factory=dict)
    questions: list = field(default_factory=list)

    def room(self, org: str, room: str) -> dict:
        return self.rooms.get((org, room), {})

    def person(self, org: str, staff_id: str | None) -> dict | None:
        return self.staff.get((org, staff_id)) if staff_id else None

    def person_by_email(self, org: str, email: str | None) -> dict | None:
        return self.staff_by_email.get((org, email)) if email else None


def load(folder: str | Path) -> Dataset:
    folder = Path(folder)
    data = Dataset(folder=folder)
    for table in ROOM_TABLES:
        path = folder / f"{table}.jsonl"
        if not path.exists():
            continue
        for record in read_jsonl(path):
            _stamp(record)
            data.rooms[(record["org"], record["room"])][table].append(record)
            if table == "tasks":
                data.tasks[(record["org"], record["id"])] = record
    for tables in data.rooms.values():
        for records in tables.values():
            records.sort(key=lambda r: r["_at"])
    for person in read_jsonl(folder / "staff.jsonl"):
        data.staff[(person["org"], person["id"])] = person
        data.staff_by_email[(person["org"], person["email"])] = person
    data.questions = [_stamp(q) for q in read_jsonl(folder / "questions.jsonl")]
    return data
