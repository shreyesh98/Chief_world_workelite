"""Fault tolerance, query rewrite and the MCP tool server."""
import os
from pathlib import Path

import pytest

from chief.agent import llm
from chief.agent import resilience as rz
from chief.agent.rewrite import rules

DATA = Path(__file__).resolve().parents[2] / "data" / "1000" / "renewal"


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    rz._breakers.clear()
    monkeypatch.setattr(rz.time, "sleep", lambda s: None)  # no real waiting in tests


def test_transient_errors_are_retried():
    seen = []

    def flaky():
        seen.append(1)
        if len(seen) < 3:
            raise RuntimeError("503 UNAVAILABLE")
        return "ok"
    assert rz.call("t", flaky) == ("ok", 3)


def test_permanent_errors_are_not_retried():
    seen = []

    def bad():
        seen.append(1)
        raise ValueError("400 INVALID_ARGUMENT")
    with pytest.raises(ValueError):
        rz.call("t", bad)
    assert len(seen) == 1


def test_breaker_opens_and_fails_fast():
    def down():
        raise RuntimeError("503 UNAVAILABLE")
    for _ in range(4):
        with pytest.raises(RuntimeError):
            rz.call("svc", down, attempts=1)
    assert rz.breaker("svc").state() == "open"
    with pytest.raises(rz.Unavailable):
        rz.call("svc", lambda: "never called")


def test_spent_deadline_stops_calls():
    d = rz.Deadline(0)
    with pytest.raises(rz.Unavailable):
        rz.call("t", lambda: "x", deadline=d)


def test_model_fallback_chain(monkeypatch):
    class Models:
        def generate_content(self, model, **_):
            if model == "gemini-3.5-flash":
                raise RuntimeError("503 overloaded")
            return f"answer from {model}"

    class Client:
        models = Models()
    monkeypatch.setattr(llm, "client", lambda: Client())
    resp, used, notes = llm.generate("gemini-3.5-flash", "hi", None)
    assert used == "gemini-2.5-flash" and resp == "answer from gemini-2.5-flash"
    assert any("fallback" in n for n in notes)


@pytest.mark.parametrize("text,step", [
    ("Did we actually reserve the buses?", "followup"),
    ("Is 8% the full increase?", "price"),
    ("What did the VP approve?", "approval"),
    ("Which Kavya should we trust?", "agreement"),
    ("Who needs to do what before five?", "next"),
])
def test_rules_route_to_the_right_step(text, step):
    assert step in rules(text)["intents"]


def test_rules_detect_an_action_request():
    r = rules("Please prepare the reminder and a draft")
    assert r["wants_action"] and "next" in r["intents"]
    assert "HOLD" in rules("Are the buses booked?")["search_query"]  # query expansion


def test_mcp_server_round_trip(monkeypatch):
    from chief.agent.mcp_client import MCPBridge
    monkeypatch.setenv("CHIEF_KEY_NAME", "NO_SUCH_KEY")  # server runs offline: lexical search only
    bridge = MCPBridge(DATA)
    try:
        assert bridge.up, bridge.error
        assert {"search_records", "check_price", "prepare_next_step"} <= set(bridge.tools())
        price = bridge.call("check_price", {"qid": "x29e267e6f08b"})
        assert price["answer"]["bps"] == 1000
        hits = bridge.call("search_records", {"qid": "x29e267e6f08b", "query": "HOLD booking desk"})
        assert hits["results"] and hits["mode"] == "lexical"
        with pytest.raises(Exception):  # no grant -> the server refuses
            bridge.call("check_price", {"qid": "x1c2d4486a21a"})
    finally:
        bridge.close()
