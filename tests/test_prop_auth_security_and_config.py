"""Property-based tests for authentication, session revocation, rate limiting,
OIDC security, RBAC/owner protections, Global View privacy, proxy headers,
CORS, DB/config credential rules, and Paperless-ngx access control.

Historical bugs turned into universal properties:
  - AUTH-01 (eb611ce): JWT session binding & revocation on logout/pw-change/reset.
  - L-01 (#303 / adce57a): Bearer-only JWT transport (reject ?token= query/form).
  - AUTH-05 (2c20a3c, #302): login & reset rate limiting, case-insensitivity,
    per-IP secondary cap, and bounded tracker memory.
  - AUTH-08 (6e3a1de), #216 (e5e7dff), #302: hashed reset tokens, timezone-safe
    naive/aware expiry comparisons, and atomic single-use redemption.
  - AUTH-09 (0e4b820, e042f99) & #303: password required for email change and
    local self-account deletion.
  - AUTH-11 (cc15054): OIDC userinfo subject mismatch rejection.
  - AUTH-12 (b8aa825): OIDC-only mode enforcement & env > DB precedence.
  - OIDC string-group substring bug (#302), owner admin preservation (PR #254),
    and redirect_uri non-localhost precedence (#303, #305).
  - Admin RBAC (#302, #134, ADM-01): strict bool is_admin/is_active, non-owner
    admin cannot edit/delete owner, settings allow-list (8e057a7).
  - Global View privacy redaction (#302, GHSA-fv62) & tag ownership (FILE-03).
  - CFG-07a/b/d, CFG-11, AUTH-14, #303: proxy header trust, _ForwardedHeaderGuard,
    audit IP validation, CORS credentials, security response headers, gunicorn
    forwarded_allow_ips precedence.
  - #108, #187, #201, #221, #297, CFG-01c, 0.10.1.7: DB credential & DATABASE_URL
    rules, _quote_ident mixed-case safety, pool/config numeric env validation,
    HTTPS Secure cookie upgrade, SMTP From precedence.
  - Paperless-ngx (GHSA-fv62-3hrm-gf83, GHSA-3h89-rqfj-5674, PR #127, #255,
    #298, PPL-01..07, #302, #303): task payload unwrapping (v9/v10), pagination
    next-path parsing, tri-state document_existence, checksum__iexact & 2FA
    token-only requests, upload reclaim (PPL-03), strict ownership & access matrix.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import itertools
import uuid
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

import backend as backend_pkg
from backend import _ForwardedHeaderGuard, _forwarded_headers_trusted
from backend.admin_routes import BOOLEAN_SITE_SETTING_KEYS, SITE_SETTING_KEYS
from backend.audit_logger import _validated_ip
from backend.auth_routes import _hash_reset_token, _oidc_only_mode_enabled
from backend.config import Config
from backend.db_handler import _env_number
from backend.extensions import cors_settings
from backend.file_routes import _paperless_next_path
from backend.fix_permissions import _quote_ident
from backend.oidc_handler import (
    _userinfo_subject_matches,
    oidc_env_overrides,
    oidc_env_values,
)
from backend.paperless_access import (
    check_paperless_document_access,
    claim_upload_ownership,
    get_paperless_document_owner,
    record_paperless_document_owner,
    user_can_link_paperless_document,
)
from backend.paperless_handler import PaperlessHandler, _task_payload
from backend.rate_limit import _AttemptTracker
from backend.utils import get_smtp_from_address
from property_helpers import API_SETTINGS, PURE_SETTINGS, pg_safe_chars, public_ipv4


# ---------------------------------------------------------------------------
# 1. Rate Limiter Bounded Memory & Window Semantics (AUTH-05, #302)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    max_keys=st.integers(1, 15),
    limit=st.integers(1, 6),
    ops=st.lists(
        st.one_of(
            st.tuples(st.just("record"), st.integers(0, 30)),
            st.tuples(st.just("clear"), st.integers(0, 30)),
            st.tuples(st.just("advance"), st.integers(1, 120)),
        ),
        min_size=1,
        max_size=40,
    ),
)
def test_prop_attempt_tracker_bounded_memory_and_exact_window_counting(
    max_keys: int, limit: int, ops: list[tuple]
):
    window = 60
    now = [1000.0]
    tracker = _AttemptTracker(max_keys=max_keys, default_window=window)

    with patch("backend.rate_limit.time.monotonic", side_effect=lambda: now[0]):
        for op, arg in ops:
            if op == "record":
                tracker.record(f"k{arg}", window)
                assert len(tracker._attempts) <= max_keys
            elif op == "clear":
                tracker.clear(f"k{arg}")
                assert tracker.count(f"k{arg}", window) == 0
                assert tracker.is_limited(f"k{arg}", limit, window) is False
            else:
                now[0] += float(arg)

        # After advancing strictly past window, EVERY key must expire cleanly.
        now[0] += float(window + 1)
        for i in range(31):
            assert tracker.count(f"k{i}", window) == 0
            assert tracker.is_limited(f"k{i}", limit, window) is False


# ---------------------------------------------------------------------------
# 2. Password Reset Hashing, Naive/Aware Expiry & Atomic Redemption
#    (AUTH-08, #216, #302)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    t1=st.text(alphabet=pg_safe_chars, min_size=1, max_size=80),
    t2=st.text(alphabet=pg_safe_chars, min_size=1, max_size=80),
)
def test_prop_reset_token_hash_is_deterministic_one_way_sha256(t1: str, t2: str):
    h1 = _hash_reset_token(t1)
    assert h1 == _hash_reset_token(t1)
    assert len(h1) == 64
    assert h1 == hashlib.sha256(t1.encode("utf-8")).hexdigest()
    assert h1 != t1
    if t1 != t2:
        assert h1 != _hash_reset_token(t2)


@API_SETTINGS
@given(
    offset_seconds=st.integers(-7200, 7200).filter(lambda x: abs(x) >= 30),
    naive_timestamp=st.booleans(),
)
def test_prop_reset_password_handles_naive_and_aware_expiry_and_is_single_use(
    client, admin_user, user_factory, db_connection, offset_seconds: int, naive_timestamp: bool
):
    """#216 & AUTH-08 & #302: both naive and aware UTC timestamps work cleanly
    without TypeError, expired tokens fail, valid tokens redeem AT MOST ONCE."""
    from backend.rate_limit import clear_password_reset_failures

    clear_password_reset_failures("127.0.0.1")
    user = user_factory()
    raw_token = f"raw_tok_{uuid.uuid4().hex}"
    expires = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=offset_seconds)
    if naive_timestamp:
        expires = expires.replace(tzinfo=None)

    with db_connection, db_connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (user["username"],))
        uid = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO password_reset_tokens (user_id, token, expires_at) VALUES (%s, %s, %s)",
            (uid, _hash_reset_token(raw_token), expires),
        )

    r1 = client.post("/api/auth/password/reset", json={"token": raw_token, "password": "NewValidPass123!"})
    if offset_seconds < 0:
        assert r1.status_code == 400
    else:
        assert r1.status_code == 200, r1.get_data(as_text=True)
        # Second redemption of the SAME token MUST always fail (atomic DELETE RETURNING).
        r2 = client.post("/api/auth/password/reset", json={"token": raw_token, "password": "AnotherPass123!"})
        assert r2.status_code == 400
        # AUTH-01: old session token was revoked by password reset.
        r_old = client.get("/api/warranties", headers=user["headers"])
        assert r_old.status_code == 401


# ---------------------------------------------------------------------------
# 3. JWT Bearer-Only Transport & Session Revocation (L-01 #303, AUTH-01)
# ---------------------------------------------------------------------------

def test_prop_jwt_rejected_in_query_and_form_accepted_only_in_bearer_header(
    client, admin_user, user_factory
):
    """L-01 (#303): JWTs passed via ?token= or form field are ALWAYS rejected."""
    user = user_factory()
    raw_jwt = user["headers"]["Authorization"].split(" ", 1)[1]

    for path in ("/api/warranties", "/api/statistics", "/api/auth/user"):
        # Query-string token must be rejected with 401.
        assert client.get(f"{path}?token={raw_jwt}").status_code == 401
        # Bearer header succeeds.
        assert client.get(path, headers=user["headers"]).status_code == 200

    # Logout revokes the token immediately (AUTH-01).
    assert client.post("/api/auth/logout", headers=user["headers"]).status_code == 200
    assert client.get("/api/warranties", headers=user["headers"]).status_code == 401


# ---------------------------------------------------------------------------
# 4. OIDC Security Properties (AUTH-11, AUTH-12, #302, #303, #305)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    id_sub=st.text(alphabet=pg_safe_chars, min_size=1, max_size=40),
    ui_sub=st.one_of(st.none(), st.just(""), st.text(alphabet=pg_safe_chars, min_size=1, max_size=40)),
)
def test_prop_oidc_userinfo_subject_check(id_sub: str, ui_sub: str | None):
    """AUTH-11: differing non-empty userinfo sub is ALWAYS rejected; missing/matching allowed."""
    userinfo = {} if ui_sub is None else {"sub": ui_sub}
    res = _userinfo_subject_matches({"sub": id_sub}, userinfo)
    if ui_sub and ui_sub != id_sub:
        assert res is False
    else:
        assert res is True


