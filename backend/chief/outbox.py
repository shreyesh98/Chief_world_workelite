"""Simulated outbox. Nothing here is ever sent.

Idempotency: an event (question id) is applied once; a replay returns the stored outcome.
There is at most ONE visible reminder per (org, task): create adds it, keep leaves it,
replace rewrites it in place, cancel closes it.
"""
from __future__ import annotations

import hashlib
import json
import threading


class Outbox:
    def __init__(self):
        self._lock = threading.Lock()
        self.events: dict[str, dict] = {}
        self.reminders: dict[tuple, dict] = {}
        self.drafts: dict[str, dict] = {}
        self.log: list[dict] = []

    def reset(self):
        with self._lock:
            self.__init__()

    def apply(self, brief: dict) -> dict:
        qid = brief["question"]["id"]
        with self._lock:
            if qid in self.events:
                outcome = dict(self.events[qid], duplicate=True)
                self.log.append({"event": qid, "result": "duplicate ignored"})
                return outcome
            outcome = {"event": qid, "duplicate": False, "changes": []}
            if brief["access"]["granted"]:
                org = brief["question"]["org"]
                key = (org, brief["question"]["task"])
                nxt = brief["graded"]["next"]
                rem = brief["drafts"]["internal_reminder"]
                op = nxt["reminder"]
                existing = self.reminders.get(key)
                if op == "create" or (op in ("keep", "replace") and existing is None):
                    if rem:
                        self.reminders[key] = dict(rem, task=key[1], version=1, state="open")
                        outcome["changes"].append(f"reminder {'created' if op == 'create' else 'recorded'} for {rem['to_name']} at {rem['ring']}")
                elif op == "replace" and rem:
                    self.reminders[key] = dict(rem, task=key[1], version=existing["version"] + 1, state="open")
                    outcome["changes"].append(f"reminder replaced: now {rem['to_name']} at {rem['ring']}")
                elif op == "keep" and rem:
                    outcome["changes"].append("reminder kept unchanged")
                elif op == "cancel" and existing and existing["state"] == "open":
                    existing["state"] = "cancelled"
                    outcome["changes"].append("reminder cancelled - buses secured or window closed")
                sup = brief["drafts"]["supplier"]
                if sup:
                    digest = hashlib.sha256(json.dumps([key, sup["to"], sup["body"]]).encode()).hexdigest()[:12]
                    if digest not in self.drafts:
                        self.drafts[digest] = dict(sup, task=key[1], id=digest)
                        outcome["changes"].append(f"supplier draft prepared for review ({sup['to']})")
            self.events[qid] = outcome
            self.log.append({"event": qid, "result": "; ".join(outcome["changes"]) or "no change"})
            return outcome

    def state(self) -> dict:
        with self._lock:
            return {
                "reminders": [dict(v, org=k[0]) for k, v in self.reminders.items()],
                "visible_reminders": sum(1 for v in self.reminders.values() if v["state"] == "open"),
                "drafts": list(self.drafts.values()),
                "events_applied": len(self.events),
                "log": list(self.log[-50:]),
                "sent": 0,
            }
