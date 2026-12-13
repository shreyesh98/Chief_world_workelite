"""The LangGraph agent, run with a scripted stand-in for Gemini (no network, no key needed)."""
from pathlib import Path

import pytest
from google.genai import types

from chief.agent import graph as G
from chief.agent import rag
from chief.loader import load
from chief.outbox import Outbox

DATA = Path(__file__).resolve().parents[2] / "data" / "1000" / "renewal"
PILOT = "x29e267e6f08b"


def call(name):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args={}))]))])


def say(text):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part.from_text(text=text)]))])


class FakeModels:
    def __init__(self, script):
        self.script = list(script)

    def generate_content(self, **_):
        return self.script.pop(0)

    def generate_content_stream(self, **_):
        yield self.script.pop(0)


class FakeClient:
    def __init__(self, script):
        self.models = FakeModels(script)


@pytest.fixture
def chief(monkeypatch):
    monkeypatch.setattr(rag, "_embed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    data = load(DATA)
    by_id = {}
    for q in data.questions:
        by_id.setdefault(q["id"], q)
    return G.Chief(data, Outbox(), by_id, use_rewrite_model=False, semantic_cache=False), monkeypatch


def script(monkeypatch, *responses):
    fake = FakeClient(responses)
    monkeypatch.setattr(G.llm, "client", lambda: fake)


def test_denied_viewer_never_reaches_the_model(chief):
    c, mp = chief
    script(mp)  # empty script: any model call would fail
    r = c.ask("x1c2d4486a21a", "Are the buses booked?", [], "gemini-2.5-flash")
    assert r["granted"] is False and "no current access grant" in r["answer"]
    assert [s["node"] for s in r["trace"]] == ["gate"]


def test_tools_then_verified_answer(chief):
    c, mp = chief
    script(mp, call("check_price"),
           say("No. The real yearly increase is INR 5,28,000 (10.00%) over today's INR 52,80,000 [x644f190f879f]."))
    r = c.ask(PILOT, "Is 8% the full increase?", [], "gemini-2.5-flash")
    assert r["verified"]["ok"] is True
    assert [s["node"] for s in r["trace"]] == ["gate", "rewrite", "route", "retrieve", "agent", "tools", "agent", "verify"]


def test_made_up_number_is_caught_and_replaced(chief):
    c, mp = chief
    bad = "The increase is INR 4,00,000 (8%) [x644f190f879f]."
    script(mp, call("check_price"), say(bad), say(bad))
    r = c.ask(PILOT, "Is 8% the full increase?", [], "gemini-2.5-flash")
    assert r["verified"]["fallback"] is True
    assert "INR 5,28,000" in r["answer"]  # the engine's answer, not the model's


def test_false_reservation_claim_is_caught(chief):
    c, mp = chief
    bad = "Yes, the buses have been secured by Arjun [x644f190f879f]."
    script(mp, say(bad), say(bad))
    r = c.ask(PILOT, "Are the buses booked?", [], "gemini-2.5-flash")
    assert r["verified"]["ok"] is False and r["answer"].startswith("Not yet")


def test_pause_for_a_person_then_one_reminder_on_replay(chief):
    c, mp = chief
    ok = "Prepared a reminder for Arjun Mehta and a capacity-only draft; nothing is sent [x79d7179279ab]."
    script(mp, call("prepare_next_step"), say(ok), call("prepare_next_step"), say(ok))
    first = c.ask(PILOT, "Prepare the reminder", [], "gemini-2.5-flash")
    assert first["waiting_for_approval"] and first["proposal"]["reminder"]["to_name"] == "Arjun Mehta"
    done = c.resume(first["thread"], "approve")["result"]
    assert done["recorded"] and all(ch["ok"] for ch in done["checks"]) and done["outbox"]["sent"] == 0
    again = c.ask(PILOT, "Prepare the reminder", [], "gemini-2.5-flash")
    replay = c.resume(again["thread"], "approve")["result"]
    assert replay["outcome"]["duplicate"] is True and replay["outbox"]["visible_reminders"] == 1


def test_reject_records_nothing(chief):
    c, mp = chief
    script(mp, call("prepare_next_step"), say("Prepared; nothing is sent [x79d7179279ab]."))
    r = c.ask(PILOT, "Prepare the reminder", [], "gemini-2.5-flash")
    out = c.resume(r["thread"], "reject")["result"]
    assert out["recorded"] is False and c.outbox.state()["visible_reminders"] == 0


def test_amount_followed_by_comma_is_fine(chief):
    c, mp = chief
    script(mp, call("check_price"),
           say("Today we pay INR 52,80,000, and the offer is INR 58,08,000, up INR 5,28,000 (10.00%) [x644f190f879f]."))
    r = c.ask(PILOT, "Is 8% the full increase?", [], "gemini-2.5-flash")
    assert r["verified"]["ok"] is True, r["verified"]


def test_small_question_routes_to_small_model_without_tools(chief):
    c, mp = chief
    script(mp, say("No. The real yearly increase is INR 5,28,000 (10.00%) of today's charge [x644f190f879f]."))
    r = c.ask(PILOT, "Is 8% the full increase?", [], "auto")
    assert r["tier"] == "small" and r["llm_calls"] == 1 and r["verified"]["ok"]
    assert r["model_used"] == G.route.__globals__["SMALL"]


def test_big_question_routes_to_big_model(chief):
    c, mp = chief
    script(mp, say("No valid HOLD reached the desk, so the buses are not reserved [x644f190f879f]. "
                   "The real increase is INR 5,28,000 (10.00%) [x644f190f879f]."))
    r = c.ask(PILOT, "Explain why the buses and the price are both still open", [], "auto")
    assert r["tier"] == "big"


def test_stream_emits_steps_tokens_and_final(chief):
    c, mp = chief
    script(mp, say("No. The real yearly increase is INR 5,28,000 (10.00%) of today's charge [x644f190f879f]."))
    events = list(c.stream(PILOT, "Is 8% the full increase?", [], "auto"))
    kinds = [e["type"] for e in events]
    assert "step" in kinds and "token" in kinds and kinds[-1] == "final"
    assert kinds.index("token") < kinds.index("final")
    assert events[-1]["result"]["ttft_ms"] is not None


def test_exact_cache_serves_repeat_without_model(chief):
    c, mp = chief
    script(mp, say("No. The real yearly increase is INR 5,28,000 (10.00%) of today's charge [x644f190f879f]."))
    c.ask(PILOT, "Is 8% the full increase?", [], "auto")
    script(mp)  # empty: a model call would fail
    r = c.ask(PILOT, "Is 8% the full increase?", [], "auto")
    assert r["cache"] == "exact" and r["llm_calls"] == 0 and "5,28,000" in r["answer"]