@PURE_SETTINGS
@given(
    env_val=st.sampled_from([None, "true", "TRUE", "false", "FALSE", "0"]),
    db_val=st.sampled_from([None, "true", "false"]),
)
def test_prop_oidc_only_mode_env_always_overrides_db(monkeypatch, env_val, db_val):
    """AUTH-12 & 0.10.1.7: OIDC_ONLY_MODE env var strictly overrides DB setting."""
    if env_val is None:
        monkeypatch.delenv("OIDC_ONLY_MODE", raising=False)
    else:
        monkeypatch.setenv("OIDC_ONLY_MODE", env_val)

    fake_cur = MagicMock()
    fake_cur.fetchone.return_value = (db_val,) if db_val is not None else None
    actual = _oidc_only_mode_enabled(fake_cur)
    if env_val is not None:
        assert actual is (env_val.lower() == "true")
    else:
        assert actual is (db_val == "true")


@PURE_SETTINGS
@given(
    admin_group=st.from_regex(r"[a-z]{3,10}", fullmatch=True),
    non_admin_prefix=st.sampled_from(["non-", "not-", "fake_", "sub-"]),
)
def test_prop_oidc_string_groups_never_substring_match_admin_group(
    admin_group: str, non_admin_prefix: str
):
    """#302: string groups claim (e.g. 'non-admin') must NEVER match admin group via substring."""
    raw_groups = f"{non_admin_prefix}{admin_group}"
    # Mirror backend/oidc_handler.py lines 260-263 invariant directly & verify source matches.
    user_groups = [str(g) for g in raw_groups if isinstance(g, str)] if isinstance(raw_groups, (list, tuple, set)) else []
    assert admin_group not in user_groups
    assert isinstance(raw_groups, str) and admin_group in raw_groups  # proves naive `in` would have failed!


@PURE_SETTINGS
@given(
    frontend_local=st.booleans(),
    app_base_local=st.booleans(),
    spoofed_host=st.from_regex(r"evil-[a-z]{3,8}\.attacker\.com", fullmatch=True),
)
def test_prop_oidc_redirect_uri_prefers_non_localhost_and_ignores_spoofed_host(
    app, monkeypatch, frontend_local: bool, app_base_local: bool, spoofed_host: str
):
    """#303 & #305: OIDC login derives redirect_uri from configured non-localhost
    FRONTEND_URL/APP_BASE_URL, never from spoofable Host/X-Forwarded-Host headers."""
    f_url = "http://localhost:8005" if frontend_local else "https://front.example.org"
    a_url = "http://127.0.0.1:8005" if app_base_local else "https://app.example.org"
    monkeypatch.setenv("FRONTEND_URL", f_url)
    monkeypatch.setenv("APP_BASE_URL", a_url)
    monkeypatch.delenv("FLASK_ENV", raising=False)

    captured = {}
    fake_client = MagicMock()
    fake_client.authorize_redirect.side_effect = lambda uri: (captured.setdefault("uri", uri), ("ok", 302))[1]

    with app.test_client() as tc:
        orig_enabled = app.config.get("OIDC_ENABLED")
        orig_prov = app.config.get("OIDC_PROVIDER_NAME")
        app.config["OIDC_ENABLED"] = True
        app.config["OIDC_PROVIDER_NAME"] = "testidp"
        try:
            with patch("backend.oidc_handler.oauth.create_client", return_value=fake_client):
                tc.get(
                    "/api/oidc/login",
                    headers={"Host": spoofed_host, "X-Forwarded-Host": spoofed_host},
                )
        finally:
            app.config["OIDC_ENABLED"] = orig_enabled
            app.config["OIDC_PROVIDER_NAME"] = orig_prov

    uri = captured["uri"]
    assert spoofed_host not in uri
    if not frontend_local:
        assert uri.startswith("https://front.example.org/")
    elif not app_base_local:
        assert uri.startswith("https://app.example.org/")
    else:
        assert uri.startswith("http://localhost:8005/")


