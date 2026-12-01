"""The OIDC admin group saved in Settings applies.

The settings page saves the admin group as oidc_admin_group, but the
OIDC callback read admin_oidc_group when OIDC_ADMIN_GROUP was unset, so
a group set in the page had no effect. The callback now reads
oidc_admin_group, and migration 058 moves any admin_oidc_group value
there and drops that key.
"""
import os
import uuid
from urllib.parse import parse_qs, urlparse

import pytest

from backend import oidc_handler
from backend.admin_routes import SITE_SETTING_KEYS

GROUP_KEYS = ("oidc_admin_group", "admin_oidc_group")
MIGRATION = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "backend", "migrations", "058_merge_admin_oidc_group_setting.sql")


def _setting_value(db_connection, key):
    with db_connection.cursor() as cur:
        cur.execute("SELECT value FROM site_settings WHERE key = %s", (key,))
        row = cur.fetchone()
        return row[0] if row else None


def _set_setting(db_connection, key, value):
    with db_connection, db_connection.cursor() as cur:
        if value is None:
            cur.execute("DELETE FROM site_settings WHERE key = %s", (key,))
        else:
            cur.execute(
                "INSERT INTO site_settings (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (key, value))


@pytest.fixture()
def group_settings(db_connection, monkeypatch):
    """Start with no admin group anywhere; restore the rows afterwards."""
    monkeypatch.delenv("OIDC_ADMIN_GROUP", raising=False)
    before = {key: _setting_value(db_connection, key) for key in GROUP_KEYS}
    for key in GROUP_KEYS:
        _set_setting(db_connection, key, None)
    yield monkeypatch
    for key, value in before.items():
        _set_setting(db_connection, key, value)


def _run_migration(db_connection):
    with open(MIGRATION) as f:
        sql = f.read()
    with db_connection, db_connection.cursor() as cur:
        cur.execute(sql)


@pytest.mark.parametrize("current", [None, ""])
def test_migration_moves_old_key_when_settings_group_unset(
        db_connection, group_settings, current):
    _set_setting(db_connection, "oidc_admin_group", current)
    _set_setting(db_connection, "admin_oidc_group", "old-admins")
    _run_migration(db_connection)
    assert _setting_value(db_connection, "oidc_admin_group") == "old-admins"
    assert _setting_value(db_connection, "admin_oidc_group") is None


def test_migration_keeps_group_saved_in_settings(db_connection, group_settings):
    _set_setting(db_connection, "oidc_admin_group", "wk-admins")
    _set_setting(db_connection, "admin_oidc_group", "old-admins")
    _run_migration(db_connection)
    assert _setting_value(db_connection, "oidc_admin_group") == "wk-admins"
    assert _setting_value(db_connection, "admin_oidc_group") is None


def test_migration_drops_empty_old_key(db_connection, group_settings):
    _set_setting(db_connection, "admin_oidc_group", "")
    _run_migration(db_connection)
    assert _setting_value(db_connection, "oidc_admin_group") is None
    assert _setting_value(db_connection, "admin_oidc_group") is None

    # Running it again with nothing to move changes nothing.
    _run_migration(db_connection)
    assert _setting_value(db_connection, "oidc_admin_group") is None


def test_settings_endpoint_no_longer_accepts_old_key():
    assert "oidc_admin_group" in SITE_SETTING_KEYS
    assert "admin_oidc_group" not in SITE_SETTING_KEYS


class _FakeOIDCClient:
    def __init__(self, sub, email, groups):
        self._claims = {
            "sub": sub, "iss": "https://idp.example.com", "email": email,
            "given_name": "Oidc", "family_name": "Group", "groups": groups,
        }

    def authorize_access_token(self):
        return {"userinfo": dict(self._claims)}

    def userinfo(self, token=None):
        return {"sub": self._claims["sub"], "email": self._claims["email"]}


def _callback(client, app, monkeypatch, sub, email, groups):
    monkeypatch.setattr(
        oidc_handler.oauth, "create_client",
        lambda name: _FakeOIDCClient(sub, email, groups))
    app.config["OIDC_ENABLED"] = True
    app.config["OIDC_PROVIDER_NAME"] = "testidp"
    try:
        r = client.get("/api/oidc/callback")
    finally:
        app.config["OIDC_ENABLED"] = False
        app.config.pop("OIDC_PROVIDER_NAME", None)
    assert r.status_code == 302, r.get_data(as_text=True)
    assert "code" in parse_qs(urlparse(r.headers["Location"]).query), \
        r.headers["Location"]


def _is_admin(db_connection, sub):
    with db_connection.cursor() as cur:
        cur.execute("SELECT is_admin FROM users WHERE oidc_sub = %s", (sub,))
        return cur.fetchone()[0]


def _new_identity():
    sub = "sub-" + uuid.uuid4().hex
    return sub, f"oidc-group-{uuid.uuid4().hex[:8]}@example.com"


def test_new_user_gets_admin_from_settings_group(
        client, app, admin_user, monkeypatch, db_connection, group_settings):
    # admin_user makes sure this is not the first user (who is admin anyway).
    _set_setting(db_connection, "oidc_admin_group", "wk-admins")
    sub, email = _new_identity()
    _callback(client, app, monkeypatch, sub, email, ["users", "wk-admins"])
    assert _is_admin(db_connection, sub) is True

    other_sub, other_email = _new_identity()
    _callback(client, app, monkeypatch, other_sub, other_email, ["users"])
    assert _is_admin(db_connection, other_sub) is False


def test_existing_user_gets_admin_from_settings_group(
        client, app, admin_user, monkeypatch, db_connection, group_settings):
    sub, email = _new_identity()
    _callback(client, app, monkeypatch, sub, email, ["wk-admins"])
    assert _is_admin(db_connection, sub) is False

    # The group set later in the settings page applies on the next login.
    _set_setting(db_connection, "oidc_admin_group", "wk-admins")
    _callback(client, app, monkeypatch, sub, email, ["wk-admins"])
    assert _is_admin(db_connection, sub) is True


def test_environment_group_wins_over_settings_group(
        client, app, admin_user, monkeypatch, db_connection, group_settings):
    _set_setting(db_connection, "oidc_admin_group", "wk-admins")
    group_settings.setenv("OIDC_ADMIN_GROUP", "env-admins")
    sub, email = _new_identity()
    _callback(client, app, monkeypatch, sub, email, ["wk-admins"])
    assert _is_admin(db_connection, sub) is False


def test_existing_admin_demoted_outside_settings_group_but_owner_keeps_admin(
        client, app, admin_user, monkeypatch, db_connection, group_settings):
    _set_setting(db_connection, "oidc_admin_group", "wk-admins")

    # Non-owner admin loses admin when no longer in the configured group.
    sub, email = _new_identity()
    _callback(client, app, monkeypatch, sub, email, ["wk-admins"])
    assert _is_admin(db_connection, sub) is True
    _callback(client, app, monkeypatch, sub, email, ["users"])
    assert _is_admin(db_connection, sub) is False

    # Owner retains admin even when outside the configured group.
    owner_sub, owner_email = _new_identity()
    _callback(client, app, monkeypatch, owner_sub, owner_email, ["wk-admins"])
    with db_connection, db_connection.cursor() as cur:
        cur.execute(
            "UPDATE users SET is_owner = TRUE, is_admin = TRUE WHERE oidc_sub = %s",
            (owner_sub,))
    try:
        _callback(client, app, monkeypatch, owner_sub, owner_email, ["users"])
        assert _is_admin(db_connection, owner_sub) is True
    finally:
        with db_connection, db_connection.cursor() as cur:
            cur.execute(
                "UPDATE users SET is_owner = FALSE WHERE oidc_sub = %s",
                (owner_sub,))
