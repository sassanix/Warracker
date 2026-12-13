"""Returning OIDC login must not overwrite email unsafely.

GHSA-vgmm-hpcp-9cw9: the returning-user path updated the stored email
from IdP claims with no email_verified check and no conflict pre-check.
Exact collisions crashed login with internal_error and case variants
created duplicate LOWER(email) identities.
"""
import uuid
from urllib.parse import parse_qs, urlparse

from backend import oidc_handler


class _FakeOIDCClient:
    def __init__(self, sub, email, email_verified=None):
        self._claims = {
            "sub": sub,
            "iss": "https://idp.example.com",
            "email": email,
            "given_name": "Oidc",
            "family_name": "Email",
        }
        if email_verified is not None:
            self._claims["email_verified"] = email_verified

    def authorize_access_token(self):
        return {"userinfo": dict(self._claims)}

    def userinfo(self, token=None):
        return dict(self._claims)


def _callback(client, app, monkeypatch, sub, email, email_verified=None):
    monkeypatch.setattr(
        oidc_handler.oauth, "create_client",
        lambda name: _FakeOIDCClient(sub, email, email_verified))
    app.config["OIDC_ENABLED"] = True
    app.config["OIDC_PROVIDER_NAME"] = "testidp"
    try:
        r = client.get("/api/oidc/callback")
    finally:
        app.config["OIDC_ENABLED"] = False
        app.config.pop("OIDC_PROVIDER_NAME", None)
    assert r.status_code == 302, r.get_data(as_text=True)
    return parse_qs(urlparse(r.headers["Location"]).query)


def _stored_email(db_connection, sub):
    with db_connection.cursor() as cur:
        cur.execute("SELECT email FROM users WHERE oidc_sub = %s", (sub,))
        row = cur.fetchone()
        return row[0] if row else None


def _identity():
    suffix = uuid.uuid4().hex[:8]
    return f"sub-{suffix}", f"oidc-email-{suffix}@example.com"


def test_unverified_email_change_is_ignored(
        client, app, admin_user, monkeypatch, db_connection):
    sub, email = _identity()
    query = _callback(client, app, monkeypatch, sub, email, True)
    assert "code" in query

    changed = f"changed-{uuid.uuid4().hex[:8]}@example.com"
    query = _callback(client, app, monkeypatch, sub, changed, False)
    assert "code" in query
    assert _stored_email(db_connection, sub) == email

    # A missing email_verified claim is also not a verified change.
    query = _callback(client, app, monkeypatch, sub, changed)
    assert "code" in query
    assert _stored_email(db_connection, sub) == email


def test_verified_email_change_applies(
        client, app, admin_user, monkeypatch, db_connection):
    sub, email = _identity()
    _callback(client, app, monkeypatch, sub, email, True)

    changed = f"verified-{uuid.uuid4().hex[:8]}@example.com"
    query = _callback(client, app, monkeypatch, sub, changed, True)
    assert "code" in query
    assert _stored_email(db_connection, sub) == changed


def test_verified_email_change_conflict_is_clean_error(
        client, app, admin_user, user_factory, monkeypatch, db_connection):
    victim = user_factory()
    victim_email = f"{victim['username']}@test.local"

    sub, email = _identity()
    _callback(client, app, monkeypatch, sub, email, True)

    for asserted in (victim_email, victim_email.upper()):
        query = _callback(client, app, monkeypatch, sub, asserted, True)
        assert query.get("oidc_error") == ["email_conflict_existing_account"]
        assert "code" not in query
        assert _stored_email(db_connection, sub) == email


def test_new_user_email_conflict_with_existing_oidc_account(
        client, app, admin_user, monkeypatch, db_connection):
    sub, email = _identity()
    _callback(client, app, monkeypatch, sub, email, True)

    other_sub, _ = _identity()
    query = _callback(
        client, app, monkeypatch, other_sub, email.upper(), True)
    assert query.get("oidc_error") == ["email_conflict_existing_account"]
    assert _stored_email(db_connection, other_sub) is None


class _SplitOIDCClient:
    """OIDC fake with distinct ID token and /userinfo claim payloads."""

    def __init__(self, id_claims, userinfo_claims):
        self._id_claims = dict(id_claims)
        self._userinfo = dict(userinfo_claims)

    def authorize_access_token(self):
        return {"userinfo": dict(self._id_claims)}

    def userinfo(self, token=None):
        return dict(self._userinfo)


def _split_callback(client, app, monkeypatch, id_claims, userinfo_claims):
    monkeypatch.setattr(
        oidc_handler.oauth, "create_client",
        lambda name: _SplitOIDCClient(id_claims, userinfo_claims))
    app.config["OIDC_ENABLED"] = True
    app.config["OIDC_PROVIDER_NAME"] = "testidp"
    try:
        r = client.get("/api/oidc/callback")
    finally:
        app.config["OIDC_ENABLED"] = False
        app.config.pop("OIDC_PROVIDER_NAME", None)
    assert r.status_code == 302, r.get_data(as_text=True)
    return parse_qs(urlparse(r.headers["Location"]).query)