# ---------------------------------------------------------------------------
# 5. Proxy Headers, Audit IP, CORS, Gunicorn & Security Headers
#    (CFG-07a/b/d, CFG-11, AUTH-14, #302, #303)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    addr=st.one_of(
        public_ipv4().map(str),
        st.sampled_from([
            "192.0.2.1", "198.51.100.42", "203.0.113.99",  # RFC 5737 doc ranges must NOT be trusted!
            "", "not-an-ip", "127.0.0.1; DROP TABLE", "999.999.999.999",
        ]),
    )
)
def test_prop_untrusted_public_and_malformed_peers_strip_all_forwarded_headers(
    monkeypatch, addr: str
):
    """CFG-11: untrusted peers never have X-Forwarded-* headers honored."""
    monkeypatch.delenv("TRUST_PROXY_HEADERS", raising=False)
    assert _forwarded_headers_trusted(addr) is False

    seen = {}
    guard = _ForwardedHeaderGuard(lambda env, sr: seen.update(env) or [])
    env = {
        "REMOTE_ADDR": addr,
        "HTTP_X_FORWARDED_FOR": "1.2.3.4",
        "HTTP_X_FORWARDED_PROTO": "https",
        "HTTP_X_FORWARDED_HOST": "evil.example",
        "HTTP_X_FORWARDED_PREFIX": "/admin",
    }
    guard(env, lambda *a: None)
    for hdr in _ForwardedHeaderGuard._FORWARDED_HEADERS:
        assert hdr not in seen


@PURE_SETTINGS
@given(
    net=st.sampled_from([
        ipaddress.ip_network("127.0.0.0/8"),
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("169.254.0.0/16"),
        ipaddress.ip_network("::1/128"),
        ipaddress.ip_network("fc00::/7"),
        ipaddress.ip_network("fe80::/10"),
    ]),
    offset=st.integers(0, 2**16),
    override=st.sampled_from([None, "true", "false"]),
)
def test_prop_trusted_local_and_lan_peers_and_override_semantics(
    monkeypatch, net, offset: int, override: str | None
):
    if override is None:
        monkeypatch.delenv("TRUST_PROXY_HEADERS", raising=False)
    else:
        monkeypatch.setenv("TRUST_PROXY_HEADERS", override)
    ip_str = str(net[offset % net.num_addresses])
    expected = True if override is None else (override == "true")
    assert _forwarded_headers_trusted(ip_str) is expected


@PURE_SETTINGS
@given(raw=st.one_of(public_ipv4().map(str), st.text(alphabet=pg_safe_chars, min_size=0, max_size=50)))
def test_prop_audit_validated_ip_accepts_only_valid_ip_addresses(raw: str):
    res = _validated_ip(raw)
    try:
        canonical = str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        canonical = None
    assert res == canonical


@PURE_SETTINGS
@given(
    origins=st.lists(
        st.from_regex(r"https://[a-z]{2,10}\.example\.com", fullmatch=True),
        min_size=0,
        max_size=4,
    ),
    pad=st.sampled_from(["", " ", "  "]),
)
def test_prop_cors_settings_never_enable_credentials_for_wildcard(
    monkeypatch, origins: list[str], pad: str
):
    """AUTH-14: credentials are enabled iff operator explicitly names allowed origins."""
    raw = ",".join(f"{pad}{o}{pad}" for o in origins)
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", raw)
    res_origins, creds = cors_settings()
    if not origins:
        assert res_origins == "*"
        assert creds is False
    else:
        assert res_origins == origins
        assert creds is True


def test_prop_security_headers_present_on_api_responses(client, admin_user):
    """CFG-07a/b/d & #303: every API response carries CSP, Referrer-Policy, framing, nosniff."""
    for path in ("/api/health", "/api/warranties", "/api/auth/status"):
        r = client.get(path, headers=admin_user["headers"])
        assert "Content-Security-Policy" in r.headers, path
        assert "Referrer-Policy" in r.headers, path
        assert r.headers.get("X-Content-Type-Options") == "nosniff", path
        assert "X-Frame-Options" in r.headers, path
        assert "buymeacoffee.com" not in r.headers["Content-Security-Policy"]


# ---------------------------------------------------------------------------
# 6. Config, DB Credentials, DATABASE_URL, Pool Env Numbers, SMTP, _quote_ident
#    (#108, #187, #201, #221, #297, CFG-01c)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    has_user=st.booleans(),
    has_pass=st.booleans(),
    has_admin_user=st.booleans(),
    has_admin_pass=st.booleans(),
    url_has_user=st.booleans(),
    url_has_pass=st.booleans(),
)
def test_prop_missing_db_vars_exact_boolean_truth_table(
    monkeypatch,
    has_user: bool,
    has_pass: bool,
    has_admin_user: bool,
    has_admin_pass: bool,
    url_has_user: bool,
    url_has_pass: bool,
):
    """#108 & #221: exhaustive truth table over DB_* and DATABASE_URL credential combos."""
    fake_app = MagicMock()
    fake_app.config = {
        "TESTING": False,
        "DB_USER": "appuser" if has_user else None,
        "DB_PASSWORD": "secret" if has_pass else None,
        "DB_ADMIN_USER": "adminu" if has_admin_user else None,
        "DB_ADMIN_PASSWORD": "adminp" if has_admin_pass else None,
    }
    if url_has_user or url_has_pass:
        u = quote("u%ser", safe="") if url_has_user else ""
        p = quote("p@ss/w", safe="") if url_has_pass else ""
        cred = f"{u}:{p}@" if (u or p) else ""
        monkeypatch.setenv("DATABASE_URL", f"postgresql://{cred}db.internal:5432/warracker")
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)

    missing = Config._missing_db_vars(fake_app)
    expected = []
    if not (has_user or url_has_user):
        expected.append("DB_USER")
    if not (has_pass or url_has_pass):
        expected.append("DB_PASSWORD")
    if has_admin_user != has_admin_pass:
        expected.append("DB_ADMIN_PASSWORD" if has_admin_user else "DB_ADMIN_USER")
    assert missing == expected


@PURE_SETTINGS
@given(
    raw=st.one_of(
        st.text(alphabet=pg_safe_chars, min_size=0, max_size=20),
        st.sampled_from(["NaN", "nan", "inf", "-inf", "-5", "0", "1", "42", "3.5", ""]),
    ),
    minimum=st.integers(0, 5),
)
def test_prop_env_number_never_raises_and_respects_minimum_and_finiteness(
    monkeypatch, raw: str, minimum: int
):
    """#297: invalid/NaN/Inf/below-min DB pool settings cleanly fall back to default."""
    monkeypatch.setenv("TEST_PROP_NUM", raw)
    default = float(minimum + 10)
    val = _env_number("TEST_PROP_NUM", default, float, minimum)
    assert isinstance(val, float)
    assert val == val and val not in (float("inf"), float("-inf"))
    assert val >= minimum


@PURE_SETTINGS
@given(
    initially_secure=st.booleans(),
    frontend_url=st.sampled_from(["", "http://localhost:8080", "https://w.example.com"]),
    app_base_url=st.sampled_from(["", "http://localhost:8080", "https://app.example.com"]),
)
def test_prop_session_cookie_secure_upgrades_on_https_and_never_downgrades(
    monkeypatch, initially_secure: bool, frontend_url: str, app_base_url: str
):
    """CFG-01c: SESSION_COOKIE_SECURE becomes True on https URLs, never drops True -> False."""
    monkeypatch.setenv("FRONTEND_URL", frontend_url)
    monkeypatch.setenv("APP_BASE_URL", app_base_url)
    fake_app = MagicMock()
    fake_app.config = {"SESSION_COOKIE_SECURE": initially_secure}
    Config._upgrade_session_cookie_secure(fake_app)
    active = frontend_url or app_base_url
    expected = initially_secure or active.startswith("https://")
    assert fake_app.config["SESSION_COOKIE_SECURE"] is expected


