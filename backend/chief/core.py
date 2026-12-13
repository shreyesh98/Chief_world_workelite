"""Chief: run the gate and the five engines for one question."""
from __future__ import annotations

from .engines import agreement, approval, followup, next_action, price
from .loader import Dataset
from .snapshot import Snapshot, open_snapshot

GROUPS = ["agreement", "price", "approval", "followup", "next"]


def public(group: dict | None) -> dict | None:
    """Strip internal keys (prefixed '_') so only graded fields go to JSONL."""
    if group is None:
        return None
    return {k: v for k, v in group.items() if not k.startswith("_")}


def solve(data: Dataset, question: dict) -> tuple[dict, Snapshot | None, str]:
    """Return (full result incl. internal keys, snapshot, denial reason)."""
    snap, denied = open_snapshot(data, question)
    if snap is None:
        return {g: None for g in GROUPS}, None, denied
    ag = agreement.run(snap)
    pr = price.run(snap, ag) if ag else None
    ap = approval.run(snap, pr)
    fu = followup.run(snap, ag) if ag else None
    nx = next_action.run(snap, ap, fu) if fu else None
    return {"agreement": ag, "price": pr, "approval": ap, "followup": fu, "next": nx}, snap, ""


def answer(data: Dataset, question: dict) -> dict:
    """The JSONL row for the checker: q + five groups, nothing else."""
    full, _, _ = solve(data, question)
    row = {g: public(full[g]) for g in GROUPS}
    row["q"] = question["id"]
    return row
