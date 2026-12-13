"""Step 3 - check what the VP approved.

Latest room policy names the VP and Finance officer and the limits. For the exact chosen quote,
take the latest sign-off by each named officer. Finance must say 'cleared'; the VP must say
'exception' above a limit, otherwise 'approved' or 'exception'. Chat can never approve a price.
Separately, the latest chat by this VP linked to this task is the instruction; one starting
'Pause supplier contact' pauses contact until a later instruction replaces it.
"""
from __future__ import annotations

from ..snapshot import Snapshot
from ..timeutil import inr

STEP = "approval"
PAUSE = "pause supplier contact"


def run(snap: Snapshot, price: dict | None) -> dict | None:
    trace = snap.trace
    policies = snap.table("policy")
    if not policies:
        return None
    policy = policies[-1]
    for older in policies[:-1]:
        trace.reject(STEP, older, "policy", "superseded by a later room policy")
    trace.use(STEP, policy, "policy",
              f"Limits: {policy['max_bps']} bps, year one {inr(policy['year_one_limit'])}")

    vp_id, fin_id = policy["vp"], policy["finance"]
    quote = price["quote"] if price else None
    over = bool(price) and (price["bps"] > policy["max_bps"] or price["year_one"] > policy["year_one_limit"])

    vp_vote = fin_vote = None
    for vote in snap.table("signoffs"):
        if vote["quote"] != quote:
            if vote["by"] in (vp_id, fin_id):
                trace.reject(STEP, vote, "signoffs", f"'{vote['decision']}' was on another quote version ({vote['quote']})")
            continue
        if vote["by"] == vp_id:
            vp_vote = vote
        elif vote["by"] == fin_id:
            fin_vote = vote
        else:
            who = snap.person(vote["by"])
            trace.reject(STEP, vote, "signoffs",
                         f"'{vote['decision']}' by {who['name'] if who else vote['by']} ({vote['by']}), "
                         "who is not the officer named in the current policy")

    fin_ok = fin_vote is not None and fin_vote["decision"] == "cleared"
    vp_ok = vp_vote is not None and (vp_vote["decision"] == "exception" if over
                                     else vp_vote["decision"] in ("approved", "exception"))
    if vp_vote:
        trace.use(STEP, vp_vote, "signoffs", f"VP latest on this quote: {vp_vote['decision']}")
    if fin_vote:
        trace.use(STEP, fin_vote, "signoffs", f"Finance latest on this quote: {fin_vote['decision']}")

    instruction = None
    for msg in snap.table("chat"):
        if msg["writer"] != vp_id:
            if msg["text"].lower().startswith(PAUSE):
                trace.reject(STEP, msg, "chat", "pause written by someone who is not the policy VP")
            continue
        if msg.get("link") != snap.task["id"]:
            if msg["text"].lower().startswith(PAUSE):
                trace.reject(STEP, msg, "chat", "pause is linked to another card, not this task")
            continue
        instruction = msg
    paused = bool(instruction and instruction["text"].lower().startswith(PAUSE))
    if instruction:
        trace.use(STEP, instruction, "chat", f"VP's latest instruction on this task: \"{instruction['text']}\"")

    return {
        "instruction": instruction["id"] if instruction else None,
        "paused": paused,
        "policy": policy["id"],
        "vp": vp_vote["id"] if vp_vote else None,
        "finance": fin_vote["id"] if fin_vote else None,
        "over_limit": over,
        "cleared": bool(fin_ok and vp_ok),
        "_max_bps": policy["max_bps"],
        "_year_one_limit": policy["year_one_limit"],
        "_vp_person": vp_id,
        "_finance_person": fin_id,
        "_vp_decision": vp_vote["decision"] if vp_vote else None,
        "_finance_decision": fin_vote["decision"] if fin_vote else None,
        "_instruction_text": instruction["text"] if instruction else None,
    }
