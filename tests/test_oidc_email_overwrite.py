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
