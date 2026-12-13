"""Workspace views: as-of only, access-gated, ask-first approval that checks its own work."""
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "data" / "1000" / "renewal"
PILOT = "x29e267e6f08b"


def test_workspace_never_shows_future_records(api_as):
    c = api_as(PILOT)
    at = "2026-12-14T16:12+05:30"
    ws = c.get(f"/api/workspace/{PILOT}").json()
    from chief.timeutil import parse
    for app in ("mail", "chat", "docs", "tasks", "approvals", "reminders"):
        assert all(parse(r["at"]) <= parse(at) for r in ws[app])


def test_workspace_hidden_without_access(api_as):
    denied = "x1c2d4486a21a"  # analyst Kavya asks at 4:12 and has no grant
    c = api_as(denied)
    assert c.get(f"/api/workspace/{denied}").json() == {
        "granted": False, "reason": "no current access grant for this viewer in the task's room"}


def test_approve_then_replay_gives_one_reminder_and_all_checks_pass(api_as):
    c = api_as(PILOT)
    c.post("/api/outbox/reset")
    first = c.post(f"/api/approve/{PILOT}").json()
    assert all(ch["ok"] for ch in first["checks"]) and first["outbox"]["sent"] == 0
    second = c.post(f"/api/approve/{PILOT}").json()
    assert second["outcome"]["duplicate"] is True
    assert second["outbox"]["visible_reminders"] == 1


def test_start_my_day_reads_at_current_clock(api_as):
    day = api_as(PILOT).get(f"/api/day/{PILOT}").json()
    pilot = [i for col in day["columns"].values() for i in col if i["task"] == "x79d7179279ab"]
    assert pilot and pilot[0]["qid"] == PILOT and pilot[0]["action"] == "request_hold"
