"""Workspace views for the suite UI: the room's apps as of question time, 'Start my day', and
checking Chief's own work after an approved (simulated) action.

Everything goes through the same access gate and as-of snapshot as the engines, so a viewer only
ever sees records from the task's room, in their org, with at <= question time.
"""
from __future__ import annotations

from . import drafts
from .loader import Dataset
from .report import brief
from .snapshot import open_snapshot
from .timeutil import clock

HIDDEN = {"org", "room"}


def _clean(record: dict) -> dict:
    return {k: v for k, v in record.items() if not k.startswith("_") and k not in HIDDEN}


def _name(snap, staff_id):
    p = snap.person(staff_id) if staff_id else None
    return p["name"] if p else None


def _email_name(snap, email):
    p = snap.person_by_email(email)
    return p["name"] if p else None


def workspace(data: Dataset, question: dict, b: dict | None = None) -> dict:
    """The room's records grouped by app, marked with how Chief used them."""
    snap, denied = open_snapshot(data, question)
    if snap is None:
        return {"granted": False, "reason": denied}
    b = b or brief(data, question)
    used = {e["id"]: e["claim"] for s in b["steps"] for e in s["evidence"]}
    rejected = {r["id"]: r["reason"] for s in b["steps"] for r in s["rejected"]}
    tempting = {t["id"]: t["reality"] for t in b.get("tempting", [])}

    def mark(rec: dict) -> dict:
        out = _clean(rec)
        out["clock"] = clock(rec["_at"])
        if rec["id"] in used:
            out["chief"] = {"kind": "used", "note": used[rec["id"]]}
        elif rec["id"] in rejected:
            out["chief"] = {"kind": "rejected", "note": rejected[rec["id"]]}
        elif rec["id"] in tempting:
            out["chief"] = {"kind": "tempting", "note": tempting[rec["id"]]}
        return out

    newest = lambda rows: sorted(rows, key=lambda r: r["_at"], reverse=True)  # noqa: E731
    mail = []
    for m in newest(snap.table("mail")):
        row = mark(m)
        row["sender_name"] = _email_name(snap, m["sender"])
        row["to_name"] = _email_name(snap, m["to"])
        mail.append(row)
    chat = []
    for c in newest(snap.table("chat")):
        row = mark(c)
        row["writer_name"] = _name(snap, c["writer"])
        row["writer_role"] = (snap.person(c["writer"]) or {}).get("role")
        chat.append(row)
    docs = [mark(d) for d in newest(snap.table("documents"))]
    tasks = []
    for t in newest(snap.table("tasks")):
        row = mark(t)
        row["owner_name"] = _name(snap, t.get("owner"))
        row["is_this_task"] = t["id"] == snap.task["id"]
        tasks.append(row)
    approvals = []
    for s in newest(snap.table("signoffs")):
        row = mark(s)
        p = snap.person(s["by"]) or {}
        row["by_name"], row["by_role"] = p.get("name"), p.get("role")
        approvals.append(row)
    for h in newest(snap.table("handoffs")):
        row = mark(h)
        row["kind"] = "handoff"
        row["to_name"] = _name(snap, h["to"])
        approvals.append(row)
    for p in newest(snap.table("policy")):
        row = mark(p)
        row["kind"] = "policy"
        row["vp_name"], row["finance_name"] = _name(snap, p.get("vp")), _name(snap, p.get("finance"))
        approvals.append(row)
    reminders = []
    for r in newest(snap.table("reminders")):
        row = mark(r)
        row["owner_name"] = _name(snap, r.get("owner"))
        reminders.append(row)
    return {"granted": True, "mail": mail, "chat": chat, "docs": docs, "tasks": tasks,
            "approvals": approvals, "reminders": reminders}


def _bucket(b: dict) -> tuple[str, str]:
    """Needs you / slipping / handled, with the reason ('Because ...')."""
    if not b["access"]["granted"]:
        return "hidden", b["access"]["reason"]
    h, fu = b["headline"], b["graded"]["followup"]
    action = h["action"]
    if action == "closed":
        return "handled", h["buses"]["text"]
    if action == "escalate" or fu["state"] in ("overdue", "expired"):
        return "slipping", (f"Follow-up is {fu['state']}. " + h["action_text"])
    return "needs_you", h["action_text"]


def start_my_day(data: Dataset, question: dict, by_id: dict) -> dict:
    """Every renewal case this viewer asks about, read at the current clock (never ahead of it)."""
    viewer, now = question["viewer"], question["_at"]
    cases: dict[str, list] = {}
    for q in by_id.values():
        if q["viewer"] == viewer and q["org"] == question["org"]:
            cases.setdefault(q["task"], []).append(q)
    columns = {"needs_you": [], "slipping": [], "handled": []}
    for task, qs in cases.items():
        past = [q for q in qs if q["_at"] <= now]
        if not past:
            continue  # no question about this case yet at this clock
        q = max(past, key=lambda x: x["_at"])
        b = brief(data, q)
        bucket, because = _bucket(b)
        if bucket == "hidden":
            continue
        columns[bucket].append({
            "qid": q["id"], "task": task, "clock": b["question"]["clock"],
            "title": b["agreement"]["title"], "action": b["headline"]["action"],
            "buses": b["headline"]["buses"]["status"], "minutes_left": b["headline"]["minutes_left"],
            "owner": b["responsible"].get("name"), "because": because,
        })
    return {"viewer": question["viewer"], "clock": clock(now), "columns": columns}


def verify(b: dict, outbox_state: dict) -> list[dict]:
    """Chief re-reads the outbox after an approved action and reports every miss."""
    checks = []
    if not b["access"]["granted"]:
        return [{"ok": True, "text": "No access: nothing was prepared."}]
    task, org = b["question"]["task"], b["question"]["org"]
    nxt = b["graded"]["next"]
    mine = [r for r in outbox_state["reminders"] if r["task"] == task and r["org"] == org]
    open_ = [r for r in mine if r["state"] == "open"]
    checks.append({"ok": outbox_state["sent"] == 0, "text": "Nothing was sent: every action is simulated."})
    checks.append({"ok": len(open_) <= 1, "text": f"{len(open_)} visible reminder for this task (at most one allowed)."})
    if nxt["ring"]:
        ok = len(open_) == 1 and open_[0]["ring"] == nxt["ring"]
        checks.append({"ok": ok, "text": f"Reminder rings at {nxt['ring']} for "
                                         f"{open_[0]['to_name'] if open_ else 'nobody'}."})
    else:
        checks.append({"ok": not open_, "text": "No reminder should be live, and none is."
                       if not open_ else "A reminder is still live but should not be."})
    sup = (b.get("drafts") or {}).get("supplier")
    if sup:
        try:
            drafts.check_private(sup["body"] + " " + sup["subject"])
            checks.append({"ok": True, "text": "Supplier draft carries capacity only: no prices, limits or approvals."})
        except drafts.PrivacyError as err:
            checks.append({"ok": False, "text": str(err)})
        lot = b["agreement"]["lot"]
        checks.append({"ok": sup["body"].startswith(f"HOLD {lot} / "),
                       "text": f"Supplier draft starts with 'HOLD {lot} / ' and goes to {sup['to']}."})
    return checks
