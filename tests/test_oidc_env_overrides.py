"""OIDC settings set by environment variables (#314).

The environment wins over site_settings for OIDC, so the settings GET
lists which OIDC keys the environment overrides and the value each one
applies (never the client secret), and the settings PUT ignores and
reports those keys instead of saving a value that would never apply.
"""
import pytest

from backend.oidc_handler import oidc_env_overrides, oidc_env_values

OIDC_ENV_VARS = (
    "OIDC_ENABLED",
    "OIDC_PROVIDER_NAME",
    "OIDC_CLIENT_ID",
    "OIDC_CLIENT_SECRET",
    "OIDC_CLIENT_SECRET_FILE",
    "OIDC_ISSUER_URL",
    "OIDC_SCOPE",
    "OIDC_ADMIN_GROUP",
    "OIDC_ONLY_MODE",
    "OIDC_SKIP_LOGIN_SCREEN",
)

TOUCHED_KEYS = (
    "oidc_client_id",
    "oidc_scope",
    "oidc_admin_group",
    "admin_oidc_group",
)


@pytest.fixture()
def clean_oidc_env(monkeypatch):
    for var in OIDC_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def _promote(db_connection, username):
    with db_connection, db_connection.cursor() as cur:
        cur.execute(
            "UPDATE users SET is_admin = TRUE WHERE username = %s",
            (username,))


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
def restore_settings(db_connection):
    """Restore the touched settings rows after the test."""
    before = {key: _setting_value(db_connection, key) for key in TOUCHED_KEYS}
    yield
    for key, value in before.items():
        _set_setting(db_connection, key, value)


# --- Which keys the environment overrides ---

def test_no_oidc_environment_means_no_overrides(clean_oidc_env):
    assert oidc_env_overrides() == {}


def test_overrides_follow_the_readers_precedence(clean_oidc_env, tmp_path):
    secret_file = tmp_path / "secret"
    secret_file.write_text("file-secret")
    clean_oidc_env.setenv("OIDC_ENABLED", "false")  # set counts, even false
    clean_oidc_env.setenv("OIDC_PROVIDER_NAME", "authentik")
    clean_oidc_env.setenv("OIDC_CLIENT_ID", "env-client")
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET", "env-secret")
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET_FILE", str(secret_file))
    clean_oidc_env.setenv("OIDC_ISSUER_URL", "https://idp.test/app/")
    clean_oidc_env.setenv("OIDC_SCOPE", "")  # set counts, even empty
    clean_oidc_env.setenv("OIDC_ADMIN_GROUP", "warracker-admins")
    clean_oidc_env.setenv("OIDC_ONLY_MODE", "true")
    clean_oidc_env.setenv("OIDC_SKIP_LOGIN_SCREEN", "true")
    assert oidc_env_overrides() == {
        "oidc_enabled": "OIDC_ENABLED",
        "oidc_provider_name": "OIDC_PROVIDER_NAME",
        "oidc_client_id": "OIDC_CLIENT_ID",
        "oidc_client_secret": "OIDC_CLIENT_SECRET_FILE",
        "oidc_issuer_url": "OIDC_ISSUER_URL",
        "oidc_scope": "OIDC_SCOPE",
        "oidc_admin_group": "OIDC_ADMIN_GROUP",
        "oidc_only_mode": "OIDC_ONLY_MODE",
        "oidc_skip_login_screen": "OIDC_SKIP_LOGIN_SCREEN",
    }


def test_secret_and_admin_group_edge_cases(clean_oidc_env):
    # An empty OIDC_CLIENT_SECRET_FILE is not used; OIDC_CLIENT_SECRET is.
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET_FILE", "")
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET", "env-secret")
    # An empty OIDC_ADMIN_GROUP falls back to site_settings.
    clean_oidc_env.setenv("OIDC_ADMIN_GROUP", "")
    assert oidc_env_overrides() == {"oidc_client_secret": "OIDC_CLIENT_SECRET"}


# --- The values the environment applies ---

def test_values_match_what_the_readers_apply(clean_oidc_env):
    # The switches are on only for 'true' (any case), as in the readers.
    clean_oidc_env.setenv("OIDC_ENABLED", "TRUE")
    clean_oidc_env.setenv("OIDC_ONLY_MODE", "yes")
    clean_oidc_env.setenv("OIDC_SKIP_LOGIN_SCREEN", "")
    clean_oidc_env.setenv("OIDC_PROVIDER_NAME", "authentik")
    clean_oidc_env.setenv("OIDC_CLIENT_ID", "env-client")
    clean_oidc_env.setenv("OIDC_ISSUER_URL", "https://idp.test/app/")
    clean_oidc_env.setenv("OIDC_SCOPE", "")
    clean_oidc_env.setenv("OIDC_ADMIN_GROUP", "warracker-admins")
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET", "env-secret")
    assert oidc_env_values() == {
        "oidc_enabled": True,
        "oidc_only_mode": False,
        "oidc_skip_login_screen": False,
        "oidc_provider_name": "authentik",
        "oidc_client_id": "env-client",
        "oidc_issuer_url": "https://idp.test/app/",
        "oidc_scope": "",
        "oidc_admin_group": "warracker-admins",
    }