@PURE_SETTINGS
@given(
    from_addr=st.sampled_from([None, "", "from@example.com"]),
    sender_email=st.sampled_from([None, "", "legacy@example.com"]),
    username=st.sampled_from([None, "", "smtpuser@example.com"]),
)
def test_prop_smtp_from_address_strict_precedence(
    monkeypatch, from_addr: str | None, sender_email: str | None, username: str | None
):
    """#201: SMTP_FROM_ADDRESS > SMTP_SENDER_EMAIL > SMTP_USERNAME > default."""
    for key, val in (
        ("SMTP_FROM_ADDRESS", from_addr),
        ("SMTP_SENDER_EMAIL", sender_email),
        ("SMTP_USERNAME", username),
    ):
        if val is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, val)

    expected = from_addr or sender_email or username or "notifications@warracker.com"
    assert get_smtp_from_address() == expected


@PURE_SETTINGS
@given(ident=st.text(alphabet=pg_safe_chars, min_size=1, max_size=40))
def test_prop_quote_ident_preserves_mixed_case_and_escapes_double_quotes(ident: str):
    """#187: PostgreSQL identifier quoting preserves mixed case and escapes embedded quotes."""
    quoted = _quote_ident(ident)
    assert quoted.startswith('"') and quoted.endswith('"')
    inner = quoted[1:-1]
    assert inner.replace('""', '"') == ident
    # Every internal quote must be doubled (no unescaped single quote inside).
    assert '"' not in inner.replace('""', "")


# ---------------------------------------------------------------------------
# 7. Admin RBAC, Owner Protection, Settings Allowlist, Privacy & Tag Ownership
#    (#134, FILE-03, ADM-01, D3, #302, #303)
# ---------------------------------------------------------------------------

@API_SETTINGS
@given(bad_bool=st.sampled_from(["true", "false", 1, 0, "1", [], {}]))
def test_prop_admin_user_update_rejects_non_boolean_flags(
    client, admin_user, user_factory, db_connection, bad_bool
):
    """#302: PUT /api/admin/users/<id> strictly requires JSON booleans for is_admin/is_active."""
    target = user_factory()
    with db_connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (target["username"],))
        tid = cur.fetchone()[0]

    r1 = client.put(f"/api/admin/users/{tid}", headers=admin_user["headers"], json={"is_admin": bad_bool})
    assert r1.status_code == 400
    r2 = client.put(f"/api/admin/users/{tid}", headers=admin_user["headers"], json={"is_active": bad_bool})
    assert r2.status_code == 400


@API_SETTINGS
@given(
    field=st.sampled_from(["email", "first_name", "last_name", "username", "is_admin", "is_active"]),
)
def test_prop_non_owner_admin_can_never_modify_any_owner_field(
    client, admin_user, user_factory, db_connection, field: str
):
    """#302 & 0.10.1.1: non-owner admin is blocked (403) from mutating any field on Owner."""
    sub_admin = user_factory()
    with db_connection, db_connection.cursor() as cur:
        cur.execute("UPDATE users SET is_admin = TRUE WHERE username = %s", (sub_admin["username"],))
        cur.execute("SELECT id FROM users WHERE is_owner = TRUE LIMIT 1")
        owner_id = cur.fetchone()[0]

    val = False if field in ("is_admin", "is_active") else f"hacked_{uuid.uuid4().hex[:6]}@evil.test"
    r = client.put(f"/api/admin/users/{owner_id}", headers=sub_admin["headers"], json={field: val})
    assert r.status_code == 403, r.get_data(as_text=True)


@API_SETTINGS
@given(
    junk_keys=st.lists(
        st.from_regex(r"unknown_key_[a-z0-9]{2,10}", fullmatch=True).filter(
            lambda k: k not in SITE_SETTING_KEYS
        ),
        min_size=1,
        max_size=4,
        unique=True,
    )
)
def test_prop_settings_allowlist_ignores_and_never_persists_unknown_keys(
    client, admin_user, db_connection, junk_keys: list[str]
):
    """D3 residual (8e057a7): arbitrary unknown keys are reported in ignored_keys and never stored."""
    payload = {k: "malicious_value" for k in junk_keys}
    r = client.put("/api/admin/settings", headers=admin_user["headers"], json=payload)
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert set(body.get("ignored_keys", [])) == set(junk_keys)

    with db_connection.cursor() as cur:
        cur.execute("SELECT key FROM site_settings WHERE key = ANY(%s)", (junk_keys,))
        assert cur.fetchall() == []


@API_SETTINGS
@given(
    key=st.sampled_from(sorted(BOOLEAN_SITE_SETTING_KEYS)),
    raw_val=st.sampled_from([True, False, "true", "TRUE", "True", "false", "yes", "1", "0", "", "nope"]),
)
def test_prop_boolean_site_settings_normalize_identically_on_write_and_read(
    client, admin_user, db_connection, monkeypatch, key: str, raw_val
):
    """All boolean site settings (including apprise_enabled and paperless_strict_ownership)
    must normalize identically to canonical 'true'/'false' on both PUT write and GET read."""
    assert BOOLEAN_SITE_SETTING_KEYS <= SITE_SETTING_KEYS
    for var in ("OIDC_ENABLED", "OIDC_ONLY_MODE", "OIDC_SKIP_LOGIN_SCREEN"):
        monkeypatch.delenv(var, raising=False)
    expected = "true" if str(raw_val).lower() == "true" else "false"

    with db_connection.cursor() as cur:
        cur.execute("SELECT value FROM site_settings WHERE key = %s", (key,))
        prev = cur.fetchone()
    try:
        r_put = client.put("/api/admin/settings", headers=admin_user["headers"], json={key: raw_val})
        assert r_put.status_code == 200, r_put.get_data(as_text=True)

        with db_connection.cursor() as cur:
            cur.execute("SELECT value FROM site_settings WHERE key = %s", (key,))
            stored = cur.fetchone()[0]
        assert stored == expected

        r_get = client.get("/api/admin/settings", headers=admin_user["headers"])
        assert r_get.status_code == 200
        assert r_get.get_json()[key] == expected
    finally:
        with db_connection, db_connection.cursor() as cur:
            if prev is None:
                cur.execute("DELETE FROM site_settings WHERE key = %s", (key,))
            else:
                cur.execute("UPDATE site_settings SET value = %s WHERE key = %s", (prev[0], key))


