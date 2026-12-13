"""Turn one answer into what Leena reads: verdict, evidence, tempting mistakes, drafts, changes."""
from __future__ import annotations

import re

from . import drafts
from .core import GROUPS, public, solve
from .loader import Dataset
from .timeutil import inr, clock, fmt

STEP_TITLES = {
    "agreement": "1 · Find the right agreement",
    "price": "2 · Show the real increase",
    "approval": "3 · Check what the VP approved",
    "followup": "4 · Find out what \"done\" meant",
    "next": "5 · Decide what happens next",
}
ACTION_TEXT = {
    "closed": "Temporary reservation is complete. Price remains a separate decision.",
    "escalate": "The window was missed. Flag it internally; do not claim the buses are secured.",
    "pause_contact": "The VP has paused supplier contact. The owner must resolve the pause internally.",
    "review_price": "Both approvals are in. Show the approved figures for human review; the reservation is still open.",
    "request_hold": "Send a capacity-only HOLD to the booking desk now; keep the price decision separate.",
}
LABELS = {
    ("followup", "owner"): "Responsible person",
    ("followup", "state"): "Follow-up state",
    ("followup", "receipt"): "Delivery receipt",
    ("followup", "handoff"): "Accepted handoff",
    ("price", "quote"): "Valid quote",
    ("price", "bps"): "Real increase (bps)",
    ("price", "annual"): "Annual cost of offer",
    ("approval", "cleared"): "Price cleared",
    ("approval", "paused"): "Supplier contact paused",
    ("approval", "vp"): "VP sign-off",
    ("approval", "finance"): "Finance sign-off",
    ("approval", "over_limit"): "Over limit",
    ("next", "action"): "Next action",
    ("next", "reminder"): "Reminder operation",
    ("agreement", "riders"): "Riders in effect",
    ("agreement", "current"): "Current annual charge",
}


def _person(snap, staff_id):
    p = snap.person(staff_id) if snap else None
    return {"id": staff_id, "name": p["name"], "role": p["role"], "email": p["email"]} if p else {"id": staff_id}


def _lead(snap):
    viewer = snap.person(snap.question["viewer"])
    return viewer if viewer and viewer.get("role") == "lead" else None


def _tempting(snap, full) -> list[dict]:
    """Evidence that looks decisive but would mislead Leena."""
    items = []
    price, ag = full["price"], full["agreement"]
    if price:
        letter = next((m for m in snap.table("mail") if m["id"] == price["letter"]), None)
        claim = re.search(r"increase is (-?[\d.]+)%", letter["body"]) if letter else None
        if claim:
            items.append({
                "id": letter["id"], "table": "mail",
                "looks_like": f"Supplier says the increase is {claim.group(1)}%",
                "reality": (f"That compares fleet hire only. With the mandatory dispatch desk against today's charge "
                            f"(base fleet + signed Rider B), the real recurring increase is {inr(price['increase'])} "
                            f"a year = {price['bps'] / 100:.2f}%, plus {inr(price['year_one'] - price['annual'])} "
                            f"mobilisation once in year one."),
            })
    for msg in snap.table("chat"):
        if msg["text"].lower().startswith("done") and msg.get("link") != snap.task["id"]:
            who = snap.person(msg["writer"])
            items.append({
                "id": msg["id"], "table": "chat",
                "looks_like": f"{who['name'] if who else 'Someone'} wrote \"{msg['text']}\"",
                "reality": "That 'Done' is about the cost-comparison card, not the bus reservation. It proves nothing was sent to the desk.",
            })
            break
    for r in snap.trace.rejected:
        if r["step"] == "followup" and r["table"] == "mail":
            items.append({"id": r["id"], "table": "mail", "looks_like": "A HOLD-style email was sent",
                          "reality": f"It does not count: {r['reason']}."})
            break
    for r in snap.trace.rejected:
        if r["step"] == "approval" and "not the officer" in r["reason"]:
            items.append({"id": r["id"], "table": "signoffs", "looks_like": "The VP signed an exception",
                          "reality": f"It does not count: {r['reason']}."})
            break
    return items


