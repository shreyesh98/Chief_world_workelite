"""Prepare (never send) the internal reminder and the capacity-only supplier draft.

The supplier draft must not carry internal prices, approvals, notes or limits. A privacy filter
blocks any draft that does; the draft is then withheld rather than shown.
"""
from __future__ import annotations

import re

from .timeutil import inr, clock, fmt

PRIVATE = re.compile(
    r"(INR|₹|\brs\.?\b|\d+(\.\d+)?\s*%|\bbps\b|basis point|limit|ceiling|budget|approv|exception|"
    r"finance|\bvp\b|sign-?off|cleared|internal|audit)",
    re.IGNORECASE,
)


class PrivacyError(ValueError):
    pass


def check_private(text: str) -> None:
    hit = PRIVATE.search(text)
    if hit:
        raise PrivacyError(f"supplier draft would reveal internal information ('{hit.group(0)}')")


def _first(person: dict | None) -> str:
    return person["name"].split()[0] if person else "there"


def supplier_hold(agreement: dict, sender: dict | None) -> dict:
    lot = agreement["lot"]
    until = agreement.get("_hold_until")
    buses = agreement.get("_buses")
    body = (
        f"HOLD {lot} / Monday night shift\n"
        f"Under schedule {lot}, please keep the {buses} buses available"
        + (f" until {until}" if until else "")
        + ".\nThis request reserves capacity only. It does not accept any revised terms; "
        "those will follow separately.\n"
        + (f"{sender['name']}\nTamarind Works" if sender else "Tamarind Works")
    )
    check_private(body)
    return {
        "kind": "supplier_hold",
        "from": sender["email"] if sender else None,
        "to": agreement["desk"],
        "subject": f"HOLD {lot} - night shift capacity",
        "body": body,
        "status": "draft - simulated, not sent",
    }


def internal_reminder(action: str, nxt: dict, agreement: dict, followup: dict, owner: dict | None,
                      lead: dict | None, price: dict | None, approval: dict | None, t) -> dict | None:
    lot, desk, cutoff = agreement["lot"], agreement["desk"], agreement["_cutoff"]
    who = _first(owner)
    due = clock(followup["_due"])
    if action == "request_hold":
        body = (f"{who}, no valid HOLD for {lot} has reached {desk} yet. Your promise was {due}; "
                f"the supplier releases the buses at {clock(cutoff)}. Please send the capacity-only draft "
                f"from your own address before {clock(cutoff)}. It must not agree any price.")
    elif action == "review_price":
        body = (f"{who}, Finance and the VP have both signed quote {price['quote']} "
                f"({inr(price['annual'])}/yr, +{price['bps'] / 100:.2f}%). This is ready for human review. "
                f"The bus reservation is still open: a HOLD for {lot} must still reach {desk} before {clock(cutoff)}.")
    elif action == "pause_contact":
        body = (f"{who}, the VP has paused supplier contact on this task (\"{approval['_instruction_text']}\"). "
                f"Resolve the pause internally before contacting the supplier. The window closes at {clock(cutoff)}.")
    elif action == "escalate":
        body = (f"No valid HOLD for {lot} reached {desk} before {clock(cutoff)}. The temporary reservation window "
                f"has been missed. Do not tell the plant the buses are secured; escalate for alternative transport.")
    else:
        return None
    to = owner if action != "escalate" else (lead or owner)
    return {
        "kind": "internal_reminder",
        "to": to["email"] if to else None,
        "to_name": to["name"] if to else None,
        "ring": nxt["ring"],
        "surface_now": bool(nxt.get("_ring_passed")),
        "operation": nxt["reminder"],
        "body": body,
        "status": "proposal - simulated, not sent",
    }
