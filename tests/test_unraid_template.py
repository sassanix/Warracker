"""Validation for Unraid Community Apps XML templates and blank URL env vars.

Unraid only substitutes [IP] and [PORT:<container_port>] inside <WebUI>, not
inside <Config Type="Variable">, and passes blank template variables as
`-e VAR=""`. These tests keep unraid/warracker.xml, ca_profile.xml, and
backend URL fallbacks working cleanly for Unraid installs.
"""
import os
import re
import xml.etree.ElementTree as ET

from backend import notifications, oidc_handler, warranties_routes

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_PATH = os.path.join(REPO_ROOT, "unraid", "warracker.xml")
PROFILE_PATH = os.path.join(REPO_ROOT, "ca_profile.xml")


def test_unraid_xml_and_ca_profile_are_valid():
    template = ET.parse(TEMPLATE_PATH).getroot()
    assert template.tag == "Container"
    assert template.findtext("Name") == "Warracker"
    assert template.findtext("Repository")
    assert template.findtext("Overview")
    assert template.findtext("TemplateURL")

    profile = ET.parse(PROFILE_PATH).getroot()
    assert profile.tag == "CommunityApplications"
    assert (profile.findtext("Profile") or "").strip()


def test_unraid_webui_uses_container_target_port_and_variables_avoid_webui_macros():
    template = ET.parse(TEMPLATE_PATH).getroot()
    ports = [
        cfg for cfg in template.findall("Config")
        if cfg.attrib.get("Type") == "Port"
    ]
    assert ports, "Expected at least one Port config in unraid/warracker.xml"
    target_ports = {cfg.attrib.get("Target") for cfg in ports}

    webui = (template.findtext("WebUI") or "").strip()
    match = re.search(r"\[PORT:(\d+)\]", webui)
    assert match, f"Expected [PORT:<container_port>] in <WebUI>, got {webui!r}"
    assert match.group(1) in target_ports, (
        f"<WebUI> references [PORT:{match.group(1)}], but container Target ports are {sorted(target_ports)}"
    )

    variables = {
        cfg.attrib.get("Target"): cfg
        for cfg in template.findall("Config")
        if cfg.attrib.get("Type") == "Variable"
    }
    for name, cfg in variables.items():
        for value in (cfg.attrib.get("Default", ""), cfg.text or ""):
            assert "[IP]" not in value and "[PORT:" not in value, (
                f"Variable {name} contains unexpanded Unraid WebUI macro: {value!r}"
            )

    assert variables["FRONTEND_URL"].attrib.get("Default") == ""
    assert (variables["FRONTEND_URL"].text or "") == ""
    assert variables["APP_BASE_URL"].attrib.get("Default") == ""
    assert (variables["APP_BASE_URL"].text or "") == ""
    assert variables["OCR_LANGUAGES"].attrib.get("Default") == "eng"
    assert variables["OCR_LANGUAGES"].text == "eng"


def test_blank_url_env_vars_fall_back_cleanly(app, monkeypatch):
    """Empty FRONTEND_URL / APP_BASE_URL (as Docker/Unraid pass for blank fields) act as unset."""
    monkeypatch.setenv("FRONTEND_URL", "")
    monkeypatch.setenv("APP_BASE_URL", "   ")

    # OIDC frontend base URL falls back to same-origin relative redirects instead of broken URLs.
    with app.app_context():
        app.config.pop("APP_BASE_URL", None)
        assert oidc_handler._frontend_base_url() == ""
        monkeypatch.setenv("APP_BASE_URL", "https://warracker.lan.example/")
        assert oidc_handler._frontend_base_url() == "https://warracker.lan.example"

    # Notification email base URL falls back to site_settings when APP_BASE_URL is blank.
    monkeypatch.setenv("APP_BASE_URL", "")
    monkeypatch.setattr(
        notifications, "get_site_setting",
        lambda key, default=None: "https://warracker.settings.example/" if key == "email_base_url" else default,
    )
    assert notifications._resolve_email_base_url() == "https://warracker.settings.example"

    # QR / single-export base URL falls back to LAN request.host_url when env vars are blank.
    with app.test_request_context("/api/warranties/1/qr", base_url="http://192.168.1.50:8005"):
        assert warranties_routes._single_export_base_url() == "http://192.168.1.50:8005"


def test_blank_app_base_url_password_reset_uses_site_setting(
    client, admin_user, user_factory, db_connection, monkeypatch
):
    """When APP_BASE_URL is blank (Unraid default), password reset emails use site_settings."""
    from backend import auth_routes

    sent_links = []
    monkeypatch.setenv("APP_BASE_URL", "")
    monkeypatch.setattr(
        auth_routes, "send_password_reset_email",
        lambda recipient, link: sent_links.append((recipient, link)) or True,
    )

    user = user_factory()
    email = f"{user['username']}@test.local"
    with db_connection, db_connection.cursor() as cur:
        cur.execute("SELECT value FROM site_settings WHERE key = 'email_base_url'")
        prev = cur.fetchone()
        cur.execute(
            "INSERT INTO site_settings (key, value) VALUES ('email_base_url', %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            ("https://warracker.unraid.test/",),
        )

    try:
        # Patch Thread so the async email dispatch completes synchronously in the test.
        class _SyncThread:
            def __init__(self, target=None, daemon=None):
                self._target = target

            def start(self):
                if self._target:
                    self._target()

        monkeypatch.setattr(auth_routes.threading, "Thread", _SyncThread)
        r = client.post("/api/auth/password/reset-request", json={"email": email})
        assert r.status_code == 200
        assert len(sent_links) == 1
        assert sent_links[0][0] == email
        assert sent_links[0][1].startswith("https://warracker.unraid.test/reset-password.html?token=")
    finally:
        with db_connection, db_connection.cursor() as cur:
            if prev is None:
                cur.execute("DELETE FROM site_settings WHERE key = 'email_base_url'")
            else:
                cur.execute(
                    "UPDATE site_settings SET value = %s WHERE key = 'email_base_url'",
                    (prev[0],),
                )

