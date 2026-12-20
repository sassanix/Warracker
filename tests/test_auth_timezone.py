"""Timezone independence for auth expiry timestamps (issue #342).

OIDC login codes, user sessions, and password reset tokens previously stored
expires_at / created_at in naive TIMESTAMP columns while inserting aware UTC
datetimes and comparing against (NOW() AT TIME ZONE 'UTC'). On any PostgreSQL
database whose session TimeZone was not UTC, inserting a timestamptz into a
naive TIMESTAMP shifted it to the DB's local wall-clock time, breaking SSO
code exchange (400), password resets, and session expiry west/east of UTC.
"""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import os
import shutil
import subprocess
import sys
from urllib.parse import parse_qs, urlparse
import uuid

import psycopg2
import pytest

from backend import db_handler, oidc_handler
from backend.auth_routes import _hash_reset_token
from backend.auth_utils import generate_token

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATIONS_DIR = os.path.join(REPO_ROOT, "backend", "migrations")


def _connect(dbname, **extra):
    return psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=os.environ["DB_PORT"],
        dbname=dbname,
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        **extra,
    )


def _set_conn_timezone(conn, tz):
    """Apply a session TimeZone and commit so subsequent rollbacks keep it."""
    if conn is None or conn.closed:
        return
    prev_autocommit = conn.autocommit
    if prev_autocommit:
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE %s", (tz,))
        return
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE %s", (tz,))
    conn.commit()


@contextmanager
def _forced_pool_timezone(monkeypatch, tz):
    """Force pooled connections to use a non-UTC session TimeZone, then restore UTC."""
    real_get = db_handler.get_db_connection
    real_release = db_handler.release_db_connection

    def _get_with_tz():
        conn = real_get()
        _set_conn_timezone(conn, tz)
        return conn

    def _release_to_utc(conn):
        if conn is not None and not conn.closed:
            try:
                if not conn.autocommit:
                    conn.rollback()
                _set_conn_timezone(conn, "UTC")
            except Exception:
                pass
        return real_release(conn)

    monkeypatch.setattr(db_handler, "get_db_connection", _get_with_tz)
    monkeypatch.setattr(db_handler, "release_db_connection", _release_to_utc)
    try:
        yield
    finally:
        monkeypatch.setattr(db_handler, "get_db_connection", real_get)
        monkeypatch.setattr(db_handler, "release_db_connection", real_release)


class _FakeOIDCClient:
    def __init__(self, sub, email):
        self._sub = sub
        self._email = email

    def authorize_access_token(self):
        return {
            "userinfo": {
                "sub": self._sub,
                "iss": "https://idp.example.com",
                "email": self._email,
                "email_verified": True,
                "given_name": "Tz",
                "family_name": "Tester",
            }
        }

    def userinfo(self, token=None):
        return {"sub": self._sub, "email": self._email, "email_verified": True}


def test_auth_expiry_columns_are_timestamptz(db_connection):
    expected = {
        ("oidc_login_codes", "expires_at"),
        ("oidc_login_codes", "created_at"),
        ("user_sessions", "expires_at"),
        ("user_sessions", "created_at"),
        ("password_reset_tokens", "expires_at"),
        ("password_reset_tokens", "created_at"),
    }
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT table_name, column_name, data_type "
            "FROM information_schema.columns "
            "WHERE table_schema = 'public' "
            "AND table_name IN ('oidc_login_codes', 'user_sessions', 'password_reset_tokens') "
            "AND column_name IN ('expires_at', 'created_at')"
        )
        rows = {(t, c): dt for t, c, dt in cur.fetchall()}
    assert set(rows.keys()) == expected
    for col, data_type in rows.items():
        assert data_type == "timestamp with time zone", (col, data_type)


def test_pooled_connections_default_to_utc_timezone(app):
    conn = db_handler.get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW TIME ZONE")
            tz = cur.fetchone()[0]
        conn.rollback()
    finally:
        db_handler.release_db_connection(conn)
    assert tz.upper() in ("UTC", "ETC/UTC")


