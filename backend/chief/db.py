"""Postgres: accounts, sessions and each person's own state, isolated with Row-Level Security (RLS).

Who is a user: the people of each renewal case in staff.jsonl (roles lead, buyer, vp, finance, analyst, backup),
identified by staff id, never by name (the data has ten people called Leena Das).
What they may SEE of a task is decided by the dataset's access rule (GUIDE.md): the latest access row for that
viewer in the task's room must be a grant; "for this exercise an authorised viewer is the procurement lead".
The API also refuses any question that is not the logged-in person's own (404, logged in the audit table).

Isolation in the database itself:
- the app connects as `chief_app`, which owns nothing, so RLS always applies to it (and FORCE RLS is set);
- every request runs in one transaction with `app.user_id` set to the logged-in person;
- chat_message, outbox_event, audit_log, app_session and app_user rows are visible only where user_id = app.user_id;
- login, session lookup and audit writes before login go through small SECURITY DEFINER functions that return
  only what they must (an id and a password hash, or a user id), never a table.
Fails closed: if Postgres is down, nobody can log in and every data call answers 503.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from contextlib import contextmanager
from pathlib import Path

APP_URL = os.environ.get("CHIEF_DATABASE_URL", "postgresql://chief_app@/chief?host=/tmp")
ADMIN_URL = os.environ.get("CHIEF_DATABASE_ADMIN_URL", "postgresql:///postgres?host=/tmp")
CASE_ROLES = ("lead", "buyer", "vp", "finance", "analyst", "backup")
SESSION_HOURS = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_user (
  id text PRIMARY KEY, org text NOT NULL, name text NOT NULL, email text UNIQUE NOT NULL,
  role text NOT NULL, password_hash text NOT NULL, active boolean NOT NULL DEFAULT true);
CREATE TABLE IF NOT EXISTS app_session (
  token_hash text PRIMARY KEY, user_id text NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS chat_message (
  id bigserial PRIMARY KEY, user_id text NOT NULL DEFAULT current_setting('app.user_id', true) REFERENCES app_user(id),
  qid text NOT NULL, thread text, role text NOT NULL, body text NOT NULL, meta jsonb,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS outbox_event (
  id bigserial PRIMARY KEY, user_id text NOT NULL DEFAULT current_setting('app.user_id', true) REFERENCES app_user(id),
  qid text NOT NULL, kind text NOT NULL, outcome jsonb, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS audit_log (
  id bigserial PRIMARY KEY, user_id text, action text NOT NULL, target text, allowed boolean NOT NULL,
  at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS chat_user_qid ON chat_message(user_id, qid, id);
CREATE INDEX IF NOT EXISTS outbox_user ON outbox_event(user_id, id);

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['app_user','app_session','chat_message','outbox_event','audit_log'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

DROP POLICY IF EXISTS own ON app_user;
CREATE POLICY own ON app_user USING (id = current_setting('app.user_id', true));
DROP POLICY IF EXISTS own ON app_session;
CREATE POLICY own ON app_session USING (user_id = current_setting('app.user_id', true));
DROP POLICY IF EXISTS own ON chat_message;
CREATE POLICY own ON chat_message USING (user_id = current_setting('app.user_id', true))
  WITH CHECK (user_id = current_setting('app.user_id', true));
DROP POLICY IF EXISTS own ON outbox_event;
CREATE POLICY own ON outbox_event USING (user_id = current_setting('app.user_id', true))
  WITH CHECK (user_id = current_setting('app.user_id', true));
DROP POLICY IF EXISTS own ON audit_log;
CREATE POLICY own ON audit_log USING (user_id = current_setting('app.user_id', true))
  WITH CHECK (user_id = current_setting('app.user_id', true));

-- the only ways around RLS: each returns the minimum and is owned by the schema owner
CREATE OR REPLACE FUNCTION chief_auth(p_email text) RETURNS TABLE(id text, password_hash text)
  LANGUAGE sql SECURITY DEFINER SET search_path = public AS
  $$ SELECT id, password_hash FROM app_user WHERE email = lower(p_email) AND active $$;
CREATE OR REPLACE FUNCTION chief_session_start(p_token_hash text, p_user text, p_hours int) RETURNS void
  LANGUAGE sql SECURITY DEFINER SET search_path = public AS
  $$ INSERT INTO app_session(token_hash, user_id, expires_at) VALUES (p_token_hash, p_user, now() + make_interval(hours => p_hours)) $$;
CREATE OR REPLACE FUNCTION chief_session_user(p_token_hash text) RETURNS text
  LANGUAGE sql SECURITY DEFINER SET search_path = public AS
  $$ SELECT s.user_id FROM app_session s JOIN app_user u ON u.id = s.user_id
     WHERE s.token_hash = p_token_hash AND s.expires_at > now() AND u.active $$;
CREATE OR REPLACE FUNCTION chief_audit(p_user text, p_action text, p_target text, p_allowed boolean) RETURNS void
  LANGUAGE sql SECURITY DEFINER SET search_path = public AS
  $$ INSERT INTO audit_log(user_id, action, target, allowed) VALUES (p_user, p_action, p_target, p_allowed) $$;
REVOKE ALL ON FUNCTION chief_auth(text), chief_session_start(text, text, int), chief_session_user(text),
  chief_audit(text, text, text, boolean) FROM PUBLIC;

GRANT USAGE ON SCHEMA public TO chief_app;
GRANT SELECT, UPDATE ON app_user TO chief_app;
GRANT SELECT, DELETE ON app_session TO chief_app;
GRANT SELECT, INSERT, DELETE ON chat_message, outbox_event TO chief_app;
GRANT SELECT, INSERT ON audit_log TO chief_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO chief_app;
GRANT EXECUTE ON FUNCTION chief_auth(text), chief_session_start(text, text, int), chief_session_user(text),
  chief_audit(text, text, text, boolean) TO chief_app;
"""