def brief(data: Dataset, question: dict) -> dict:
    full, snap, denied = solve(data, question)
    graded = {g: public(full[g]) for g in GROUPS}
    viewer = data.person(question["org"], question["viewer"])
    base = {
        "question": {"id": question["id"], "org": question["org"], "at": question["at"], "clock": clock(question["_at"]),
                     "text": question["text"], "task": question["task"],
                     "viewer": {"id": question["viewer"], "name": viewer["name"] if viewer else None,
                                "role": viewer["role"] if viewer else None}},
        "graded": dict(graded, q=question["id"]),
    }
    if snap is None:
        return dict(base, access={"granted": False, "reason": denied})

    ag, pr, ap, fu, nx = (full[g] for g in GROUPS)
    t = snap.t
    owner = snap.person(fu["owner"])
    lead = _lead(snap)
    minutes_left = int((ag["_cutoff"] - t).total_seconds() // 60)

    # Verdict for the buses, separate from the price.
    if fu["receipt"]:
        buses = {"status": "reserved",
                 "text": f"Yes. A valid HOLD reached {ag['desk']} at {clock(fu['_receipt_at'])} "
                         f"({'on time' if fu['state'] == 'kept' else 'after the promised time, but before the cut-off'}). "
                         f"The {ag['_buses']} buses are held until {ag['_hold_until']}."}
    elif fu["state"] == "expired":
        buses = {"status": "expired",
                 "text": f"No. No valid HOLD reached {ag['desk']} before {clock(ag['_cutoff'])}. The window is gone."}
    else:
        buses = {"status": "not_reserved",
                 "text": f"Not yet. No valid HOLD has reached {ag['desk']}. {minutes_left} minutes left until "
                         f"{clock(ag['_cutoff'])}."}
    if pr:
        price_text = (f"Real increase {inr(pr['increase'])}/yr ({pr['bps'] / 100:.2f}%), year one {inr(pr['year_one'])}. "
                      f"{'Over' if ap and ap['over_limit'] else 'Within'} the policy limit; "
                      f"{'cleared by Finance and the VP' if ap and ap['cleared'] else 'not cleared'}.")
    else:
        price_text = "No valid supplier quote is on record."

    # Drafts (never sent).
    reminder = drafts.internal_reminder(nx["action"], nx, ag, fu, owner, lead, pr, ap, t)
    supplier = None
    privacy = None
    if nx["action"] in ("request_hold", "review_price"):
        try:
            supplier = drafts.supplier_hold(ag, owner)
        except drafts.PrivacyError as err:
            privacy = str(err)

    steps = []
    for g in GROUPS:
        steps.append({
            "key": g, "title": STEP_TITLES[g], "values": graded[g],
            "evidence": [e for e in snap.trace.used if e["step"] == g],
            "rejected": [r for r in snap.trace.rejected if r["step"] == g],
        })

    breakdown = pr["_breakdown"] if pr else None
    price_table = None
    if pr:
        price_table = {
            "original": ag["original"], "current": ag["current"], "offer_annual": pr["annual"],
            "increase": pr["increase"], "percent": round(pr["bps"] / 100, 2), "year_one": pr["year_one"],
            "rider_lines": ag["_rider_lines"], "recurring": breakdown["recurring"], "one_time": breakdown["one_time"],
            "limit_bps": ap["_max_bps"] if ap else None, "year_one_limit": ap["_year_one_limit"] if ap else None,
        }

    return dict(
        base,
        access={"granted": True},
        headline={"buses": buses, "price": {"text": price_text}, "action": nx["action"],
                  "action_text": ACTION_TEXT[nx["action"]], "minutes_left": max(minutes_left, 0),
                  "cutoff": fmt(ag["_cutoff"])},
        responsible={**_person(snap, fu["owner"]),
                     "why": ("accepted handoff " + fu["handoff"]) if fu["handoff"] else "task owner; no accepted handoff",
                     "lead": _person(snap, lead["id"]) if lead else None},
        agreement={"title": ag["_title"], "lot": ag["lot"], "desk": ag["desk"], "buses": ag["_buses"],
                   "hold_until": ag["_hold_until"], "sender": ag["_sender"]},
        price_table=price_table,
        approval_detail={"vp_decision": ap["_vp_decision"] if ap else None,
                         "finance_decision": ap["_finance_decision"] if ap else None,
                         "vp_person": _person(snap, ap["_vp_person"]) if ap else None,
                         "finance_person": _person(snap, ap["_finance_person"]) if ap else None,
                         "instruction": ap["_instruction_text"] if ap else None},
        steps=steps,
        tempting=_tempting(snap, full),
        drafts={"internal_reminder": reminder, "supplier": supplier, "privacy_block": privacy},
    )


def changes(prev: dict | None, cur: dict) -> list[dict]:
    """What changed between two graded rows (the clock stops)."""
    if prev is None:
        return []
    out = []
    for (group, field_), label in LABELS.items():
        a = (prev.get(group) or {}).get(field_)
        b = (cur.get(group) or {}).get(field_)
        if a != b:
            out.append({"group": group, "field": field_, "label": label, "from": a, "to": b})
    return out


def explain(data: Dataset, question_id: str) -> str:
    q = next((x for x in data.questions if x["id"] == question_id), None)
    if q is None:
        return f"Unknown question {question_id}"
    b = brief(data, q)
    lines = [f"Question {q['id']} at {b['question']['clock']} - {b['question']['viewer']['name']}: {q['text']}"]
    if not b["access"]["granted"]:
        return "\n".join(lines + [f"No answer: {b['access']['reason']}. All five groups are null."])
    h = b["headline"]
    lines += ["", f"BUSES  {h['buses']['text']}", f"PRICE  {h['price']['text']}",
              f"NEXT   {h['action']}: {h['action_text']}",
              f"OWNER  {b['responsible'].get('name')} ({b['responsible'].get('role')}) - {b['responsible']['why']}"]
    for s in b["steps"]:
        lines += ["", s["title"]]
        lines += [f"  + {e['id']} [{e['table']}] {e['claim']}" for e in s["evidence"]]
        lines += [f"  - {r['id']} [{r['table']}] rejected: {r['reason']}" for r in s["rejected"]]
    lines += ["", "Tempting mistakes"]
    lines += [f"  ! {t['looks_like']} ({t['id']}) -> {t['reality']}" for t in b["tempting"]]
    d = b["drafts"]
    if d["internal_reminder"]:
        r = d["internal_reminder"]
        lines += ["", f"Internal reminder ({r['operation']}, ring {r['ring']}) to {r['to_name']} - NOT SENT", "  " + r["body"]]
    if d["supplier"]:
        s = d["supplier"]
        lines += ["", f"Supplier draft to {s['to']} - NOT SENT", *["  " + x for x in s["body"].splitlines()]]
    return "\n".join(lines)