@pytest.mark.parametrize(
    "tz",
    ["America/New_York", "Pacific/Honolulu", "Asia/Tokyo", "Pacific/Auckland"],
)
def test_oidc_exchange_and_session_in_non_utc_timezones(
    app, client, admin_user, monkeypatch, db_connection, tz
):
    sub = f"sub-tz-{uuid.uuid4().hex}"
    email = f"oidc-tz-{uuid.uuid4().hex[:8]}@example.com"
    monkeypatch.setattr(
        oidc_handler.oauth, "create_client",
        lambda name: _FakeOIDCClient(sub, email),
    )
    app.config["OIDC_ENABLED"] = True
    app.config["OIDC_PROVIDER_NAME"] = "testidp"
    try:
        with _forced_pool_timezone(monkeypatch, tz):
            # 1. OIDC callback issues a 60s code; exchange must succeed (200).
            cb = client.get("/api/oidc/callback")
            assert cb.status_code == 302, cb.get_data(as_text=True)
            code = parse_qs(urlparse(cb.headers["Location"]).query)["code"][0]

            ex = client.post("/api/auth/oidc-exchange", json={"code": code})
            assert ex.status_code == 200, (tz, ex.get_data(as_text=True))
            token = ex.get_json()["token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 2. The minted session must validate in the same non-UTC timezone.
            val = client.get("/api/auth/validate-token", headers=headers)
            assert val.status_code == 200, (tz, val.get_data(as_text=True))
            assert val.get_json()["valid"] is True
            me = client.get("/api/auth/user", headers=headers)
            assert me.status_code == 200, (tz, me.get_data(as_text=True))

            # 3. Expired OIDC codes must still be rejected (catches east-of-UTC drift).
            with db_connection.cursor() as cur:
                cur.execute("SELECT id FROM users WHERE oidc_sub = %s", (sub,))
                uid = cur.fetchone()[0]
            expired_code = f"expired-tz-{uuid.uuid4().hex}"
            expired_hash = hashlib.sha256(expired_code.encode()).hexdigest()
            _set_conn_timezone(db_connection, tz)
            with db_connection, db_connection.cursor() as cur:
                cur.execute(
                    "INSERT INTO oidc_login_codes (code_hash, user_id, is_new_user, expires_at) "
                    "VALUES (%s, %s, FALSE, %s)",
                    (expired_hash, uid, datetime.now(UTC) - timedelta(seconds=5)),
                )
            bad_ex = client.post("/api/auth/oidc-exchange", json={"code": expired_code})
            assert bad_ex.status_code == 400, (tz, bad_ex.get_data(as_text=True))

            # 4. Expired sessions must still be rejected (catches east-of-UTC drift).
            with app.app_context():
                expired_jwt, expired_jti = generate_token(uid)
            with db_connection, db_connection.cursor() as cur:
                cur.execute(
                    "INSERT INTO user_sessions "
                    "(user_id, session_token, expires_at, ip_address, user_agent, login_method) "
                    "VALUES (%s, %s, %s, '127.0.0.1', 'pytest', 'oidc')",
                    (uid, expired_jti, datetime.now(UTC) - timedelta(seconds=5)),
                )
            bad_user = client.get(
                "/api/auth/user",
                headers={"Authorization": f"Bearer {expired_jwt}"},
            )
            assert bad_user.status_code == 401, (tz, bad_user.get_data(as_text=True))
    finally:
        app.config["OIDC_ENABLED"] = False
        app.config.pop("OIDC_PROVIDER_NAME", None)
        _set_conn_timezone(db_connection, "UTC")


@pytest.mark.parametrize("tz", ["America/New_York", "Asia/Tokyo"])
def test_password_reset_in_non_utc_timezones(
    client, user_factory, monkeypatch, db_connection, tz
):
    user = user_factory()
    email = f"{user['username']}@test.local"
    with db_connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (user["username"],))
        uid = cur.fetchone()[0]

    try:
        with _forced_pool_timezone(monkeypatch, tz):
            req = client.post("/api/auth/password/reset-request", json={"email": email})
            assert req.status_code == 200
            _set_conn_timezone(db_connection, tz)
            with db_connection.cursor() as cur:
                cur.execute(
                    "SELECT expires_at, created_at FROM password_reset_tokens "
                    "WHERE user_id = %s",
                    (uid,),
                )
                expires_at, created_at = cur.fetchone()
            lifetime = (expires_at - created_at).total_seconds()
            assert 3500 < lifetime <= 3610, (tz, lifetime)

            # A freshly issued token must redeem under a non-UTC timezone.
            valid_raw = str(uuid.uuid4())
            with db_connection, db_connection.cursor() as cur:
                cur.execute("DELETE FROM password_reset_tokens WHERE user_id = %s", (uid,))
                cur.execute(
                    "INSERT INTO password_reset_tokens (user_id, token, expires_at) "
                    "VALUES (%s, %s, %s)",
                    (uid, _hash_reset_token(valid_raw), datetime.now(UTC) + timedelta(hours=1)),
                )
            ok = client.post(
                "/api/auth/password/reset",
                json={"token": valid_raw, "password": "TzResetPass123!"},
            )
            assert ok.status_code == 200, (tz, ok.get_data(as_text=True))

            # An expired token must be rejected even east of UTC.
            expired_raw = str(uuid.uuid4())
            with db_connection, db_connection.cursor() as cur:
                cur.execute(
                    "INSERT INTO password_reset_tokens (user_id, token, expires_at) "
                    "VALUES (%s, %s, %s)",
                    (uid, _hash_reset_token(expired_raw), datetime.now(UTC) - timedelta(seconds=5)),
                )
            bad = client.post(
                "/api/auth/password/reset",
                json={"token": expired_raw, "password": "TzResetPass456!"},
            )
            assert bad.status_code == 400, (tz, bad.get_data(as_text=True))
    finally:
        _set_conn_timezone(db_connection, "UTC")


