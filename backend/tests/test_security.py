"""Each person sees only their own data: checked through the real API on a throwaway Postgres database.
Skipped when no local Postgres is reachable."""
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[2] / "data" / "1000" / "renewal"
from conftest import PW
LEENA, PILOT = "leena.das.e46014dc@tamarind.example", "x29e267e6f08b"
VP = "vikram.shah.751fe61d@tamarind.example"          # a VP in the pilot case
ANALYST = "kavya.rao.49b9ada8@tamarind.example"       # internal analyst, access revoked


@pytest.fixture(scope="module")
def app(secure_app):
    return secure_app


def client(app, email=None):
    from fastapi.testclient import TestClient
    c = TestClient(app)
    if email:
        r = c.post("/api/login", json={"email": email, "password": PW})
        assert r.status_code == 200, r.text
    return c


def test_nothing_without_login(app):
    c = client(app)
    for path in ("/api/questions", f"/api/brief/{PILOT}", f"/api/workspace/{PILOT}", "/api/outbox", "/api/eval"):
        assert c.get(path).status_code == 401, path


def test_wrong_password_and_throttle(app):
    c = client(app)
    codes = [c.post("/api/login", json={"email": "neha.iyer.d6bbd530@tamarind.example", "password": "nope"}).status_code
             for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_leena_sees_only_her_own_questions(app):
    c = client(app, LEENA)
    me = c.get("/api/me").json()
    qs = c.get("/api/questions").json()
    assert qs and all(q["viewer_id"] == me["id"] for q in qs)
    assert c.get(f"/api/brief/{PILOT}").json()["access"]["granted"] is True


def test_vp_cannot_open_leenas_case(app):
    c = client(app, VP)
    assert c.get("/api/questions").json() == []
    for path in (f"/api/brief/{PILOT}", f"/api/workspace/{PILOT}", f"/api/timeline/{PILOT}", f"/api/chat/history/{PILOT}"):
        assert c.get(path).status_code == 404, path
    assert c.post(f"/api/approve/{PILOT}").status_code == 404
    assert c.post(f"/api/chat/stream/{PILOT}", json={"message": "Are the buses booked?"}).status_code == 404
    denied = [a for a in c.get("/api/audit").json() if not a["allowed"]]
    assert any(a["target"] == PILOT for a in denied)


def test_analyst_with_revoked_access_sees_no_details(app):
    c = client(app, ANALYST)
    qs = c.get("/api/questions").json()
    assert qs
    b = c.get(f"/api/brief/{qs[0]['id']}").json()
    assert b["access"]["granted"] is False and b["graded"]["price"] is None
    assert c.get(f"/api/brief/{PILOT}").status_code == 404


def test_outbox_chat_and_runs_are_per_person(app):
    leena, vp = client(app, LEENA), client(app, VP)
    leena.post("/api/outbox/reset")
    assert leena.post(f"/api/approve/{PILOT}").json()["outbox"]["visible_reminders"] == 1
    assert vp.get("/api/outbox").json()["visible_reminders"] == 0
    # a paused agent run belongs to whoever started it
    lid = leena.get("/api/me").json()["id"]
    app.state.chief.runs["t-leena"] = {"owner": lid, "qid": PILOT}
    assert vp.post("/api/chat/resume/t-leena", json={"decision": "approve"}).status_code == 404
    # chat history rows are filtered by the database (RLS), not only by the API
    from psycopg.conninfo import make_conninfo

    from chief import db as D
    store = D.DB(make_conninfo(D.APP_URL, dbname="chief_test"))
    store.add_message(lid, PILOT, "t1", "user", "private question")
    vid = vp.get("/api/me").json()["id"]
    assert store.messages(vid, PILOT) == [] and store.messages(lid, PILOT)[-1]["text"] == "private question"


def test_eval_rows_are_filtered_to_own_questions(app):
    c = client(app, VP)
    r = c.get("/api/eval")
    if r.status_code == 200:
        assert r.json()["rows"] == []
