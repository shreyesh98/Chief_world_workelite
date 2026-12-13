"""Shared fixtures. API tests run against a throwaway Postgres database (`chief_test`) and log in as the
person who owns the question they open, exactly as a user would. Skipped when no local Postgres."""
import json
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[2] / "data" / "1000" / "renewal"
PW = "test-password-123"


@pytest.fixture(scope="session")
def secure_app():
    psycopg = pytest.importorskip("psycopg")
    from psycopg.conninfo import make_conninfo

    from chief import db as D
    try:
        D.init(DATA, PW, db_name="chief_test")
    except psycopg.OperationalError:
        pytest.skip("no local Postgres")
    with psycopg.connect(make_conninfo(D.ADMIN_URL, dbname="chief_test"), autocommit=True) as c:
        c.execute("TRUNCATE chat_message, outbox_event, audit_log, app_session")
    from chief.api import create_app
    return create_app(DATA, D.DB(make_conninfo(D.APP_URL, dbname="chief_test")))


@pytest.fixture(scope="session")
def api_as(secure_app):
    """api_as(qid) -> a TestClient logged in as the person who asked that question."""
    from fastapi.testclient import TestClient
    staff = {r["id"]: r for r in map(json.loads, (DATA / "staff.jsonl").read_text().splitlines())}
    owner = {r["id"]: r["viewer"] for r in map(json.loads, (DATA / "questions.jsonl").read_text().splitlines())}

    def login(qid: str):
        c = TestClient(secure_app)
        r = c.post("/api/login", json={"email": staff[owner[qid]]["email"], "password": PW})
        assert r.status_code == 200, r.text
        return c
    return login