def test_cross_timezone_oidc_insert_and_redeem(
    client, user_factory, monkeypatch, db_connection
):
    """Code inserted in one session TimeZone redeems cleanly in another."""
    user = user_factory()
    with db_connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (user["username"],))
        uid = cur.fetchone()[0]

    try:
        for insert_tz, redeem_tz in (
            ("America/Los_Angeles", "Asia/Tokyo"),
            ("Asia/Tokyo", "America/Los_Angeles"),
        ):
            code = f"cross-tz-{uuid.uuid4().hex}"
            code_hash = hashlib.sha256(code.encode()).hexdigest()
            _set_conn_timezone(db_connection, insert_tz)
            with db_connection, db_connection.cursor() as cur:
                cur.execute(
                    "INSERT INTO oidc_login_codes (code_hash, user_id, is_new_user, expires_at) "
                    "VALUES (%s, %s, FALSE, %s)",
                    (code_hash, uid, datetime.now(UTC) + timedelta(seconds=60)),
                )
            with _forced_pool_timezone(monkeypatch, redeem_tz):
                res = client.post("/api/auth/oidc-exchange", json={"code": code})
                assert res.status_code == 200, (insert_tz, redeem_tz, res.get_data(as_text=True))
    finally:
        _set_conn_timezone(db_connection, "UTC")


