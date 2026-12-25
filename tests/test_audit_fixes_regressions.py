"""Security audit regression tests covering findings F-01 through F-18."""
import io
import json
import logging
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND = REPO_ROOT / "frontend"
PDF_BYTES = b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n"


def _strict_json_loads(raw_text):
    def _reject_constant(val):
        raise ValueError(f"Non-standard JSON constant: {val}")

    return json.loads(raw_text, parse_constant=_reject_constant)


# ---------------------------------------------------------------------------
# F-01: Container log/runtime ownership and logrotate privilege boundary
# ---------------------------------------------------------------------------

def test_f01_dockerfile_and_logrotate_permissions():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    logrotate = (REPO_ROOT / "Docker" / "logrotate-nginx").read_text(encoding="utf-8")

    # /var/log/supervisor, /var/log/nginx, and /run/nginx must not be chowned to warracker
    assert "chown -R warracker:warracker /var/log/supervisor" not in dockerfile
    assert "chown -R warracker:warracker /var/log/nginx" not in dockerfile
    assert "chown -R warracker:warracker /run/nginx" not in dockerfile
    assert "chown -R root:adm /var/log/nginx" in dockerfile
    assert "chown -R root:root /app /var/www/html /run/nginx-init /var/log/supervisor /run/nginx" in dockerfile

    # logrotate must enforce root:adm and never create root-rotated logs owned by warracker
    assert "su root adm" in logrotate
    assert "warracker warracker" not in logrotate
    assert "create 0640 www-data adm" in logrotate


# ---------------------------------------------------------------------------
# F-02: Non-finite / out-of-range purchase_price rejection & legacy NaN guard
# ---------------------------------------------------------------------------