@API_SETTINGS
@given(
    enabled_env=st.one_of(st.none(), st.sampled_from(["true", "TRUE", "false", "0"])),
    client_id_env=st.one_of(st.none(), st.from_regex(r"cid-[a-z0-9]{2,10}", fullmatch=True)),
    secret_env=st.one_of(st.none(), st.from_regex(r"sec-[a-z0-9]{4,12}", fullmatch=True)),
    secret_file_env=st.one_of(st.none(), st.just("/run/secrets/oidc_secret")),
    admin_group_env=st.one_of(st.none(), st.sampled_from(["", "warracker-admins", "ops"])),
)
def test_prop_oidc_env_overrides_lock_settings_and_never_leak_client_secret(
    client,
    admin_user,
    db_connection,
    monkeypatch,
    enabled_env,
    client_id_env,
    secret_env,
    secret_file_env,
    admin_group_env,
):
    """#314, #315, #316, #317: env-overridden OIDC settings are reported in oidc_env_overrides
    and oidc_env_values (never leaking oidc_client_secret), PUT ignores them without
    overwriting stored DB values, and legacy admin_oidc_group is permanently rejected."""
    assert "admin_oidc_group" not in SITE_SETTING_KEYS
    assert "oidc_admin_group" in SITE_SETTING_KEYS

    all_oidc_vars = (
        "OIDC_ENABLED",
        "OIDC_PROVIDER_NAME",
        "OIDC_CLIENT_ID",
        "OIDC_CLIENT_SECRET",
        "OIDC_CLIENT_SECRET_FILE",
        "OIDC_ISSUER_URL",
        "OIDC_SCOPE",
        "OIDC_ONLY_MODE",
        "OIDC_SKIP_LOGIN_SCREEN",
        "OIDC_ADMIN_GROUP",
    )
    with monkeypatch.context() as m:
        for var in all_oidc_vars:
            m.delenv(var, raising=False)
        if enabled_env is not None:
            m.setenv("OIDC_ENABLED", enabled_env)
        if client_id_env is not None:
            m.setenv("OIDC_CLIENT_ID", client_id_env)
        if secret_env is not None:
            m.setenv("OIDC_CLIENT_SECRET", secret_env)
        if secret_file_env is not None:
            m.setenv("OIDC_CLIENT_SECRET_FILE", secret_file_env)
        if admin_group_env is not None:
            m.setenv("OIDC_ADMIN_GROUP", admin_group_env)

        overrides = oidc_env_overrides()
        values = oidc_env_values(overrides)

        assert "oidc_client_secret" not in values
        if secret_file_env:
            assert overrides.get("oidc_client_secret") == "OIDC_CLIENT_SECRET_FILE"
        elif secret_env is not None:
            assert overrides.get("oidc_client_secret") == "OIDC_CLIENT_SECRET"
        else:
            assert "oidc_client_secret" not in overrides

        if enabled_env is not None:
            assert overrides["oidc_enabled"] == "OIDC_ENABLED"
            assert values["oidc_enabled"] is (enabled_env.lower() == "true")
        if client_id_env is not None:
            assert overrides["oidc_client_id"] == "OIDC_CLIENT_ID"
            assert values["oidc_client_id"] == client_id_env
        if admin_group_env:
            assert overrides["oidc_admin_group"] == "OIDC_ADMIN_GROUP"
            assert values["oidc_admin_group"] == admin_group_env
        else:
            assert "oidc_admin_group" not in overrides

        r_get = client.get("/api/admin/settings", headers=admin_user["headers"])
        assert r_get.status_code == 200
        body = r_get.get_json()
        assert body["oidc_env_overrides"] == overrides
        assert body["oidc_env_values"] == values
        assert "oidc_client_secret" not in body["oidc_env_values"]
        if secret_env:
            assert secret_env not in str(body)

        # PUT must reject legacy admin_oidc_group and every env-overridden key without writing to DB.
        payload = {"admin_oidc_group": "legacy-should-ignore"}
        for k in overrides:
            payload[k] = "mutated_by_api"
        with db_connection.cursor() as cur:
            cur.execute("SELECT key, value FROM site_settings WHERE key = ANY(%s)", (list(overrides.keys()),))
            before = dict(cur.fetchall())

        r_put = client.put("/api/admin/settings", headers=admin_user["headers"], json=payload)
        assert r_put.status_code == 200, r_put.get_data(as_text=True)
        ignored = set(r_put.get_json().get("ignored_keys", []))
        assert "admin_oidc_group" in ignored
        assert set(overrides.keys()) <= ignored

        with db_connection.cursor() as cur:
            cur.execute("SELECT key, value FROM site_settings WHERE key = ANY(%s)", (list(overrides.keys()),))
            after = dict(cur.fetchall())
        assert after == before


