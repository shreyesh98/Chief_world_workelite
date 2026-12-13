"""Step 5 - decide what happens next.

First applicable row wins:
  valid receipt -> closed | no receipt by cut-off -> escalate | VP paused -> pause_contact
  | both valid approvals -> review_price | otherwise -> request_hold
One reminder per task: ledger = latest recorded reminder for the task (any status); only an open
row is live. After a receipt or expiry: ring null, cancel a live reminder, else none. Otherwise the
reminder time is the promise minus 15 minutes: create / keep / replace.
"""
from __future__ import annotations

from datetime import timedelta

from ..snapshot import Snapshot
from ..timeutil import fmt

STEP = "next"
LEAD_TIME = timedelta(minutes=15)


def run(snap: Snapshot, approval: dict | None, followup: dict) -> dict:
    trace = snap.trace
    if followup["receipt"]:
        action = "closed"
    elif followup["state"] == "expired":
        action = "escalate"
    elif approval and approval["paused"]:
        action = "pause_contact"
    elif approval and approval["cleared"]:
        action = "review_price"
    else:
        action = "request_hold"

    rows = [r for r in snap.table("reminders") if r["task"] == snap.task["id"]]
    ledger = rows[-1] if rows else None
    live = ledger if ledger and ledger["status"] == "open" else None
    if ledger:
        trace.use(STEP, ledger, "reminders",
                  f"Reminder ledger: {ledger['status']} reminder at {fmt(ledger['_due'])}")

    if followup["receipt"] or followup["state"] == "expired":
        ring = None
        reminder = "cancel" if live else "none"
    else:
        ring_at = followup["_due"] - LEAD_TIME
        ring = fmt(ring_at)
        if live is None:
            reminder = "create"
        elif live["owner"] == followup["owner"] and live["_due"] == ring_at:
            reminder = "keep"
        else:
            reminder = "replace"

    return {
        "action": action,
        "reminder": reminder,
        "ring": ring,
        "ledger": ledger["id"] if ledger else None,
        "_ring_passed": ring is not None and (followup["_due"] - LEAD_TIME) <= snap.t,
    }