# ---------- passwords and tokens ----------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, salt, digest = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        return kind == "scrypt" and hmac.compare_digest(got.hex(), digest)
    except Exception:  # noqa: BLE001 - malformed hash never logs anyone in
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_DUMMY = hash_password(secrets.token_hex(8))


# ---------- setup ----------
def init(folder: str | Path, password: str, db_name: str = "chief", admin_url: str = ADMIN_URL) -> dict:
    """Create the database, the app role, the schema with RLS, and one account per case person."""
    import psycopg

    with psycopg.connect(admin_url, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'chief_app'").fetchone():
            c.execute("CREATE ROLE chief_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS")
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)).fetchone():
            c.execute(f'CREATE DATABASE "{db_name}"')
    db_url = _with_db(admin_url, db_name)
    people = _staff(folder)
    with psycopg.connect(db_url, autocommit=True) as c:
        c.execute(SCHEMA)
        n = 0
        for p in people:
            c.execute("""INSERT INTO app_user(id, org, name, email, role, password_hash, active)
                         VALUES (%s, %s, %s, lower(%s), %s, %s, %s)
                         ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, email = EXCLUDED.email,
                           role = EXCLUDED.role, password_hash = EXCLUDED.password_hash, active = EXCLUDED.active""",
                      (p["id"], p["org"], p["name"], p["email"], p["role"], hash_password(password),
                       bool(p.get("active", True))))
            n += 1
    return {"database": db_name, "users": n}


def _staff(folder) -> list[dict]:
    rows = [json.loads(line) for line in Path(folder, "staff.jsonl").read_text().splitlines() if line.strip()]
    return [r for r in rows if r.get("role") in CASE_ROLES]


def _with_db(url: str, db: str) -> str:
    from psycopg.conninfo import make_conninfo
    return make_conninfo(url, dbname=db)


# ---------- runtime ----------
class Unavailable(RuntimeError):
    pass