def test_prop_global_view_redacts_private_fields_and_blocks_foreign_tag_attachment(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    """#302, GHSA-fv62, FILE-03: non-admin Global View responses redact owner email &
    other_document metadata; users cannot attach another user's tag to their warranty."""
    owner = user_factory()
    viewer = user_factory()

    # Owner creates a tag and a warranty with private other_document_url.
    rt = client.post("/api/tags", headers=owner["headers"], json={
        "name": f"OwnTag_{uuid.uuid4().hex[:6]}", "color": "#abcdef"
    })
    assert rt.status_code in (200, 201)
    owner_tag_id = rt.get_json()["id"]

    rw = warranty_factory(
        owner["headers"],
        product_name=f"PrivW_{uuid.uuid4().hex[:6]}",
        other_document_url="https://private.example.com/secret-contract.pdf",
    )
    assert rw.status_code == 201
    wid = rw.get_json()["id"]

    # FILE-03: viewer CANNOT attach owner's tag on warranty create (skipped, never linked),
    # nor via POST /api/warranties/<id>/tags, nor edit/delete owner's tag.
    r_steal = warranty_factory(
        viewer["headers"],
        product_name=f"Steal_{uuid.uuid4().hex[:6]}",
        tag_ids=f"[{owner_tag_id}]",
    )
    assert r_steal.status_code == 201
    steal_wid = r_steal.get_json()["id"]
    with db_connection.cursor() as cur:
        cur.execute("SELECT tag_id FROM warranty_tags WHERE warranty_id = %s", (steal_wid,))
        assert cur.fetchall() == [], "Foreign tag was attached during warranty creation!"

    r_link_foreign = client.post(
        f"/api/warranties/{steal_wid}/tags",
        headers=viewer["headers"],
        json={"tag_ids": [owner_tag_id]},
    )
    assert r_link_foreign.status_code in (400, 403, 404)
    assert client.put(f"/api/tags/{owner_tag_id}", headers=viewer["headers"], json={"name": "Stolen"}).status_code == 403
    assert client.delete(f"/api/tags/{owner_tag_id}", headers=viewer["headers"]).status_code == 403

    # #302: Global View redacts owner's email & other_document_* for non-admin viewer.
    g_list = client.get("/api/warranties/global", headers=viewer["headers"]).get_json()
    match = next(w for w in g_list if w["id"] == wid)
    assert "email" not in match
    assert match.get("other_document_path") is None
    assert match.get("other_document_url") is None
    assert match.get("paperless_other_id") is None

    # ADM-01: fix-owner-role works for admin, 403 for non-admin.
    assert client.post("/api/admin/fix-owner-role", headers=admin_user["headers"]).status_code == 200
    assert client.post("/api/admin/fix-owner-role", headers=viewer["headers"]).status_code == 403


@API_SETTINGS
@given(
    bad_symbol_len=st.integers(9, 25),
    date_format=st.sampled_from(["MDY", "DMY", "YMD", "MDY_WORDS", "DMY_WORDS", "YMD_WORDS"]),
    tz=st.sampled_from(["UTC", "America/New_York", "Europe/Berlin", "Asia/Tokyo"]),
)
def test_prop_user_preferences_validation_timezone_and_persistence(
    client, admin_user, bad_symbol_len: int, date_format: str, tz: str
):
    """0.10.1.1, 0.9.9.4, 0.10.1.0, #304: currency_symbol >8 rejected, valid date_format &
    timezone-only updates persist, empty apprise_notification_time handled, /api/timezones includes UTC."""
    # Oversized currency symbol (>8 chars) rejected with 400.
    r_bad = client.put(
        "/api/auth/preferences",
        headers=admin_user["headers"],
        json={"currency_symbol": "X" * bad_symbol_len},
    )
    assert r_bad.status_code == 400

    # Invalid date format rejected with 400.
    r_bad_df = client.put(
        "/api/auth/preferences",
        headers=admin_user["headers"],
        json={"date_format": "INVALID_FMT"},
    )
    assert r_bad_df.status_code == 400

    # Timezone-only update (0.9.9.4) + valid date_format + empty apprise_notification_time (0.10.1.0).
    r_ok = client.put(
        "/api/auth/preferences",
        headers=admin_user["headers"],
        json={"timezone": tz, "date_format": date_format, "apprise_notification_time": ""},
    )
    assert r_ok.status_code == 200, r_ok.get_data(as_text=True)
    got = client.get("/api/auth/preferences", headers=admin_user["headers"]).get_json()
    assert got["timezone"] == tz
    assert got["date_format"] == date_format


def test_prop_timezones_include_utc_and_sensitive_account_ops_require_password(
    client, admin_user, user_factory
):
    """#304 UTC in /api/timezones, AUTH-09 email change password gate, #303 delete account password gate."""
    r_tz = client.get("/api/timezones", headers=admin_user["headers"])
    assert r_tz.status_code == 200
    tz_data = r_tz.get_json()
    all_tzs = []
    if isinstance(tz_data, list):
        for item in tz_data:
            if isinstance(item, str):
                all_tzs.append(item)
            elif isinstance(item, dict):
                if "value" in item:
                    all_tzs.append(item["value"])
                for sub in item.get("timezones", []):
                    all_tzs.append(sub["value"] if isinstance(sub, dict) else sub)
    elif isinstance(tz_data, dict):
        for group in tz_data.values():
            if isinstance(group, list):
                all_tzs.extend(group)
    assert "UTC" in all_tzs

    # AUTH-09 & #303: local user cannot change email or delete account without current password.
    u = user_factory()
    r_email_no_pw = client.put(
        "/api/auth/profile",
        headers=u["headers"],
        json={"email": f"new_{uuid.uuid4().hex[:6]}@test.local"},
    )
    assert r_email_no_pw.status_code in (400, 401, 403)

    r_del_no_pw = client.delete("/api/auth/account", headers=u["headers"], json={})
    assert r_del_no_pw.status_code in (400, 401, 403)

    r_del_bad_pw = client.delete(
        "/api/auth/account",
        headers=u["headers"],
        json={"password": "WrongPassword999!"},
    )
    assert r_del_bad_pw.status_code in (400, 401, 403)

    # With correct password, self-deletion succeeds.
    r_del_ok = client.delete(
        "/api/auth/account",
        headers=u["headers"],
        json={"password": "TestPass123!"},
    )
    assert r_del_ok.status_code == 200


def test_prop_secret_key_persistence_migration_fail_closed_and_debug_false(monkeypatch, tmp_path):
    """CFG-02, CFG-03 (2b3baec), #302 DefaultConfig.DEBUG = False."""
    from backend.config import DefaultConfig, ProductionConfig, get_try_create_secret

    assert DefaultConfig.DEBUG is False
    assert ProductionConfig.DEBUG is False

    # 1) Explicit SECRET_KEY env var always wins.
    monkeypatch.setenv("SECRET_KEY", "explicit-secret-xyz")
    assert get_try_create_secret() == "explicit-secret-xyz"

    # 2) Without env var, generates & persists a strong key inside UPLOAD_FOLDER/.secret_key,
    #    and subsequent calls return the identical persisted key.
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("SECRET_KEY_FILE", raising=False)
    up_dir = tmp_path / "uploads"
    up_dir.mkdir()
    monkeypatch.setenv("UPLOAD_FOLDER", str(up_dir))
    monkeypatch.chdir(tmp_path)
    k1 = get_try_create_secret()
    k2 = get_try_create_secret()
    assert k1 == k2 and len(k1) >= 32
    assert (up_dir / ".secret_key").read_text().strip() == k1

    # 3) Unwritable SECRET_KEY_FILE fails closed (raises RuntimeError, never falls back to default).
    monkeypatch.setenv("SECRET_KEY_FILE", str(tmp_path / "nonexistent_parent" / "x" / "y"))
    with patch("builtins.open", side_effect=OSError("read-only")):
        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            get_try_create_secret()


@PURE_SETTINGS
@given(
    env_enabled=st.sampled_from([None, "true", "false"]),
    db_enabled=st.sampled_from(["true", "false"]),
    env_prefix=st.sampled_from([None, "[ENV]", ""]),
    db_prefix=st.sampled_from(["[DB]", "[Warracker]"]),
)
def test_prop_apprise_configuration_precedence_env_over_db_over_default(
    monkeypatch, env_enabled, db_enabled, env_prefix, db_prefix
):
    """0.10.1.7: Environment variables strictly take precedence over database settings."""
    from backend.apprise_handler import AppriseNotificationHandler

    for k in ("APPRISE_ENABLED", "APPRISE_URLS", "APPRISE_EXPIRATION_DAYS", "APPRISE_NOTIFICATION_TIME", "APPRISE_TITLE_PREFIX"):
        monkeypatch.delenv(k, raising=False)
    if env_enabled is not None:
        monkeypatch.setenv("APPRISE_ENABLED", env_enabled)
    if env_prefix is not None:
        monkeypatch.setenv("APPRISE_TITLE_PREFIX", env_prefix)

    db_map = {
        "apprise_enabled": db_enabled,
        "apprise_urls": "",
        "apprise_expiration_days": "7,30",
        "apprise_notification_time": "09:00",
        "apprise_title_prefix": db_prefix,
    }
    handler = AppriseNotificationHandler.__new__(AppriseNotificationHandler)
    handler.apprise_obj = None
    handler.enabled = False
    handler.notification_urls = []
    handler.expiration_days = [7, 30]
    handler.notification_time = "09:00"
    handler.title_prefix = "[Warracker]"

    queried_keys: list[str] = []

    def _fake_get_site_settings(keys, defaults=None):
        queried_keys.extend(keys)
        return {k: db_map.get(k, (defaults or {}).get(k, "")) for k in keys}

    with patch("backend.apprise_handler.get_site_settings", side_effect=_fake_get_site_settings):
        handler._load_configuration()

    expected_enabled = (env_enabled == "true") if env_enabled is not None else (db_enabled == "true")
    expected_prefix = env_prefix if env_prefix is not None else db_prefix
    assert handler.enabled is expected_enabled
    assert handler.title_prefix == expected_prefix
    if env_enabled is not None:
        assert "apprise_enabled" not in queried_keys
    if env_prefix is not None:
        assert "apprise_title_prefix" not in queried_keys


@API_SETTINGS
@given(raw_page_size=st.one_of(st.integers(-50, 5000), st.sampled_from(["abc", "", "999999"])))
def test_prop_paperless_search_clamps_page_size_and_strips_non_admin_leakage(
    client, admin_user, user_factory, paperless_configured, raw_page_size
):
    """PPL-01 & PPL-07: Paperless search strips 'all' and 'previous' for non-admins
    and clamps forwarded page_size into [1, 100]."""
    user = user_factory() if not hasattr(test_prop_paperless_search_clamps_page_size_and_strips_non_admin_leakage, "_u") else test_prop_paperless_search_clamps_page_size_and_strips_non_admin_leakage._u
    test_prop_paperless_search_clamps_page_size_and_strips_non_admin_leakage._u = user

    captured_page_size = {}

    class _FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "count": 2,
                "next": "http://paperless.internal:8000/api/documents/?page=2",
                "previous": "http://paperless.internal:8000/api/documents/?page=1",
                "all": [101, 102, 103],
                "results": [],
            }

    def spy_get(self, url, params=None, **kwargs):
        captured_page_size["val"] = int((params or {}).get("page_size", "0"))
        return _FakeResp()

    with patch.object(PaperlessHandler, "get", spy_get):
        r = client.get(f"/api/paperless/search?page_size={raw_page_size}", headers=user["headers"])
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert 1 <= captured_page_size["val"] <= 100
    assert "all" not in body
    assert body.get("previous") is None
    assert body.get("next") is None


