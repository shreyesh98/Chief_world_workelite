"""Parse contract clauses and priced lines out of document text."""
from __future__ import annotations

import re

LINE = re.compile(r"^\s*(?P<item>[^|]+?)\s*\|\s*INR\s*(?P<amount>[\d,]+)\s*\|\s*(?P<term>\w+)\s*$")
LOT = re.compile(r"Schedule\s+(\S+?)\.(?:\s|$)")
SENDER = re.compile(r"Only offers from\s+(\S+)\s+count")
DESK = re.compile(r"Write to\s+(\S+)\s+before\s+(\S+)\s+to keep\s+(\d+)\s+buses available until\s+(\S+?)\.?\s")


def lines(text: str) -> list[dict]:
    """Every 'Item | INR 1,23,000 | month' row with its annual value."""
    rows = []
    for raw in text.splitlines():
        match = LINE.match(raw)
        if not match:
            continue
        amount = int(match["amount"].replace(",", ""))
        term = match["term"].lower()
        annual = amount * 12 if term == "month" else amount
        rows.append({"item": match["item"].strip(), "amount": amount, "term": term, "annual": annual})
    return rows


def find(rows: list[dict], *names: str) -> dict | None:
    wanted = {n.lower() for n in names}
    for row in rows:
        if row["item"].lower() in wanted:
            return row
    return None


def annual(rows: list[dict], *names: str) -> int:
    row = find(rows, *names)
    return row["annual"] if row else 0


def contract_terms(text: str) -> dict:
    lot = LOT.search(text)
    sender = SENDER.search(text)
    desk = DESK.search(text)
    return {
        "lot": lot.group(1) if lot else None,
        "sender": sender.group(1) if sender else None,
        "desk": desk.group(1) if desk else None,
        "cutoff": desk.group(2) if desk else None,
        "buses": int(desk.group(3)) if desk else None,
        "hold_until": desk.group(4) if desk else None,
    }
