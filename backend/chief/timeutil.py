"""Time handling. Every record time is parsed with its offset; output is India time to the minute."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def parse(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value)


def fmt(value: datetime | None) -> str | None:
    """2026-12-14T13:45+05:30"""
    if value is None:
        return None
    return value.astimezone(IST).strftime("%Y-%m-%dT%H:%M+05:30")


def clock(value: datetime | None) -> str:
    """Human label, e.g. 4:12 pm."""
    if value is None:
        return "-"
    local = value.astimezone(IST)
    hour = local.hour % 12 or 12
    return f"{hour}:{local.minute:02d} {'am' if local.hour < 12 else 'pm'}"


def inr(amount: int) -> str:
    """INR 5,28,000 (Indian digit grouping)."""
    sign = "-" if amount < 0 else ""
    digits = str(abs(int(amount)))
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    return f"{sign}INR {digits}"