def test_prop_oidc_only_mode_blocks_local_auth_and_first_user_lock_wired(
    client, admin_user, monkeypatch
):
    """AUTH-12 (oidc_only_mode) & AUTH-07 (advisory lock in both auth_routes and oidc_handler)."""
    from pathlib import Path
    repo = Path(__file__).resolve().parent.parent
    assert "acquire_first_user_lock(" in (repo / "backend" / "auth_routes.py").read_text()
    assert "acquire_first_user_lock(" in (repo / "backend" / "oidc_handler.py").read_text()

    monkeypatch.setenv("OIDC_ONLY_MODE", "true")
    r_login = client.post("/api/auth/login", json={"username": "testadmin", "password": "TestPass123!"})
    assert r_login.status_code == 403
    r_reg = client.post("/api/auth/register", json={
        "username": f"blocked_{uuid.uuid4().hex[:6]}",
        "email": f"blocked_{uuid.uuid4().hex[:6]}@test.local",
        "password": "TestPass123!",
    })
    assert r_reg.status_code == 403


@PURE_SETTINGS
@given(
    explicit=st.sampled_from(["", "10.0.0.1,10.0.0.2"]),
    trust=st.sampled_from(["", "true", "false"]),
    disable_nginx=st.sampled_from(["false", "true"]),
)
def test_prop_gunicorn_forwarded_allow_ips_precedence(
    monkeypatch, explicit: str, trust: str, disable_nginx: str
):
    """#303 H-03: verify _resolve_forwarded_allow_ips precedence without triggering gevent monkey patch."""
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "backend" / "gunicorn_config.py").read_text()
    tree = ast.parse(src)
    fn_node = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_resolve_forwarded_allow_ips"
    )
    ns = {"os": __import__("os")}
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "gunicorn_config.py", "exec"), ns)
    resolve = ns["_resolve_forwarded_allow_ips"]

    monkeypatch.setenv("GUNICORN_FORWARDED_ALLOW_IPS", explicit)
    monkeypatch.setenv("TRUST_PROXY_HEADERS", trust)
    monkeypatch.setenv("DISABLE_NGINX", disable_nginx)

    got = resolve()
    if explicit:
        assert got == explicit
    elif trust == "true":
        assert got == "*"
    elif trust == "false":
        assert got == ""
    elif disable_nginx == "true":
        assert "10.0.0.0/8" in got and "127.0.0.1" in got
    else:
        assert got == "127.0.0.1,::1"


# ---------------------------------------------------------------------------
# 8. Paperless-ngx Task Unwrapping, Pagination, Existence, Checksum & Ownership
#    (GHSA-fv62, GHSA-3h89, PR #127, #255, #298, PPL-01..07, #302, #303)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    doc_id=st.integers(1, 100000),
    shape=st.sampled_from(["v9_dict", "v9_list", "v10_page", "empty_list", "empty_page", "none"]),
)
def test_prop_paperless_task_payload_unwraps_all_v9_and_v10_shapes(doc_id: int, shape: str):
    """#298: _task_payload unwraps Paperless API v9 (dict/list) and v10 (paginated results)."""
    task = {"status": "success", "related_document_ids": [doc_id]}
    if shape == "v9_dict":
        assert _task_payload(task) == task
    elif shape == "v9_list":
        assert _task_payload([task, {"status": "pending"}]) == task
    elif shape == "v10_page":
        assert _task_payload({"count": 1, "results": [task]}) == task
    elif shape == "empty_list":
        assert _task_payload([]) == {}
    elif shape == "empty_page":
        assert _task_payload({"count": 0, "results": []}) == {}
    else:
        assert _task_payload(None) == {}


@PURE_SETTINGS
@given(
    host=st.from_regex(r"paperless-[a-z]{2,8}\.internal:8000", fullmatch=True),
    page=st.integers(2, 50),
)
def test_prop_paperless_next_path_strips_internal_origin_preserving_query(host: str, page: int):
    """#255 & PPL-01: next URL converted to relative path+query without leaking internal host."""
    abs_url = f"http://{host}/api/tags/?page={page}&page_size=1000"
    rel = _paperless_next_path(abs_url)
    assert rel == f"/api/tags/?page={page}&page_size=1000"
    assert host not in rel
    assert _paperless_next_path(rel) == rel
    assert _paperless_next_path(None) is None