class DB:
    def __init__(self, url: str = APP_URL):
        from psycopg_pool import ConnectionPool
        self.url = url
        self.pool = ConnectionPool(url, min_size=1, max_size=10, open=False, timeout=5,
                                   kwargs={"connect_timeout": 3})
        try:
            self.pool.open(wait=True, timeout=5)
            self.error = None
        except Exception as err:  # noqa: BLE001 - reported by /api/health; requests answer 503
            self.error = str(err)[:200]

    @contextmanager
    def as_user(self, user_id: str | None):
        """One transaction in which RLS sees only `user_id`'s rows."""
        try:
            with self.pool.connection() as c:
                c.execute("SELECT set_config('app.user_id', %s, true)", (user_id or "",))
                yield c
        except Unavailable:
            raise
        except Exception as err:
            from psycopg import OperationalError
            from psycopg_pool import PoolTimeout
            if isinstance(err, (OperationalError, PoolTimeout)):
                raise Unavailable(str(err)[:200]) from err
            raise

    def ok(self) -> bool:
        try:
            with self.as_user(None) as c:
                c.execute("SELECT 1")
            return True
        except Exception:  # noqa: BLE001
            return False

    # sessions
    def login(self, email: str, password: str) -> tuple[str, dict] | None:
        with self.as_user(None) as c:
            row = c.execute("SELECT id, password_hash FROM chief_auth(%s)", (email.strip(),)).fetchone()
        if not row:
            check_password(password, _DUMMY)  # spend the same time, so a wrong email and a wrong password look alike
        if not row or not check_password(password, row[1]):
            self.audit(row[0] if row else None, "login", email.strip().lower()[:120], False)
            return None
        token = secrets.token_urlsafe(32)
        with self.as_user(row[0]) as c:
            c.execute("SELECT chief_session_start(%s, %s, %s)", (token_hash(token), row[0], SESSION_HOURS))
            c.execute("SELECT chief_audit(%s, 'login', NULL, true)", (row[0],))
        return token, self.user(row[0])

    def session_user(self, token: str) -> dict | None:
        with self.as_user(None) as c:
            row = c.execute("SELECT chief_session_user(%s)", (token_hash(token),)).fetchone()
        return self.user(row[0]) if row and row[0] else None

    def logout(self, user_id: str, token: str):
        with self.as_user(user_id) as c:
            c.execute("DELETE FROM app_session WHERE token_hash = %s", (token_hash(token),))

    def user(self, user_id: str) -> dict | None:
        with self.as_user(user_id) as c:
            row = c.execute("SELECT id, org, name, email, role FROM app_user WHERE id = %s", (user_id,)).fetchone()
        return dict(zip(("id", "org", "name", "email", "role"), row)) if row else None

    def audit(self, user_id: str | None, action: str, target: str | None, allowed: bool):
        try:
            with self.as_user(user_id) as c:
                c.execute("SELECT chief_audit(%s, %s, %s, %s)", (user_id, action, target, allowed))
        except Exception:  # noqa: BLE001 - auditing never blocks the answer itself
            pass

    # each person's own state
    def add_message(self, user_id: str, qid: str, thread: str | None, role: str, body: str, meta: dict | None = None):
        with self.as_user(user_id) as c:
            c.execute("INSERT INTO chat_message(user_id, qid, thread, role, body, meta) VALUES (%s, %s, %s, %s, %s, %s)",
                      (user_id, qid, thread, role, body, json.dumps(meta) if meta else None))

    def messages(self, user_id: str, qid: str, limit: int = 50) -> list[dict]:
        with self.as_user(user_id) as c:
            rows = c.execute("""SELECT thread, role, body, meta, created_at FROM chat_message
                                WHERE qid = %s ORDER BY id DESC LIMIT %s""", (qid, limit)).fetchall()
        return [{"thread": r[0], "role": r[1], "text": r[2], "meta": r[3], "at": r[4].isoformat()} for r in reversed(rows)]

    def add_outbox_event(self, user_id: str, qid: str, kind: str, outcome: dict):
        with self.as_user(user_id) as c:
            c.execute("INSERT INTO outbox_event(user_id, qid, kind, outcome) VALUES (%s, %s, %s, %s)",
                      (user_id, qid, kind, json.dumps(outcome, default=str)))

    def outbox_events(self, user_id: str) -> list[str]:
        with self.as_user(user_id) as c:
            return [r[0] for r in c.execute("SELECT qid FROM outbox_event ORDER BY id").fetchall()]

    def clear_outbox(self, user_id: str):
        with self.as_user(user_id) as c:
            c.execute("DELETE FROM outbox_event")

    def audit_rows(self, user_id: str, limit: int = 50) -> list[dict]:
        with self.as_user(user_id) as c:
            rows = c.execute("SELECT action, target, allowed, at FROM audit_log ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
        return [{"action": r[0], "target": r[1], "allowed": r[2], "at": r[3].isoformat()} for r in rows]
