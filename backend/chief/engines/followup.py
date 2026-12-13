"""Step 4 - find out what "done" meant.

The task owner stays responsible until an accepted handoff (latest accepted at question time).
A reservation counts only when a message was DELIVERED from the then-owner or the procurement
lead to the agreement's desk, from task creation until strictly before the cut-off, with a body
starting 'HOLD <exact lot> / '. First qualifying delivery = receipt.
"""
from __future__ import annotations

from ..snapshot import Snapshot
from ..timeutil import fmt

STEP = "followup"


def owner_at(snap: Snapshot, when) -> tuple[str, dict | None]:
    owner, handoff = snap.task["owner"], None
    for h in snap.table("handoffs"):
        if h["task"] == snap.task["id"] and h["status"] == "accepted" and h["_at"] <= when:
            owner, handoff = h["to"], h
    return owner, handoff


def _lead_ids(snap: Snapshot) -> set:
    """The procurement lead(s): staff with role 'lead' who hold access in this room."""
    ids = set()
    for a in snap.table("access"):
        p = snap.person(a["viewer"])
        if p and p.get("role") == "lead":
            ids.add(p["id"])
    return ids


def run(snap: Snapshot, agreement: dict) -> dict:
    trace, t, task = snap.trace, snap.t, snap.task
    owner, handoff = owner_at(snap, t)
    for h in snap.table("handoffs"):
        if h["task"] == task["id"] and h["status"] != "accepted":
            who = snap.person(h["to"])
            trace.reject(STEP, h, "handoffs",
                         f"handoff to {who['name'] if who else h['to']} is only {h['status']}; a proposal changes nothing")
    if handoff:
        new = snap.person(handoff["to"])
        trace.use(STEP, handoff, "handoffs",
                  f"Accepted handoff makes {new['name'] if new else handoff['to']} the owner")

    leads = _lead_ids(snap)
    lot, desk, cutoff = agreement["lot"], agreement["desk"], agreement["_cutoff"]
    prefix = f"HOLD {lot} / "
    receipt = None
    for mail in snap.table("mail"):
        sender = snap.person_by_email(mail["sender"])
        if sender is None:
            continue  # inbound mail from outside the company
        if mail["_at"] < task["_at"]:
            continue
        why = None
        then_owner, _ = owner_at(snap, mail["_at"])
        if mail["delivery"] != "delivered":
            why = f"{mail['delivery']} - a draft or delivery failure has no effect"
        elif mail["to"] != desk:
            why = f"sent to {mail['to']}, not the booking desk {desk}"
        elif not mail["body"].startswith(prefix):
            first = mail["body"].splitlines()[0] if mail["body"] else ""
            why = f"body starts '{first}', not '{prefix.strip()}'"
        elif sender["id"] != then_owner and sender["id"] not in leads:
            why = f"sent by {sender['name']} ({sender['role']}), who is neither the then-owner nor the lead"
        elif mail["_at"] >= cutoff:
            why = "delivered at or after the supplier cut-off"
        if why:
            if mail["to"] == desk or mail["body"].startswith("HOLD") or mail["to"].split("@")[-1] == desk.split("@")[-1]:
                trace.reject(STEP, mail, "mail", why)
            continue
        receipt = mail
        break

    due = task["_due"]
    if receipt is not None:
        state = "kept" if receipt["_at"] <= due else "late"
        trace.use(STEP, receipt, "mail", f"HOLD delivered to {desk} at {receipt['at']}")
    elif t >= cutoff:
        state = "expired"
    elif t > due:
        state = "overdue"
    else:
        state = "open"
    who = snap.person(owner)
    trace.use(STEP, task, "tasks",
              f"Promise: HOLD request by {fmt(due)}; responsible now: {who['name'] if who else owner}")

    return {
        "owner": owner,
        "handoff": handoff["id"] if handoff else None,
        "due": fmt(due),
        "state": state,
        "receipt": receipt["id"] if receipt else None,
        "_due": due,
        "_receipt_at": receipt["_at"] if receipt else None,
    }