def test_userinfo_verifies_same_email_when_id_token_omits_flag(
        client, app, admin_user, monkeypatch, db_connection):
    sub, email = _identity()
    _callback(client, app, monkeypatch, sub, email, True)

    changed = f"userinfo-verified-{uuid.uuid4().hex[:8]}@example.com"
    base = {"sub": sub, "iss": "https://idp.example.com", "given_name": "Oidc", "family_name": "Email"}

    # Mismatched userinfo email must NOT verify ID token email.
    query = _split_callback(
        client, app, monkeypatch,
        {**base, "email": changed},
        {**base, "email": f"other-{uuid.uuid4().hex[:8]}@example.com", "email_verified": True},
    )
    assert "code" in query
    assert _stored_email(db_connection, sub) == email

    # Explicit email_verified=False in ID token must NOT be overridden by userinfo.
    query = _split_callback(
        client, app, monkeypatch,
        {**base, "email": changed, "email_verified": False},
        {**base, "email": changed, "email_verified": True},
    )
    assert "code" in query
    assert _stored_email(db_connection, sub) == email

    # Omitted email_verified in ID token accepts userinfo verification for the same email.
    query = _split_callback(
        client, app, monkeypatch,
        {**base, "email": changed},
        {**base, "email": changed.upper(), "email_verified": True},
    )
    assert "code" in query
    assert _stored_email(db_connection, sub) == changed


def test_blank_or_non_string_id_token_email_falls_back_to_userinfo(
        client, app, admin_user, monkeypatch, db_connection):
    sub, email = _identity()
    base = {"sub": sub, "iss": "https://idp.example.com", "given_name": "Oidc", "family_name": "Email"}

    # Whitespace-only ID token email falls back to userinfo email for new user.
    query = _split_callback(
        client, app, monkeypatch,
        {**base, "email": "   "},
        {**base, "email": email, "email_verified": True},
    )
    assert "code" in query
    assert _stored_email(db_connection, sub) == email

    # Non-string ID token email does not crash; falls back to userinfo.
    changed = f"fallback-{uuid.uuid4().hex[:8]}@example.com"
    query = _split_callback(
        client, app, monkeypatch,
        {**base, "email": ["not-a-string@example.com"]},
        {**base, "email": changed, "email_verified": True},
    )
    assert "code" in query
    assert _stored_email(db_connection, sub) == changed


def test_admin_email_promotion_requires_verified_email(
        client, app, admin_user, monkeypatch, db_connection):
    sub_unverified, unverified_admin_email = _identity()
    sub_verified, verified_admin_email = _identity()
    prev_admin_email = app.config.get("ADMIN_EMAIL")
    try:
        app.config["ADMIN_EMAIL"] = unverified_admin_email
        query = _callback(client, app, monkeypatch, sub_unverified, unverified_admin_email, False)
        assert "code" in query
        with db_connection.cursor() as cur:
            cur.execute("SELECT is_admin FROM users WHERE oidc_sub = %s", (sub_unverified,))
            assert cur.fetchone()[0] is False

        app.config["ADMIN_EMAIL"] = verified_admin_email
        query = _callback(client, app, monkeypatch, sub_verified, verified_admin_email, True)
        assert "code" in query
        with db_connection.cursor() as cur:
            cur.execute("SELECT is_admin FROM users WHERE oidc_sub = %s", (sub_verified,))
            assert cur.fetchone()[0] is True
    finally:
        if prev_admin_email is None:
            app.config.pop("ADMIN_EMAIL", None)
        else:
            app.config["ADMIN_EMAIL"] = prev_admin_email


def test_unique_violation_distinguishes_email_vs_non_email_constraint(
        client, app, admin_user, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    import psycopg2.errors

    class _FakeUniqueViolation(psycopg2.errors.UniqueViolation):
        def __init__(self, constraint_name):
            super().__init__("duplicate key")
            self._diag = SimpleNamespace(constraint_name=constraint_name)

        @property
        def diag(self):
            return self._diag

    for constraint, expected_err in (
        ("users_email_key", "email_conflict_existing_account"),
        ("users_username_key", "user_processing_failed"),
    ):
        @contextmanager
        def _raising_db_cursor(*_args, _c=constraint, **_kwargs):
            raise _FakeUniqueViolation(_c)
            yield  # pragma: no cover

        monkeypatch.setattr(oidc_handler, "db_cursor", _raising_db_cursor)
        sub, email = _identity()
        query = _callback(client, app, monkeypatch, sub, email, True)
        assert query.get("oidc_error") == [expected_err]
