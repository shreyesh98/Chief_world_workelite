"""Step 1 - find the right agreement.

Start from the signed document named in tasks.source. Read lot, supplier sender, desk and cut-off
from its text. Follow amendments whose parent is this contract; per series keep the latest signed
copy already recorded (at) and in effect (effective) at question time.
original = Fleet per year. current = original + Standby vehicles - Service credit.
Fit-out and deposits are excluded.
"""
from __future__ import annotations

from .. import parsing
from ..snapshot import Snapshot
from ..timeutil import inr, fmt, parse

STEP = "agreement"


def run(snap: Snapshot) -> dict | None:
    trace, t = snap.trace, snap.t
    docs = snap.table("documents")
    source = next((d for d in docs if d["id"] == snap.task["source"]), None)
    if source is None:
        return None
    if source["status"] != "signed":
        trace.reject(STEP, source, "documents", "task source is not a signed agreement")
    terms = parsing.contract_terms(source["text"])
    rows = parsing.lines(source["text"])
    original = parsing.annual(rows, "Fleet")
    trace.use(STEP, source, "documents",
              f"Signed agreement, lot {terms['lot']}, desk {terms['desk']}, cut-off {terms['cutoff']}; "
              f"Fleet {inr(original)} per year")

    # Look-alike agreements in the folder (e.g. an unsigned 'FINAL latest' copy).
    for doc in docs:
        if doc["kind"] == "agreement" and doc["id"] != source["id"]:
            trace.reject(STEP, doc, "documents",
                         f"{doc['status']} agreement not named by the task" +
                         (" (draft)" if doc["status"] != "signed" else ""))

    chosen: dict[str, dict] = {}
    for doc in docs:
        if doc["kind"] != "amendment":
            continue
        if doc.get("parent") != source["id"]:
            trace.reject(STEP, doc, "documents", "rider belongs to another document, not this contract")
            continue
        if doc["status"] != "signed":
            trace.reject(STEP, doc, "documents", f"rider is {doc['status']}, not signed")
            continue
        if doc["_effective"] > t:
            trace.reject(STEP, doc, "documents", f"rider only takes effect {fmt(doc['_effective'])}")
            continue
        series = doc.get("series")
        previous = chosen.get(series)
        if previous is None or doc["_at"] >= previous["_at"]:
            if previous is not None:
                trace.reject(STEP, previous, "documents", f"superseded by later signed copy of rider {series}")
            chosen[series] = doc
        else:
            trace.reject(STEP, doc, "documents", f"older signed copy of rider {series}")

    current = original
    rider_lines = []
    for series, doc in sorted(chosen.items()):
        r = parsing.lines(doc["text"])
        standby = parsing.annual(r, "Standby vehicles")
        credit = parsing.annual(r, "Service credit")
        current += standby - credit
        rider_lines.append({"rider": doc["id"], "series": series, "standby": standby, "credit": credit})
        trace.use(STEP, doc, "documents",
                  f"Rider {series} in effect: standby {inr(standby)}/yr" + (f", credit {inr(credit)}/yr" if credit else ""))

    return {
        "source": source["id"],
        "riders": sorted(d["id"] for d in chosen.values()),
        "lot": terms["lot"],
        "desk": terms["desk"],
        "cutoff": fmt(parse(terms["cutoff"])),
        "original": original,
        "current": current,
        # internal, not graded
        "_sender": terms["sender"],
        "_cutoff": parse(terms["cutoff"]),
        "_buses": terms["buses"],
        "_hold_until": terms["hold_until"],
        "_title": source["title"],
        "_rider_lines": rider_lines,
    }