def test_migration_062_preserves_live_rows_on_non_utc_database(tmp_path):
    """Upgrading a non-UTC database from pre-062 schema recovers true UTC instants."""
    dbname = f"warranty_tz_{uuid.uuid4().hex[:8]}"
    admin_conn = _connect("postgres")
    admin_conn.autocommit = True
    try:
        with admin_conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{dbname}" OWNER "{os.environ["DB_USER"]}"')
            cur.execute(f"ALTER DATABASE \"{dbname}\" SET timezone TO 'America/New_York'")
    finally:
        admin_conn.close()

    def _run_migrations(script_dir):
        env = dict(os.environ)
        env["DB_NAME"] = dbname
        result = subprocess.run(
            [sys.executable, os.path.join(script_dir, "apply_migrations.py")],
            env=env, capture_output=True, text=True, timeout=600,
        )
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]

    try:
        # 1. Build pre-062 schema (migrations 000-061) on the America/New_York DB.
        old_dir = tmp_path / "migrations_pre062"
        old_dir.mkdir()
        for name in os.listdir(MIGRATIONS_DIR):
            if name == "apply_migrations.py":
                shutil.copy(os.path.join(MIGRATIONS_DIR, name), old_dir / name)
            elif name[:3] <= "061" and name.endswith((".sql", ".py")):
                shutil.copy(os.path.join(MIGRATIONS_DIR, name), old_dir / name)
        _run_migrations(str(old_dir))

        # 2. Seed live auth rows the exact way pre-fix Warracker wrote them.
        now = datetime.now(UTC)
        conn = _connect(dbname)
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SHOW TIME ZONE")
                assert cur.fetchone()[0] == "America/New_York"
                cur.execute(
                    "INSERT INTO users (username, email, password_hash) "
                    "VALUES ('tzupgrade', 'tzupgrade@test.local', 'x') RETURNING id"
                )
                uid = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO oidc_login_codes (code_hash, user_id, is_new_user, expires_at) "
                    "VALUES ('code-hash-1', %s, FALSE, %s)",
                    (uid, now + timedelta(seconds=60)),
                )
                cur.execute(
                    "INSERT INTO password_reset_tokens (user_id, token, expires_at) "
                    "VALUES (%s, 'reset-hash-1', %s)",
                    (uid, now + timedelta(hours=1)),
                )
                cur.execute(
                    "INSERT INTO user_sessions "
                    "(user_id, session_token, expires_at, ip_address, user_agent, login_method) "
                    "VALUES (%s, 'sess-jti-1', %s, '127.0.0.1', 'pytest', 'oidc')",
                    (uid, now + timedelta(hours=24)),
                )
                # Confirm the pre-fix #342 bug reproduced before migration 062.
                cur.execute(
                    "SELECT expires_at > (NOW() AT TIME ZONE 'UTC') "
                    "FROM oidc_login_codes WHERE code_hash = 'code-hash-1'"
                )
                assert cur.fetchone()[0] is False
                cur.execute(
                    "SELECT expires_at > (NOW() AT TIME ZONE 'UTC') "
                    "FROM password_reset_tokens WHERE token = 'reset-hash-1'"
                )
                assert cur.fetchone()[0] is False
        finally:
            conn.close()

        # 3. Apply migration 062 against the America/New_York database.
        _run_migrations(MIGRATIONS_DIR)

        # 4. Verify types, indexes, and recovered UTC instants from both DB-local
        #    and UTC-pinned connections (as db_handler.py uses at runtime).
        for expected_tz, connect_kwargs in (
            ("America/New_York", {}),
            ("UTC", {"options": "-c TimeZone=UTC"}),
        ):
            conn = _connect(dbname, **connect_kwargs)
            try:
                with conn.cursor() as cur:
                    cur.execute("SHOW TIME ZONE")
                    assert cur.fetchone()[0] == expected_tz

                    cur.execute(
                        "SELECT expires_at > NOW(), EXTRACT(EPOCH FROM (expires_at - NOW())) "
                        "FROM oidc_login_codes WHERE code_hash = 'code-hash-1'"
                    )
                    valid, remaining = cur.fetchone()
                    assert valid is True
                    assert 20 < remaining <= 65, remaining

                    cur.execute(
                        "SELECT expires_at > NOW(), EXTRACT(EPOCH FROM (expires_at - NOW())) "
                        "FROM password_reset_tokens WHERE token = 'reset-hash-1'"
                    )
                    valid, remaining = cur.fetchone()
                    assert valid is True
                    assert 3500 < remaining <= 3610, remaining

                    cur.execute(
                        "SELECT expires_at > NOW(), EXTRACT(EPOCH FROM (expires_at - NOW())) "
                        "FROM user_sessions WHERE session_token = 'sess-jti-1'"
                    )
                    valid, remaining = cur.fetchone()
                    assert valid is True
                    assert 86000 < remaining <= 86410, remaining

                    cur.execute(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE tablename IN ('oidc_login_codes', 'user_sessions')"
                    )
                    indexes = {row[0] for row in cur.fetchall()}
                    assert "idx_oidc_login_codes_expires" in indexes
                    assert "idx_user_sessions_token_user_expires" in indexes
            finally:
                conn.close()
    finally:
        cleanup = _connect("postgres")
        cleanup.autocommit = True
        try:
            with cleanup.cursor() as cur:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                    (dbname,),
                )
                cur.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
        finally:
            cleanup.close()