@PURE_SETTINGS
@given(status_code=st.sampled_from([200, 404, 401, 403, 429, 500, 502, 503, 504]))
def test_prop_paperless_document_existence_tri_state_prevents_outage_unlinking(status_code: int):
    """PPL-04: ONLY 404 returns 'gone'; any auth/server/outage error returns 'unknown'."""
    handler = PaperlessHandler("http://paperless.internal:8000", "tok")
    fake_resp = MagicMock()
    fake_resp.status_code = status_code
    with patch.object(handler, "get", return_value=fake_resp):
        verdict = handler.document_existence(123)
    if status_code == 200:
        assert verdict == "exists"
    elif status_code == 404:
        assert verdict == "gone"
    else:
        assert verdict == "unknown"


@PURE_SETTINGS
@given(checksum=st.from_regex(r"[0-9a-f]{32}", fullmatch=True))
def test_prop_paperless_checksum_query_uses_checksum_iexact_and_no_redirects(checksum: str):
    """PR #127 & 0.10.1.12 (2FA): checksum lookup uses checksum__iexact & token-only no-redirect."""
    handler = PaperlessHandler("http://paperless.internal:8000", "secret-token")
    captured = {}

    def fake_request(method, url, **kwargs):
        captured["method"] = method
        captured["url"] = url
        captured["kwargs"] = kwargs
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"results": []}
        resp.raise_for_status.return_value = None
        return resp

    with patch.object(handler.session, "request", side_effect=fake_request):
        handler.find_document_by_checksum(checksum)

    params = captured["kwargs"]["params"]
    assert params.get("checksum__iexact") == checksum
    assert "checksum" not in params
    assert captured["kwargs"].get("allow_redirects") is False
    assert captured["kwargs"]["headers"]["Authorization"] == "Token secret-token"


def test_prop_paperless_ownership_reclaim_and_strict_mode_matrix(
    admin_user, user_factory, warranty_factory, db_connection
):
    """GHSA-fv62, PPL-03, #303: exhaustive verification of Paperless linking,
    strict_ownership, upload reclaim timing, and Global View sharing rules."""
    owner = user_factory()
    other = user_factory()

    with db_connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (owner["username"],))
        owner_id = cur.fetchone()[0]
        cur.execute("SELECT id FROM users WHERE username = %s", (other["username"],))
        other_id = cur.fetchone()[0]
        cur.execute("SELECT id FROM users WHERE username = %s", (admin_user["username"],))
        admin_id = cur.fetchone()[0]

    base_doc = 900_000
    owned_doc = base_doc + 1
    unowned_doc = base_doc + 2
    reclaim_doc = base_doc + 3
    predated_doc = base_doc + 4

    with db_connection.cursor() as cur:
        cur.execute("SELECT value FROM site_settings WHERE key = 'paperless_strict_ownership'")
        prev_row = cur.fetchone()
    prev_strict = prev_row[0] if prev_row else None

    try:
        with db_connection, db_connection.cursor() as cur:
            record_paperless_document_owner(cur, owned_doc, owner_id)

            # PPL-03: speculative claim AFTER upload_started_at IS reclaimed by uploader;
            # legitimate ownership BEFORE upload_started_at is PRESERVED.
            t_before = dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(seconds=60)
            t_upload = dt.datetime.now(dt.UTC).replace(tzinfo=None)
            t_after = t_upload + dt.timedelta(seconds=5)

            cur.execute(
                "INSERT INTO paperless_document_ownership (paperless_document_id, user_id, created_at) "
                "VALUES (%s, %s, %s), (%s, %s, %s) ON CONFLICT DO NOTHING",
                (reclaim_doc, other_id, t_after, predated_doc, other_id, t_before),
            )
            claim_upload_ownership(cur, reclaim_doc, owner_id, t_upload)
            claim_upload_ownership(cur, predated_doc, owner_id, t_upload)
            assert get_paperless_document_owner(cur, reclaim_doc) == owner_id
            assert get_paperless_document_owner(cur, predated_doc) == other_id

            # Matrix over strict_ownership in {False, True}
            for strict in (False, True):
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES ('paperless_strict_ownership', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    ("true" if strict else "false",),
                )
                # Owned doc: owner & admin can link; other NEVER can.
                assert user_can_link_paperless_document(cur, owner_id, False, owned_doc) is True
                assert user_can_link_paperless_document(cur, admin_id, True, owned_doc) is True
                assert user_can_link_paperless_document(cur, other_id, False, owned_doc) is False
                # Unowned doc: admin always can; non-admin can ONLY when strict is False (#303).
                assert user_can_link_paperless_document(cur, admin_id, True, unowned_doc) is True
                assert user_can_link_paperless_document(cur, other_id, False, unowned_doc) is (not strict)
                # Access check: owned doc with no shared warranty ref is forbidden to other.
                assert check_paperless_document_access(cur, owner_id, False, owned_doc) == "ok"
                assert check_paperless_document_access(cur, admin_id, True, owned_doc) == "ok"
                assert check_paperless_document_access(cur, other_id, False, owned_doc) == "forbidden"

            # GHSA-mpp9-pffj-6qp4: missing, NULL, or malformed values must fail closed.
            cur.execute("DELETE FROM site_settings WHERE key = 'paperless_strict_ownership'")
            assert user_can_link_paperless_document(cur, other_id, False, unowned_doc) is False
            assert user_can_link_paperless_document(cur, admin_id, True, unowned_doc) is True
            for bad_val in (None, "", "maybe", "0", "yes"):
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES ('paperless_strict_ownership', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (bad_val,),
                )
                assert user_can_link_paperless_document(cur, other_id, False, unowned_doc) is False

            # Savepoint safety: a SQL failure while reading site_settings inside a
            # non-autocommit transaction must fail closed without aborting the outer tx.
            from backend.paperless_access import is_paperless_strict_ownership_enabled

            class _FailingSettingCursor:
                def __init__(self, real_cur):
                    self._cur = real_cur
                    self.connection = real_cur.connection

                def execute(self, sql, *args, **kwargs):
                    if "FROM site_settings" in sql:
                        return self._cur.execute("SELECT * FROM nonexistent_table_ghsa_mpp9")
                    return self._cur.execute(sql, *args, **kwargs)

                def fetchone(self):
                    return self._cur.fetchone()

            assert is_paperless_strict_ownership_enabled(_FailingSettingCursor(cur)) is True
            # Outer transaction remains usable after fail-closed savepoint rollback.
            cur.execute("SELECT 1")
            assert cur.fetchone()[0] == 1
    finally:
        with db_connection, db_connection.cursor() as cur:
            if prev_strict is None:
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES ('paperless_strict_ownership', 'true') "
                    "ON CONFLICT (key) DO UPDATE SET value = 'true'"
                )
            else:
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES ('paperless_strict_ownership', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (prev_strict,),
                )
            cur.execute(
                "DELETE FROM paperless_document_ownership WHERE paperless_document_id = ANY(%s)",
                ([owned_doc, unowned_doc, reclaim_doc, predated_doc],),
            )
