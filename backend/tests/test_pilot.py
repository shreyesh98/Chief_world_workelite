"""Pilot case x29e267e6f08b (4:12 pm) plus the live test: clock stops, duplicates, privacy, access."""
from pathlib import Path

import pytest
from chief import drafts
from chief.core import answer
from chief.engines.price import round_half_away
from chief.loader import load

PILOT = Path(__file__).resolve().parents[2] / "data" / "1000" / "renewal"
Q412 = "x29e267e6f08b"


@pytest.fixture(scope="module")
def data():
    return load(PILOT)


@pytest.fixture(scope="module")
def client(api_as):
    return api_as(Q412)  # logged in as the Leena Das who asked it


def q(data, qid):
    return next(x for x in data.questions if x["id"] == qid)


def test_agreement_picks_signed_contract_and_latest_rider(data):
    a = answer(data, q(data, Q412))["agreement"]
    assert a["source"] == "xe0bab9171b00"
    assert a["riders"] == ["xf193cf1f065f"]  # INR 40,000 signed copy, not the 60k / 75k draft / 2027 rider F
    assert a["desk"] == "pune.nights@copperleaf.example"
    assert (a["original"], a["current"]) == (4_800_000, 5_280_000)


def test_real_increase_is_10_percent_not_8(data):
    p = answer(data, q(data, Q412))["price"]
    assert p["quote"] == "xd45d4a1e193d" and p["letter"] == "x644f190f879f"
    assert (p["annual"], p["increase"], p["bps"], p["year_one"]) == (5_808_000, 528_000, 1000, 5_928_000)


def test_vp_namesake_and_wrong_card_pause_are_ignored(data):
    ap = answer(data, q(data, Q412))["approval"]
    assert ap["vp"] == "x89062471f7b3"  # the policy VP said 'hold'
    assert ap["over_limit"] and not ap["cleared"] and not ap["paused"]


def test_no_valid_hold_reached_the_desk(data):
    f = answer(data, q(data, Q412))
    assert f["followup"] == {"owner": "x3a55a8c76652", "handoff": None, "due": "2026-12-14T15:30+05:30",
                             "state": "overdue", "receipt": None}
    assert f["next"]["action"] == "request_hold" and f["next"]["reminder"] == "keep"


def test_clock_stops(client):
    stops = client.get(f"/api/timeline/{Q412}").json()
    assert [s["clock"] for s in stops] == ["4:12 pm", "4:24 pm", "4:36 pm", "4:43 pm", "4:48 pm", "5:01 pm"]
    assert [s["action"] for s in stops] == ["request_hold", "request_hold", "request_hold", "review_price", "closed", "closed"]
    assert stops[4]["leena_must_act"] is False


def test_replay_twice_gives_one_reminder(client):
    client.post("/api/outbox/reset")
    first = client.post(f"/api/replay/{Q412}").json()
    second = client.post(f"/api/replay/{Q412}").json()
    assert first["outcome"]["duplicate"] is False and second["outcome"]["duplicate"] is True
    assert second["outbox"]["visible_reminders"] == 1 and second["outbox"]["sent"] == 0


def test_reminder_cancelled_once_buses_secured(client):
    client.post("/api/outbox/reset")
    for qid in [Q412, "x954aca84c401", "x708fb3f590a1", "x708fb3f590a1"]:
        state = client.post(f"/api/replay/{qid}").json()["outbox"]
    assert state["visible_reminders"] == 0 and len(state["reminders"]) == 1


def test_supplier_draft_has_no_internal_figures(client):
    b = client.get(f"/api/brief/{Q412}").json()
    body = b["drafts"]["supplier"]["body"]
    assert body.startswith("HOLD PN-N12 / ") and "INR" not in body and "%" not in body
    with pytest.raises(drafts.PrivacyError):
        drafts.check_private("Our limit is 6% so please hold")


def test_viewer_without_grant_sees_nothing(api_as):
    b = api_as("x1c2d4486a21a").get("/api/brief/x1c2d4486a21a").json()  # analyst Kavya asks at 4:12
    assert b["access"]["granted"] is False
    assert all(b["graded"][g] is None for g in ["agreement", "price", "approval", "followup", "next"])
    assert "headline" not in b


def test_rounding_half_away_from_zero():
    assert round_half_away(5, 2) == 3 and round_half_away(-5, 2) == -3
