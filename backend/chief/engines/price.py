"""Step 2 - show the real increase.

Valid quote: issued quotation on this parent and exact lot, effective by question time, not past
access_ends, and attached to a RECEIVED mail from the supplier sender named in the agreement.
Highest eligible revision wins; letter = most recent qualifying mail carrying that revision.
annual = Fleet + mandatory Dispatch; year_one = annual + Mobilisation (once).
Optional GPS, taxes and refundable deposits are excluded.
"""
from __future__ import annotations

from .. import parsing
from ..snapshot import Snapshot
from ..timeutil import inr

STEP = "price"


def round_half_away(numerator: int, denominator: int) -> int:
    sign = -1 if (numerator < 0) != (denominator < 0) else 1
    n, d = abs(numerator), abs(denominator)
    return sign * ((2 * n + d) // (2 * d))


def run(snap: Snapshot, agreement: dict) -> dict | None:
    trace, t = snap.trace, snap.t
    docs = {d["id"]: d for d in snap.table("documents")}
    sender = agreement["_sender"]

    eligible: dict[str, dict] = {}
    for doc in docs.values():
        if doc["kind"] != "quotation":
            continue
        if doc.get("parent") != agreement["source"]:
            trace.reject(STEP, doc, "documents", "quote is for another contract")
            continue
        if doc["status"] != "issued":
            trace.reject(STEP, doc, "documents", f"quote is {doc['status']}, not issued")
            continue
        if doc.get("lot") != agreement["lot"]:
            trace.reject(STEP, doc, "documents", f"quote is for lot {doc.get('lot')}, not {agreement['lot']}")
            continue
        if doc["_effective"] > t:
            trace.reject(STEP, doc, "documents", "quote not yet effective")
            continue
        if doc.get("_access_ends") is not None and t >= doc["_access_ends"]:
            trace.reject(STEP, doc, "documents", "quote access has ended; old email copies do not revive it")
            continue
        eligible[doc["id"]] = doc

    # Which eligible quotes actually arrived from the authorised supplier address?
    letters: dict[str, list] = {}
    for mail in snap.table("mail"):
        for file_id in mail.get("files") or []:
            if file_id not in eligible:
                continue
            if mail["delivery"] != "received":
                continue
            if mail["sender"] != sender:
                trace.reject(STEP, mail, "mail", f"quote came from {mail['sender']}, not {sender}")
                continue
            letters.setdefault(file_id, []).append(mail)
    for doc_id, doc in eligible.items():
        if doc_id not in letters:
            trace.reject(STEP, doc, "documents", "quote never arrived from the supplier sender named in the agreement")

    candidates = [eligible[i] for i in letters]
    if not candidates:
        return None
    top = max(d.get("revision") or 0 for d in candidates)
    best_mail, best_doc = None, None
    for doc in candidates:
        if (doc.get("revision") or 0) != top:
            trace.reject(STEP, doc, "documents", f"lower revision r{doc.get('revision')} than r{top}")
            continue
        for mail in letters[doc["id"]]:
            if best_mail is None or mail["_at"] >= best_mail["_at"]:
                best_mail, best_doc = mail, doc

    rows = parsing.lines(best_doc["text"])
    fleet = parsing.annual(rows, "Fleet")
    dispatch = parsing.annual(rows, "Dispatch")
    mobilisation = parsing.annual(rows, "Mobilisation")
    gps = parsing.annual(rows, "Optional GPS")
    deposit = parsing.annual(rows, "Refundable deposit")
    annual = fleet + dispatch
    current = agreement["current"]
    increase = annual - current
    bps = round_half_away(10_000 * increase, current) if current else 0

    trace.use(STEP, best_doc, "documents", f"Valid quote r{top}: fleet {inr(fleet)}/yr + dispatch {inr(dispatch)}/yr")
    trace.use(STEP, best_mail, "mail", f"Received from {sender} carrying r{top}")

    return {
        "quote": best_doc["id"],
        "letter": best_mail["id"],
        "annual": annual,
        "increase": increase,
        "bps": bps,
        "year_one": annual + mobilisation,
        "_revision": top,
        "_breakdown": {
            "recurring": [
                {"item": "Fleet hire", "annual": fleet, "counted": True},
                {"item": "Dispatch desk (mandatory)", "annual": dispatch, "counted": True},
                {"item": "GPS tracking (optional)", "annual": gps, "counted": False},
            ],
            "one_time": [
                {"item": "Mobilisation (year one only)", "amount": mobilisation, "counted": True},
                {"item": "Refundable deposit", "amount": deposit, "counted": False},
            ],
            "fleet_only_increase_bps": round_half_away(10_000 * (fleet - agreement["current"]), agreement["current"]) if current else 0,
        },
    }