def test_values_never_include_the_client_secret(clean_oidc_env, tmp_path):
    secret_file = tmp_path / "secret"
    secret_file.write_text("file-secret")
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET_FILE", str(secret_file))
    assert "oidc_client_secret" in oidc_env_overrides()
    assert oidc_env_values() == {}
    clean_oidc_env.delenv("OIDC_CLIENT_SECRET_FILE")
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET", "env-secret")
    assert oidc_env_values() == {}


# --- GET /api/admin/settings ---

def test_get_lists_env_overrides_and_values_but_not_the_secret(
        client, admin_user, db_connection, clean_oidc_env, tmp_path):
    _promote(db_connection, admin_user["username"])
    secret_file = tmp_path / "secret"
    secret_file.write_text("file-secret-value-314")
    clean_oidc_env.setenv("OIDC_ENABLED", "true")
    clean_oidc_env.setenv("OIDC_CLIENT_ID", "env-client-id-314")
    clean_oidc_env.setenv("OIDC_CLIENT_SECRET_FILE", str(secret_file))
    clean_oidc_env.setenv("OIDC_ADMIN_GROUP", "env-admin-group-314")

    r = client.get("/api/admin/settings", headers=admin_user["headers"])
    assert r.status_code == 200, r.get_data(as_text=True)
    data = r.get_json()
    assert data["oidc_env_overrides"] == {
        "oidc_enabled": "OIDC_ENABLED",
        "oidc_client_id": "OIDC_CLIENT_ID",
        "oidc_client_secret": "OIDC_CLIENT_SECRET_FILE",
        "oidc_admin_group": "OIDC_ADMIN_GROUP",
    }
    assert data["oidc_env_values"] == {
        "oidc_enabled": True,
        "oidc_client_id": "env-client-id-314",
        "oidc_admin_group": "env-admin-group-314",
    }
    body = r.get_data(as_text=True)
    for value in ("file-secret-value-314", str(secret_file)):
        assert value not in body


def test_get_without_oidc_environment_lists_nothing(
        client, admin_user, db_connection, clean_oidc_env):
    _promote(db_connection, admin_user["username"])
    r = client.get("/api/admin/settings", headers=admin_user["headers"])
    assert r.status_code == 200
    assert r.get_json()["oidc_env_overrides"] == {}
    assert r.get_json()["oidc_env_values"] == {}


# --- PUT /api/admin/settings ---

def test_put_ignores_and_reports_env_overridden_keys(
        client, admin_user, db_connection, clean_oidc_env, restore_settings):
    _promote(db_connection, admin_user["username"])
    _set_setting(db_connection, "oidc_client_id", "db-client")
    _set_setting(db_connection, "oidc_admin_group", "db-group")
    _set_setting(db_connection, "admin_oidc_group", "db-legacy-group")
    clean_oidc_env.setenv("OIDC_CLIENT_ID", "env-client")
    clean_oidc_env.setenv("OIDC_ADMIN_GROUP", "env-group")

    r = client.put("/api/admin/settings", headers=admin_user["headers"], json={
        "oidc_client_id": "page-client",
        "oidc_admin_group": "page-group",
        "admin_oidc_group": "page-legacy-group",
        "oidc_scope": "openid email",
    })
    assert r.status_code == 200, r.get_data(as_text=True)
    assert sorted(r.get_json()["ignored_keys"]) == [
        "admin_oidc_group", "oidc_admin_group", "oidc_client_id"]

    # The overridden keys keep their stored values; the rest saves.
    assert _setting_value(db_connection, "oidc_client_id") == "db-client"
    assert _setting_value(db_connection, "oidc_admin_group") == "db-group"
    assert _setting_value(db_connection, "admin_oidc_group") == "db-legacy-group"
    assert _setting_value(db_connection, "oidc_scope") == "openid email"


def test_put_saves_oidc_keys_without_environment(
        client, admin_user, db_connection, clean_oidc_env, restore_settings):
    _promote(db_connection, admin_user["username"])
    r = client.put("/api/admin/settings", headers=admin_user["headers"], json={
        "oidc_client_id": "page-client",
        "oidc_admin_group": "page-group",
    })
    assert r.status_code == 200, r.get_data(as_text=True)
    assert "ignored_keys" not in r.get_json()
    assert _setting_value(db_connection, "oidc_client_id") == "page-client"
    assert _setting_value(db_connection, "oidc_admin_group") == "page-group"
