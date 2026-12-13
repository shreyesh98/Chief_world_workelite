"""Langfuse tracing, checked offline: spans go to an in-memory exporter instead of a Langfuse server."""
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from chief.agent import observability as O

from test_agent import PILOT, call, chief, say, script  # noqa: F401 - fixture reuse


def test_one_trace_with_typed_observations(chief, monkeypatch):
    from langfuse import Langfuse
    exp = InMemorySpanExporter()
    client = Langfuse(public_key="pk-lf-test", secret_key="sk-lf-test", base_url="http://127.0.0.1:9", span_exporter=exp)
    monkeypatch.setattr(O.tracer, "client", client)
    c, mp = chief
    script(mp, call("check_price"),
           say("No. The real yearly increase is INR 5,28,000 (10.00%) of today's charge [x644f190f879f]."))
    c.ask(PILOT, "Explain why 8% is not the full increase", [], "auto")
    client.flush()
    spans = exp.get_finished_spans()
    assert len({s.context.trace_id for s in spans}) == 1
    types = {s.name: s.attributes.get("langfuse.observation.type") for s in spans}
    assert types["chief-chat"] == "agent" and types["access-gate"] == "guardrail"
    assert types["hybrid-search"] == "retriever" and types["check_price"] == "tool"
    assert types["answer-big"] == "generation" and types["verify"] == "evaluator"
    assert all(s.attributes.get("session.id") for s in spans)  # session/user reach every child


def test_tracing_off_without_keys():
    assert O._Null().start_observation(name="x").update(output=1).end() is not None
