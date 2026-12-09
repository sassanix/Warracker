"""Rate limiting on the auth surface (AUTH-05).

Login: 10 failures for one (client IP, username) pair in 5 minutes,
then 429. A success clears the pair's failures. Reset requests: 5
per email address per hour; a limited request is answered with the
same generic 200 as an unknown address, and no token is minted.
Current-password verification on sensitive account changes: 10
failures per account in 5 minutes, then 429. Registration attempts
are capped per client IP.
"""
import uuid

from backend.auth_routes import _hash_reset_token
from backend.rate_limit import record_password_verification_failure


def _wrong_login(client, username):
    return client.post("/api/auth/login", json={
        "username": username, "password": "WrongPass123!"})


def _token_hash_for(db_connection, email):
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT token FROM password_reset_tokens WHERE user_id = "
            "(SELECT id FROM users WHERE email = %s)", (email,))
        row = cur.fetchone()
        return row[0] if row else None


def test_login_locks_out_after_repeated_failures(client, user_factory):
    user = user_factory()
    for _ in range(10):
        r = _wrong_login(client, user["username"])
        assert r.status_code == 401
    r = _wrong_login(client, user["username"])
    assert r.status_code == 429
    assert "Too many failed login attempts" in r.get_json()["message"]
    # The correct password does not get through while locked out.
    r = client.post("/api/auth/login", json={
        "username": user["username"], "password": "TestPass123!"})
    assert r.status_code == 429


def test_successful_login_clears_failure_count(client, user_factory):
    user = user_factory()
    for _ in range(9):
        assert _wrong_login(client, user["username"]).status_code == 401
    r = client.post("/api/auth/login", json={
        "username": user["username"], "password": "TestPass123!"})
    assert r.status_code == 200
    # The counter cleared on success: one more failure is a plain 401.
    assert _wrong_login(client, user["username"]).status_code == 401


def test_lockout_is_per_username(client, user_factory):
    locked = user_factory()
    other = user_factory()
    for _ in range(11):
        _wrong_login(client, locked["username"])
    assert _wrong_login(client, locked["username"]).status_code == 429
    r = client.post("/api/auth/login", json={
        "username": other["username"], "password": "TestPass123!"})
    assert r.status_code == 200


def test_reset_requests_capped_per_email(
        client, user_factory, db_connection):
    user = user_factory()
    email = f"{user['username']}@test.local"
    for _ in range(5):
        r = client.post("/api/auth/password/reset-request",
                        json={"email": email})
        assert r.status_code == 200
    token_after_five = _token_hash_for(db_connection, email)
    assert token_after_five is not None
    # The sixth request is answered generically and mints nothing.
    r = client.post("/api/auth/password/reset-request",
                    json={"email": email})
    assert r.status_code == 200
    assert r.get_json()["message"] == (
        "If your email is registered, you will receive a "
        "password reset link.")
    assert _token_hash_for(db_connection, email) == token_after_five


def test_reset_limit_does_not_block_other_addresses(
        client, user_factory, db_connection):
    capped = user_factory()
    other = user_factory()
    capped_email = f"{capped['username']}@test.local"
    other_email = f"{other['username']}@test.local"
    for _ in range(6):
        client.post("/api/auth/password/reset-request",
                    json={"email": capped_email})
    assert _token_hash_for(db_connection, capped_email) is not None
    r = client.post("/api/auth/password/reset-request",
                    json={"email": other_email})
    assert r.status_code == 200
    assert _token_hash_for(db_connection, other_email) is not None


def _user_id(client, headers):
    r = client.get("/api/auth/user", headers=headers)
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["id"]


def _exhaust_password_verification_limit(client, headers):
    user_id = _user_id(client, headers)
    for _ in range(10):
        record_password_verification_failure("127.0.0.1", user_id)


def test_password_change_locks_out_after_repeated_failures(
        client, user_factory):
    user = user_factory()
    for _ in range(10):
        r = client.post(
            "/api/auth/password/change",
            headers=user["headers"],
            json={
                "current_password": "WrongPass123!",
                "new_password": "ChangedPass123!",
            },
        )
        assert r.status_code == 401
    r = client.post(
        "/api/auth/password/change",
        headers=user["headers"],
        json={
            "current_password": "TestPass123!",
            "new_password": "ChangedPass123!",
        },
    )
    assert r.status_code == 429
    assert "Too many failed password verification attempts" in (
        r.get_json()["message"])


def test_password_verification_limit_covers_sensitive_endpoints(
        client, user_factory):
    profile_user = user_factory()
    _exhaust_password_verification_limit(client, profile_user["headers"])
    r = client.put(
        "/api/auth/profile",
        headers=profile_user["headers"],
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": f"{profile_user['username']}-new@test.local",
            "current_password": "TestPass123!",
        },
    )
    assert r.status_code == 429

    email_user = user_factory()
    _exhaust_password_verification_limit(client, email_user["headers"])
    r = client.post(
        "/api/auth/change-email",
        headers=email_user["headers"],
        json={
            "new_email": f"{email_user['username']}-new@test.local",
            "password": "TestPass123!",
        },
    )
    assert r.status_code == 429

    delete_user = user_factory()
    _exhaust_password_verification_limit(client, delete_user["headers"])
    r = client.delete(
        "/api/auth/account",
        headers=delete_user["headers"],
        json={"password": "TestPass123!"},
    )
    assert r.status_code == 429


def test_registration_attempts_capped_per_ip(client, monkeypatch):
    monkeypatch.setattr(
        "backend.rate_limit.REGISTRATION_MAX_ATTEMPTS", 2)

    def _register():
        username = f"ratelimit_{uuid.uuid4().hex[:12]}"
        return client.post("/api/auth/register", json={
            "username": username,
            "email": f"{username}@test.local",
            "password": "TestPass123!",
            "first_name": "Rate",
            "last_name": "Limit",
        })

    assert _register().status_code == 201
    assert _register().status_code == 201
    r = _register()
    assert r.status_code == 429
    assert "Too many registration attempts" in r.get_json()["message"]