def test_f02_purchase_price_validation_and_legacy_nan_serialization(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    user = user_factory()

    # Create endpoint rejects NaN, Infinity, -Infinity, negative, and >= 1e8
    for bad_price in ("NaN", "nan", "Infinity", "-Infinity", "inf", "-1", "100000000"):
        r = warranty_factory(
            user["headers"],
            product_name=f"BadPrice-{bad_price}",
            purchase_price=bad_price,
        )
        assert r.status_code == 400, f"POST accepted invalid purchase_price={bad_price!r}"

    # Valid warranty creation works
    r_ok = warranty_factory(
        user["headers"],
        product_name="FinitePriceItem",
        purchase_price="199.95",
    )
    assert r_ok.status_code == 201
    wid = r_ok.get_json()["id"]

    try:
        # Update endpoint rejects non-finite and out-of-range prices
        for bad_price in ("NaN", "Infinity", "-Infinity", "-5", "100000000"):
            r_upd = client.put(
                f"/api/warranties/{wid}",
                headers=user["headers"],
                data={
                    "product_name": "FinitePriceItem",
                    "purchase_date": "2025-01-01",
                    "exact_expiration_date": "2027-01-01",
                    "purchase_price": bad_price,
                },
            )
            assert r_upd.status_code == 400, f"PUT accepted invalid purchase_price={bad_price!r}"

        # CSV import rejects NaN and Infinity rows cleanly
        csv_body = (
            "ProductName,PurchaseDate,ExpirationDate,IsLifetime,PurchasePrice\n"
            "NanCsvItem,2025-01-01,2027-01-01,false,NaN\n"
            "InfCsvItem,2025-01-01,2027-01-01,false,Infinity\n"
        )
        r_csv = client.post(
            "/api/warranties/import",
            headers=user["headers"],
            data={"csv_file": (io.BytesIO(csv_body.encode("utf-8")), "bad_prices.csv")},
            content_type="multipart/form-data",
        )
        assert r_csv.status_code == 400
        csv_payload = r_csv.get_json()
        assert csv_payload["success_count"] == 0
        assert csv_payload["failure_count"] == 2

        # Simulate a legacy NaN stored directly in PostgreSQL NUMERIC(10,2)
        with db_connection, db_connection.cursor() as cur:
            cur.execute(
                "UPDATE warranties SET purchase_price = 'NaN'::numeric WHERE id = %s",
                (wid,),
            )

        # All JSON-returning warranty and statistics endpoints must emit strict RFC 8259 JSON
        for url, hdrs in (
            ("/api/warranties", user["headers"]),
            (f"/api/warranties/{wid}", user["headers"]),
            ("/api/admin/warranties", admin_user["headers"]),
            ("/api/statistics", user["headers"]),
            ("/api/statistics/global", admin_user["headers"]),
        ):
            resp = client.get(url, headers=hdrs)
            assert resp.status_code == 200, f"{url} returned {resp.status_code}"
            parsed = _strict_json_loads(resp.get_data(as_text=True))
            if url == f"/api/warranties/{wid}":
                assert parsed["purchase_price"] is None
            elif url == "/api/warranties":
                match = [w for w in parsed if w["id"] == wid]
                assert match and match[0]["purchase_price"] is None
    finally:
        client.delete(f"/api/warranties/{wid}", headers=user["headers"])


# ---------------------------------------------------------------------------
# F-03: ProxyFix x_for depth configuration & nginx TRUSTED_PROXY_IPS
# ---------------------------------------------------------------------------

def test_f03_proxy_fix_depth_and_nginx_trusted_proxies(monkeypatch):
    from backend import _proxy_fix_x_for

    monkeypatch.delenv("PROXY_FIX_X_FOR", raising=False)
    assert _proxy_fix_x_for() == 1

    monkeypatch.setenv("PROXY_FIX_X_FOR", "0")
    assert _proxy_fix_x_for() == 0

    monkeypatch.setenv("PROXY_FIX_X_FOR", "3")
    assert _proxy_fix_x_for() == 3

    monkeypatch.setenv("PROXY_FIX_X_FOR", "99")
    assert _proxy_fix_x_for() == 10

    monkeypatch.setenv("PROXY_FIX_X_FOR", "-5")
    assert _proxy_fix_x_for() == 0

    monkeypatch.setenv("PROXY_FIX_X_FOR", "not-a-number")
    assert _proxy_fix_x_for() == 1

    nginx_conf = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    entrypoint = (REPO_ROOT / "Docker" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "__NGINX_REAL_IP_CONFIG__" in nginx_conf
    assert "TRUSTED_PROXY_IPS" in entrypoint
    assert "set_real_ip_from" in entrypoint
    assert "real_ip_recursive on" in entrypoint


# ---------------------------------------------------------------------------
# F-04: Cross-worker OIDC & Apprise configuration version synchronization
# ---------------------------------------------------------------------------

def test_f04_oidc_and_apprise_multiworker_config_sync(
    app, client, admin_user, db_connection, monkeypatch
):
    from backend import apprise_handler as apprise_mod
    from backend import oidc_handler as oidc_mod

    try:
        # 1. Updating OIDC settings increments oidc_config_version and hides internal keys
        r = client.put(
            "/api/admin/settings",
            headers=admin_user["headers"],
            json={
                "oidc_enabled": "false",
                "oidc_issuer_url": "https://issuer.example.test",
            },
        )
        assert r.status_code == 200

        settings_resp = client.get("/api/admin/settings", headers=admin_user["headers"])
        assert settings_resp.status_code == 200
        settings_json = settings_resp.get_json()
        assert "oidc_config_version" not in settings_json
        assert "apprise_config_version" not in settings_json

        with db_connection.cursor() as cur:
            cur.execute("SELECT value FROM site_settings WHERE key = 'oidc_config_version'")
            oidc_ver = cur.fetchone()[0]
        assert oidc_ver

        called = []
        monkeypatch.setattr(oidc_mod, "_last_oidc_config_version", "stale-version")
        monkeypatch.setattr(
            oidc_mod,
            "init_oidc_client",
            lambda a, get_conn, rel_conn: called.append(a),
        )
        with app.app_context():
            oidc_mod.ensure_oidc_client_current()
        assert len(called) == 1

        # 2. Updating Apprise settings increments apprise_config_version and triggers reload
        r_ap = client.put(
            "/api/admin/settings",
            headers=admin_user["headers"],
            json={
                "apprise_enabled": "false",
                "apprise_urls": "",
            },
        )
        assert r_ap.status_code == 200

        with db_connection.cursor() as cur:
            cur.execute("SELECT value FROM site_settings WHERE key = 'apprise_config_version'")
            ap_ver = cur.fetchone()[0]
        assert ap_ver

        handler = apprise_mod.apprise_handler
        monkeypatch.setattr(handler, "_last_config_version", "stale-apprise-version")
        reloads = []
        orig_load = handler._load_configuration
        monkeypatch.setattr(handler, "_load_configuration", lambda: (reloads.append(1), orig_load()))
        handler._ensure_config_current()
        assert len(reloads) == 1
        assert handler._last_config_version == ap_ver
    finally:
        client.put(
            "/api/admin/settings",
            headers=admin_user["headers"],
            json={
                "oidc_enabled": "false",
                "oidc_issuer_url": "",
                "apprise_enabled": "false",
                "apprise_urls": "",
            },
        )


# ---------------------------------------------------------------------------
# F-05: Admin URL scheme validation and frontend Paperless URL guard
# ---------------------------------------------------------------------------

def test_f05_admin_url_schemes_and_paperless_guard(client, admin_user, monkeypatch):
    # Admin settings reject non-HTTP(S) schemes for paperless_url, email_base_url, oidc_issuer_url
    for field in ("paperless_url", "email_base_url", "oidc_issuer_url"):
        for bad_url in ("javascript:alert(1)", "data:text/html,hi", "file:///etc/passwd", "ftp://example.com"):
            r = client.put(
                "/api/admin/settings",
                headers=admin_user["headers"],
                json={field: bad_url},
            )
            assert r.status_code == 400, f"{field}={bad_url!r} should be rejected"

    # Legacy non-HTTP paperless_url is rejected at GET /api/paperless/url
    from backend import file_routes as file_mod
    from backend.paperless_handler import PaperlessHandler

    legacy_handler = PaperlessHandler("javascript:alert(1)", "tok")
    monkeypatch.setattr(file_mod, "get_paperless_handler", lambda conn: legacy_handler)
    r_url = client.get("/api/paperless/url", headers=admin_user["headers"])
    assert r_url.status_code == 400
    assert r_url.get_json()["success"] is False

    # Frontend paperless.js validates http:/https: protocol and opens external tabs with noopener,noreferrer
    paperless_js = (FRONTEND / "js" / "components" / "paperless.js").read_text(encoding="utf-8")
    assert "function isSafeHttpUrl(" in paperless_js
    assert "parsed.protocol === 'http:' || parsed.protocol === 'https:'" in paperless_js
    assert "'noopener,noreferrer'" in paperless_js

    node = shutil.which("node")
    if node is not None:
        check = subprocess.run(
            [
                node,
                "--input-type=module",
                "-e",
                (
                    "globalThis.window = { location: { origin: 'http://localhost' }, open: () => null, "
                    "fetch: async () => ({ ok: false }) };"
                    "globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };"
                    "globalThis.document = { getElementById: () => null, querySelector: () => null, "
                    "querySelectorAll: () => [], addEventListener: () => {} };"
                    "const mod = await import('./frontend/js/components/paperless.js');"
                    "if (typeof mod.openPaperlessDocument !== 'function') throw new Error('missing export');"
                ),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert check.returncode == 0, check.stderr


# ---------------------------------------------------------------------------
# F-06: Cloud metadata / link-local SSRF & redirect protections
# ---------------------------------------------------------------------------

def test_f06_metadata_ssrf_and_redirect_hardening(client, admin_user, monkeypatch):
    from backend import oidc_handler as oidc_mod
    from backend.paperless_handler import PaperlessHandler
    from backend.utils import validate_admin_http_url, validate_apprise_url_safe

    blocked_http = [
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://[fe80::1]/",
        "http://[fd00:ec2::254]/",
        "http://[::ffff:169.254.169.254]/",
        "http://[64:ff9b::169.254.169.254]/",
        "http://metadata.google.internal/",
        "http://metadata.goog/",
    ]
    for url in blocked_http:
        with pytest.raises(ValueError):
            validate_admin_http_url(url, "Test URL")

    # Self-hosted LAN and localhost integrations remain permitted
    for ok_url in (
        "http://127.0.0.1:8000",
        "http://192.168.1.50:8000",
        "http://10.0.0.5:8080",
        "https://paperless.example.com",
    ):
        assert validate_admin_http_url(ok_url, "Test URL") == ok_url

    # Apprise validation blocks file:// and cloud metadata while allowing localhost webhooks
    for bad_apprise in (
        "file:///etc/passwd",
        "json://169.254.169.254/latest/meta-data/",
        "json://[fd00:ec2::254]/latest/meta-data/",
        "xml://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(ValueError):
            validate_apprise_url_safe(bad_apprise)
    assert validate_apprise_url_safe("json://127.0.0.1:8931/hook") == "json://127.0.0.1:8931/hook"

    # API routes reject metadata URLs
    assert client.put(
        "/api/admin/settings",
        headers=admin_user["headers"],
        json={"paperless_url": "http://169.254.169.254"},
    ).status_code == 400
    assert client.put(
        "/api/admin/settings",
        headers=admin_user["headers"],
        json={"oidc_issuer_url": "http://metadata.google.internal"},
    ).status_code == 400
    assert client.put(
        "/api/admin/settings",
        headers=admin_user["headers"],
        json={"apprise_urls": "json://169.254.169.254/hook"},
    ).status_code == 400
    assert client.post(
        "/api/paperless/test",
        headers=admin_user["headers"],
        json={"url": "http://169.254.169.254", "token": "secret"},
    ).status_code == 400
    assert client.post(
        "/api/admin/apprise/test",
        headers=admin_user["headers"],
        json={"test_url": "json://169.254.169.254/hook"},
    ).status_code == 400
    assert client.post(
        "/api/admin/apprise/send-custom",
        headers=admin_user["headers"],
        json={"urls": ["file:///etc/passwd"], "title": "Test", "body": "Body"},
    ).status_code == 400

    # PaperlessHandler.test_connection does not echo raw redirect Location URLs
    fake_redirect = MagicMock(
        status_code=302,
        headers={"Location": "http://internal-only.corp/secret-path"},
        reason="Found",
    )
    handler = PaperlessHandler("http://paperless.local:8000", "tok")
    monkeypatch.setattr(handler.session, "request", lambda *a, **kw: fake_redirect)
    ok, msg = handler.test_connection()
    assert ok is False
    assert "internal-only.corp" not in msg
    assert "secret-path" not in msg

    # OIDC PKCE discovery blocks metadata hosts without calling requests.get and disables redirects
    called_urls = []

    def _fake_oidc_get(url, **kwargs):
        called_urls.append((url, kwargs))
        return MagicMock(status_code=302, headers={"Location": "http://169.254.169.254/"})

    monkeypatch.setattr(oidc_mod.requests, "get", _fake_oidc_get)
    assert oidc_mod._provider_supports_pkce("http://169.254.169.254") is False
    assert called_urls == []

    assert oidc_mod._provider_supports_pkce("https://idp.example.test") is False
    assert len(called_urls) == 1
    assert called_urls[0][1].get("allow_redirects") is False


# ---------------------------------------------------------------------------
# F-07: Orphaned file cleanup on failed add_warranty and backup ZIP overwrite
# ---------------------------------------------------------------------------

def test_f07_upload_cleanup_on_add_failure_and_backup_overwrite(
    client, user_factory, db_connection
):
    user = user_factory()
    upload_dir = os.environ["UPLOAD_FOLDER"]

    # 1. Failed add_warranty after saving invoice must remove the saved invoice from disk
    before_files = set(os.listdir(upload_dir))
    r_fail = client.post(
        "/api/warranties",
        headers=user["headers"],
        data={
            "product_name": "OrphanCheck",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
            "invoice": (io.BytesIO(PDF_BYTES), "orphan_inv.pdf"),
            "product_photo": (io.BytesIO(b"not-an-image"), "bad.exe"),
        },
        content_type="multipart/form-data",
    )
    assert r_fail.status_code == 400
    after_files = set(os.listdir(upload_dir))
    assert after_files == before_files, f"Leaked orphaned files: {after_files - before_files}"

    # 2. Backup ZIP overwrite replacing a local invoice deletes the replaced unreferenced file
    r_create = client.post(
        "/api/warranties",
        headers=user["headers"],
        data={
            "product_name": "BackupReplaceTarget",
            "purchase_date": "2025-02-01",
            "exact_expiration_date": "2027-02-01",
            "invoice": (io.BytesIO(PDF_BYTES), "old_inv.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert r_create.status_code == 201
    wid = r_create.get_json()["id"]

    try:
        with db_connection.cursor() as cur:
            cur.execute("SELECT invoice_path FROM warranties WHERE id = %s", (wid,))
            old_inv_rel = cur.fetchone()[0]
        old_inv_disk = os.path.join(upload_dir, os.path.basename(old_inv_rel))
        assert os.path.exists(old_inv_disk)

        zip_buf = io.BytesIO()
        csv_content = (
            "ProductName,PurchaseDate,ExpirationDate,IsLifetime,WarrantyDurationYears,"
            "WarrantyDurationMonths,WarrantyDurationDays,PurchasePrice,Currency,Vendor,"
            "WarrantyType,ModelNumber,SerialNumber,ProductURL,Tags,Notes\n"
            "BackupReplaceTarget,2025-02-01,2027-02-01,FALSE,2,0,0,100.00,USD,Acme,"
            "Manufacturer,,,,,\n"
        )
        manifest = {
            "format": "warracker-backup-zip",
            "version": 1,
            "warranties": [{"csv_row_number": 2, "source_warranty_id": 101}],
            "documents": [
                {
                    "warranty_id": 101,
                    "document_type": "invoice",
                    "zip_path": "documents/new_inv.pdf",
                    "original_filename": "new_inv.pdf",
                }
            ],
            "claims": [],
            "external_documents": [],
        }
        with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("warranties.csv", csv_content)
            zf.writestr("manifest.json", json.dumps(manifest))
            zf.writestr("documents/new_inv.pdf", PDF_BYTES + b"%new")
        zip_buf.seek(0)

        r_imp = client.post(
            "/api/warranties/import/backup",
            headers=user["headers"],
            data={
                "backup_file": (zip_buf, "backup.zip"),
                "default_duplicate_action": "overwrite",
            },
            content_type="multipart/form-data",
        )
        assert r_imp.status_code == 200, r_imp.get_data(as_text=True)

        with db_connection.cursor() as cur:
            cur.execute("SELECT invoice_path FROM warranties WHERE id = %s", (wid,))
            new_inv_rel = cur.fetchone()[0]
        assert new_inv_rel != old_inv_rel
        new_inv_disk = os.path.join(upload_dir, os.path.basename(new_inv_rel))
        assert os.path.exists(new_inv_disk)
        assert not os.path.exists(old_inv_disk), "Old replaced invoice file was leaked on disk"
    finally:
        client.delete(f"/api/warranties/{wid}", headers=user["headers"])


# ---------------------------------------------------------------------------
# F-09 & F-10: serve_frontend safe_join, Cache-Control no-store, SW & reset page
# ---------------------------------------------------------------------------

def test_f09_and_f10_frontend_serving_caching_and_reset_scrubbing(monkeypatch):
    from backend import create_app

    init_src = (REPO_ROOT / "backend" / "__init__.py").read_text(encoding="utf-8")
    safe_join_pos = init_src.index("safe_join(frontend_dir, path)")
    isfile_pos = init_src.index("os.path.isfile(safe_full)", safe_join_pos)
    assert safe_join_pos < isfile_pos

    # Exercise DISABLE_NGINX=true serve_frontend directly against frontend/
    monkeypatch.setenv("DISABLE_NGINX", "true")
    monkeypatch.setenv("FRONTEND_DIR", str(FRONTEND))
    standalone_app = create_app("testing")
    standalone_client = standalone_app.test_client()

    # Traversal probes never leak host file existence and return identical index.html fallback
    r_etc = standalone_client.get("/..%2f..%2fetc/passwd")
    r_missing = standalone_client.get("/..%2f..%2fetc/definitely-missing-file-xyz")
    assert r_etc.status_code == 200
    assert r_missing.status_code == 200
    assert r_etc.data == r_missing.data

    # Sensitive auth/reset HTML pages get no-store from Flask fallback
    for page in ("/reset-password.html", "/auth-redirect.html"):
        r_page = standalone_client.get(page)
        assert r_page.status_code == 200
        assert "no-store" in (r_page.headers.get("Cache-Control") or "").lower()

    # nginx.conf sets no-store for reset-password.html and auth-redirect.html
    nginx_conf = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    assert '"~^/(reset-password|auth-redirect)\\.html$" "no-cache, no-store, must-revalidate"' in nginx_conf

    # sw.js excludes sensitive auth/reset documents and query-bearing document URLs
    sw_js = (FRONTEND / "sw.js").read_text(encoding="utf-8")
    assert "'/reset-password.html'" in sw_js
    assert "'/auth-redirect.html'" in sw_js
    assert "!requestUrl.search" in sw_js

    # reset-password.html scrubs ?token= from URL history and removes dev_reset_link read fallback
    reset_html = (FRONTEND / "reset-password.html").read_text(encoding="utf-8")
    assert "window.history.replaceState" in reset_html
    assert "localStorage.getItem('dev_reset_link')" not in reset_html


# ---------------------------------------------------------------------------
# F-11: Uniform 404 message on GET claim documents
# ---------------------------------------------------------------------------

def test_f11_claim_documents_uniform_404(client, user_factory, warranty_factory):
    owner = user_factory()
    other = user_factory()

    r_w = warranty_factory(owner["headers"], product_name="ClaimOracleCheck")
    assert r_w.status_code == 201
    wid = r_w.get_json()["id"]

    try:
        r_c = client.post(
            f"/api/warranties/{wid}/claims",
            headers=owner["headers"],
            json={"claim_date": "2025-03-01", "status": "Submitted", "description": "Screen issue"},
        )
        assert r_c.status_code == 201
        cid = r_c.get_json()["id"]

        r_foreign = client.get(
            f"/api/warranties/{wid}/claims/{cid}/documents",
            headers=other["headers"],
        )
        r_missing = client.get(
            f"/api/warranties/{wid}/claims/99999999/documents",
            headers=other["headers"],
        )
        assert r_foreign.status_code == 404
        assert r_missing.status_code == 404
        assert r_foreign.get_json() == r_missing.get_json()
    finally:
        client.delete(f"/api/warranties/{wid}", headers=owner["headers"])


# ---------------------------------------------------------------------------
# F-12: Apprise admin-only scope fails closed when primary admin is absent
# ---------------------------------------------------------------------------

def test_f12_apprise_admin_scope_fails_closed(app, client, admin_user, monkeypatch):
    from backend import admin_routes as admin_mod
    from backend import notifications as notif_mod
    from backend.apprise_handler import apprise_handler
    from backend.db_handler import get_db_connection, release_db_connection

    sent_calls = []
    monkeypatch.setattr(apprise_handler, "reload_configuration", lambda: None)
    monkeypatch.setattr(apprise_handler, "is_available", lambda: True)
    monkeypatch.setattr(
        apprise_handler,
        "send_expiration_notifications",
        lambda eligible_user_ids=None: (
            sent_calls.append(eligible_user_ids),
            {"sent": 0 if eligible_user_ids == [] else 1, "errors": 0},
        )[1],
    )
    monkeypatch.setattr(notif_mod, "find_primary_admin_user_id", lambda cur: None)
    monkeypatch.setattr(admin_mod, "find_primary_admin_user_id", lambda cur: None)

    try:
        r_set = client.put(
            "/api/admin/settings",
            headers=admin_user["headers"],
            json={"apprise_warranty_scope": "admin"},
        )
        assert r_set.status_code == 200

        # 1. Scheduled Apprise path returns early without claiming or sending when admin lookup is None
        filter_called = []
        monkeypatch.setattr(
            notif_mod,
            "filter_to_due_thresholds",
            lambda *a, **kw: (filter_called.append(1), [])[1],
        )
        with app.app_context():
            app.config["APPRISE_HANDLER"] = apprise_handler
            notif_mod.process_apprise_notifications(
                all_warranties=[{"warranty_id": 1, "user_id": 999, "product_name": "OtherUserItem"}],
                eligible_user_ids={999},
                is_manual=False,
                get_db_connection=get_db_connection,
                release_db_connection=release_db_connection,
            )
        assert filter_called == [], "Scheduled Apprise path failed open when primary admin was missing"

        # 2. Manual admin trigger passes eligible_user_ids=[] (not None) when admin lookup is None
        r_trig = client.post(
            "/api/admin/apprise/send-expiration",
            headers=admin_user["headers"],
        )
        assert r_trig.status_code == 200
        assert sent_calls == [[]], f"Expected fail-closed eligible_user_ids=[], got {sent_calls}"
        assert r_trig.get_json()["results"]["sent"] == 0
    finally:
        client.put(
            "/api/admin/settings",
            headers=admin_user["headers"],
            json={"apprise_warranty_scope": "all"},
        )


# ---------------------------------------------------------------------------
# F-14: Secondary per-IP rate limit on password reset requests
# ---------------------------------------------------------------------------

def test_f14_password_reset_per_ip_rate_limit(client, user_factory, db_connection, monkeypatch):
    from backend import auth_routes as auth_mod
    from backend.rate_limit import RESET_IP_MAX_REQUESTS

    target = user_factory()
    target_email = f"{target['username']}@test.local"
    monkeypatch.setattr(auth_mod, "send_password_reset_email", lambda *a, **kw: True)

    env = {"REMOTE_ADDR": "198.51.100.77"}
    for i in range(RESET_IP_MAX_REQUESTS):
        r = client.post(
            "/api/auth/password/reset-request",
            json={"email": f"nonexistent-{i}@test.local"},
            environ_base=env,
        )
        assert r.status_code == 200

    # Once IP budget is exhausted, a real user's email from the same IP gets generic 200
    # without minting a reset token in the DB.
    r_capped = client.post(
        "/api/auth/password/reset-request",
        json={"email": target_email},
        environ_base=env,
    )
    assert r_capped.status_code == 200

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM password_reset_tokens prt "
            "JOIN users u ON u.id = prt.user_id WHERE u.username = %s",
            (target["username"],),
        )
        assert cur.fetchone()[0] == 0


# ---------------------------------------------------------------------------
# F-15: HTML escaping in password reset and email-change emails
# ---------------------------------------------------------------------------

def test_f15_auth_emails_html_escape(app, monkeypatch):
    from backend import auth_routes as auth_mod

    captured = []
    monkeypatch.setattr(
        auth_mod,
        "send_html_email",
        lambda to, subj, body: captured.append((to, subj, body)),
    )

    with app.app_context():
        auth_mod.send_password_reset_email(
            "user@example.test",
            'https://example.test/reset-password.html?token=abc"><img src=x>',
        )
        auth_mod.send_email_change_notice(
            "old@example.test",
            'new+<script>alert(1)</script>@example.test',
        )

    assert len(captured) == 2
    reset_body = captured[0][2]
    assert '"><img' not in reset_body
    assert "&quot;&gt;&lt;img" in reset_body

    change_body = captured[1][2]
    assert "<script>" not in change_body
    assert "&lt;script&gt;" in change_body


# ---------------------------------------------------------------------------
# F-17: OCR regex linear-time safety on repetitive '@' input
# ---------------------------------------------------------------------------

def test_f17_invoice_ocr_no_redos():
    from backend.invoice_ocr import _URL_OR_EMAIL_RE, parse_invoice_text

    # Disjoint classes still match legitimate emails/URLs
    assert _URL_OR_EMAIL_RE.search("support@acme-store.co.uk") is not None
    assert _URL_OR_EMAIL_RE.search("https://example.com/orders") is not None

    # Adversarial long '@' line completes quickly without catastrophic backtracking
    adversarial = ("@" * 3000) + "\nAcme UltraBook Pro 15\nTotal: $1299.00\n"
    start = time.monotonic()
    parsed = parse_invoice_text(adversarial)
    elapsed = time.monotonic() - start
    assert elapsed < 0.25, f"OCR parsing stalled for {elapsed:.3f}s"
    assert parsed["fields"]["purchase_price"] == 1299.0


# ---------------------------------------------------------------------------
# F-18: update_warranty must not log raw SQL parameter values at INFO level
# ---------------------------------------------------------------------------

def test_f18_update_warranty_no_sql_param_info_logging(
    client, user_factory, warranty_factory, caplog
):
    user = user_factory()
    r_w = warranty_factory(user["headers"], product_name="LogRedactionItem")
    assert r_w.status_code == 201
    wid = r_w.get_json()["id"]

    sentinel = "PRIVATE-NOTE-SENTINEL-98765"
    try:
        with caplog.at_level(logging.INFO, logger="backend.warranties_routes"):
            r_upd = client.put(
                f"/api/warranties/{wid}",
                headers=user["headers"],
                data={
                    "product_name": "LogRedactionItem",
                    "purchase_date": "2025-01-01",
                    "exact_expiration_date": "2027-01-01",
                    "notes": sentinel,
                },
            )
        assert r_upd.status_code == 200
        joined = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "Parameters:" not in joined
        assert sentinel not in joined
    finally:
        client.delete(f"/api/warranties/{wid}", headers=user["headers"])
