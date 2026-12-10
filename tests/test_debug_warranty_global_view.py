"""Global view handling on GET /api/debug/warranty/<id> (status page detail).

With global view on, a plain user expanding another user's row on the
status page must get the detail payload, matching the list endpoint.
With global view off, or restricted to admins, non-owners stay 404.
Owners and admins are unaffected by the global view settings.
"""
from types import SimpleNamespace

import pytest


@pytest.fixture()
def _global_view(db_connection):
    """Set the two global view settings, restoring prior values after."""
    conn = db_connection
    with conn.cursor() as cur:
        cur.execute(
            "SELECT key, value FROM site_settings "
            "WHERE key IN ('global_view_enabled', 'global_view_admin_only')"
        )
        saved = dict(cur.fetchall())

    def _set(enabled, admin_only):
        with conn.cursor() as cur:
            for key, value in (
                ("global_view_enabled", enabled),
                ("global_view_admin_only", admin_only),
            ):
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (key, value),
                )
        conn.commit()

    yield _set

    with conn.cursor() as cur:
        for key in ("global_view_enabled", "global_view_admin_only"):
            if key in saved:
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (key, saved[key]),
                )
            else:
                cur.execute("DELETE FROM site_settings WHERE key = %s", (key,))
    conn.commit()


@pytest.fixture(scope="module")
def scenario(client, admin_user, user_factory, warranty_factory):
    owner = user_factory()
    other = user_factory()
    r = warranty_factory(owner["headers"], product_name="DebugViewWidget")
    assert r.status_code == 201, r.get_data(as_text=True)
    return SimpleNamespace(
        admin=admin_user["headers"],
        owner=owner["headers"],
        other=other["headers"],
        wid=r.get_json()["id"],
    )


def test_non_owner_global_view_on(client, scenario, _global_view):
    _global_view("true", "false")
    r = client.get(f"/api/debug/warranty/{scenario.wid}", headers=scenario.other)
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert body["product_name"] == "DebugViewWidget"
    assert "serial_numbers" in body and "tags" in body


def test_non_owner_global_view_off(client, scenario, _global_view):
    _global_view("false", "false")
    r = client.get(f"/api/debug/warranty/{scenario.wid}", headers=scenario.other)
    assert r.status_code == 404


def test_non_owner_global_view_admin_only(client, scenario, _global_view):
    _global_view("true", "true")
    r = client.get(f"/api/debug/warranty/{scenario.wid}", headers=scenario.other)
    assert r.status_code == 404


def test_owner_with_global_view_off(client, scenario, _global_view):
    _global_view("false", "false")
    r = client.get(f"/api/debug/warranty/{scenario.wid}", headers=scenario.owner)
    assert r.status_code == 200


def test_admin_with_global_view_off(client, scenario, _global_view):
    _global_view("false", "false")
    r = client.get(f"/api/debug/warranty/{scenario.wid}", headers=scenario.admin)
    assert r.status_code == 200


def test_unauthenticated(client, scenario):
    r = client.get(f"/api/debug/warranty/{scenario.wid}")
    assert r.status_code == 401


def test_missing_warranty_global_view_on(client, scenario, _global_view):
    _global_view("true", "false")
    r = client.get("/api/debug/warranty/999999", headers=scenario.other)
    assert r.status_code == 404


def test_missing_global_view_rows_fail_closed(
        client, scenario, _global_view, db_connection):
    _global_view("true", "false")
    with db_connection.cursor() as cur:
        cur.execute(
            "DELETE FROM site_settings "
            "WHERE key IN ('global_view_enabled', 'global_view_admin_only')"
        )
    db_connection.commit()

    r = client.get(
        f"/api/debug/warranty/{scenario.wid}", headers=scenario.other)
    assert r.status_code == 404
    r = client.get("/api/warranties/global", headers=scenario.other)
    assert r.status_code == 403


def test_missing_admin_only_row_fails_closed_for_non_admin(
        client, scenario, _global_view, db_connection):
    _global_view("true", "false")
    with db_connection.cursor() as cur:
        cur.execute(
            "DELETE FROM site_settings WHERE key = 'global_view_admin_only'")
    db_connection.commit()

    r = client.get(
        f"/api/debug/warranty/{scenario.wid}", headers=scenario.other)
    assert r.status_code == 404
    r = client.get("/api/warranties/global", headers=scenario.other)
    assert r.status_code == 403


def test_admin_settings_do_not_resurrect_missing_global_view_rows(
        client, scenario, _global_view, db_connection):
    _global_view("true", "false")
    with db_connection.cursor() as cur:
        cur.execute(
            "DELETE FROM site_settings "
            "WHERE key IN ('global_view_enabled', 'global_view_admin_only')"
        )
    db_connection.commit()

    r = client.get("/api/admin/settings", headers=scenario.admin)
    assert r.status_code == 200, r.get_data(as_text=True)
    settings = r.get_json()
    assert settings["global_view_enabled"] == "false"
    assert settings["global_view_admin_only"] == "true"


def test_null_or_malformed_admin_only_setting_fails_closed_for_non_admin(
        client, scenario, _global_view, db_connection):
    _global_view("true", "false")
    for bad_value in (None, "", "1", "yes", "invalid"):
        with db_connection.cursor() as cur:
            cur.execute(
                "UPDATE site_settings SET value = %s WHERE key = 'global_view_admin_only'",
                (bad_value,),
            )
        db_connection.commit()

        r_dbg = client.get(
            f"/api/debug/warranty/{scenario.wid}", headers=scenario.other)
        assert r_dbg.status_code == 404, (bad_value, r_dbg.status_code)
        r_glob = client.get("/api/warranties/global", headers=scenario.other)
        assert r_glob.status_code == 403, (bad_value, r_glob.status_code)
        r_stat = client.get("/api/settings/global-view-status", headers=scenario.other)
        assert r_stat.status_code == 200
        assert r_stat.get_json()["enabled"] is False


def test_check_global_view_access_fails_closed_on_cursor_error():
    from backend.db_handler import check_global_view_access

    class _BrokenCursor:
        def execute(self, *_args, **_kwargs):
            raise RuntimeError("site_settings unreadable")

    denied_non_admin = check_global_view_access(False, cur=_BrokenCursor())
    denied_admin = check_global_view_access(True, cur=_BrokenCursor())
    assert denied_non_admin is not None and denied_non_admin[1] == 403
    assert denied_admin is not None and denied_admin[1] == 403
