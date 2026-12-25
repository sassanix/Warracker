"""Property-based tests for real frontend JavaScript code (via persistent Node.js
worker) and universal codebase invariants across all supported locales, HTML pages,
CSS assets, Service Worker, database migrations, Compose files, Nginx, and deps.

Historical bugs turned into universal properties:
  - Stored XSS sinks (XSS-01..09, Paperless title XSS, #302): quote-safe
    escapeHtml across warrantyRenderer, tagManager, paperless, settings-new,
    script.js (both copies), and currency.js formatCurrencyHTML.
  - URL scheme & control-character obfuscation bypass (XSS-02, #302):
    sanitizeUrl blocks javascript:/data:/vbscript: with arbitrary case and
    embedded ASCII control characters.
  - Total Value currency formatting & positioning (#294, #302).
  - UTC off-by-one date formatting & duration arithmetic (0.9.9.4, 0.9.9.9).
  - Warranty status processing: void precedence (#250), expiry-today is NOT
    expired (b5286f4), exact_date vs duration input method preservation
    (0.9.9.9, 3c27b7c).
  - CSV export filtering alignment with list view (0.10.1.14, #304 ac79bfe).
  - Global-to-Personal scope-switch ownership defense-in-depth (e3ded97 1.0.8).
  - Expired/malformed JWT redirect gate (#225 / 5f6a3dd).
  - Secure file path rewriting (file-utils.js).
  - Full-locale completeness, {{placeholder}} parity, Polish CLDR plurals, no raw
    <strong> tags, Hebrew & Danish display names (de77441, c88e834, #304, #337).
  - HTML/CSS/SW invariants: no 404 asset refs (styles.css, i18n-debug.js), no
    duplicate script includes (status.js, auth.js), no remote CDN FontAwesome /
    BuyMeACoffee / broken Unsplash URLs, mobile-menu.js coverage, single
    darkMode key, SW precache existence & /api/ bypass (MISC-01, #303), toast
    click-through (#197), Total Value z-index (f41e173), no 100vw footer hacks.
  - Infrastructure & migrations: valid Compose YAML with zero secret/DB
    defaults (CFG-05, CFG-06, #221), nginx server_tokens off / no debug log /
    $http_host port preservation / no /test-uploads (#211, #238, #303),
    explicit packaging pin (#293), gunicorn HOME (/home/warracker, a94fa74),
    and migration SQL safety (0.9.9.7, 0.10.1.6, 0.10.1.7, 1.0.1).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
from pathlib import Path

import pytest
import yaml
from hypothesis import assume, given
from hypothesis import strategies as st

from backend.localization import SUPPORTED_LANGUAGES
from property_helpers import (
    BACKEND_DIR,
    FRONTEND_DIR,
    LOCALES_DIR,
    PURE_SETTINGS,
    REPO_ROOT,
    get_node_bridge,
    pg_safe_chars,
    valid_dates,
    xss_payloads,
)


# ---------------------------------------------------------------------------
# 1. Real Frontend JS XSS Escaping & URL Sanitization (XSS-01..09, #302)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(payload=xss_payloads)
def test_prop_all_quote_safe_frontend_escape_helpers_neutralize_html_and_attributes(payload: str):
    """XSS-05/08/09, #302 & #319: every escapeHtml implementation across the
    consolidated frontend eliminates all raw <, >, \", and ' characters so values
    are safe in both HTML element bodies and quoted attribute contexts; claims.js
    uses DOM construction with zero innerHTML."""
    bridge = get_node_bridge()
    outputs = bridge.call("escape_html_all", text=payload)

    quote_safe_impls = (
        "ui",
        "tagManager",
        "settings",
        "status",
    )
    for name in quote_safe_impls:
        escaped = outputs[name]
        assert "<" not in escaped, f"{name} left raw '<' for {payload!r}: {escaped!r}"
        assert ">" not in escaped, f"{name} left raw '>' for {payload!r}: {escaped!r}"
        assert '"' not in escaped, f"{name} left raw '\"' for {payload!r}: {escaped!r}"
        assert "'" not in escaped, f"{name} left raw \"'\" for {payload!r}: {escaped!r}"
        # Every '&' in output must introduce a valid HTML entity.
        bad_amps = re.findall(r"&(?!amp;|lt;|gt;|quot;|#0?39;|#x2F;)", escaped)
        assert not bad_amps, f"{name} left unescaped '&' for {payload!r}: {escaped!r}"

    # #319: claims.js builds DOM nodes via el() and must not use innerHTML.
    assert "innerHTML" not in (FRONTEND_DIR / "js" / "components" / "claims.js").read_text(encoding="utf-8")


@PURE_SETTINGS
@given(
    scheme=st.sampled_from(["javascript", "data", "vbscript"]),
    case_bits=st.lists(st.booleans(), min_size=10, max_size=10),
    noise_positions=st.lists(st.integers(0, 10), max_size=4),
    noise_char=st.sampled_from([" ", "\t", "\n", "\r", "\x00", "\x0b", "\x1f", "\x7f"]),
    body=st.text(alphabet=st.characters(min_codepoint=33, max_codepoint=126), min_size=1, max_size=25),
)
def test_prop_frontend_sanitize_url_blocks_obfuscated_dangerous_schemes(
    scheme: str, case_bits: list[bool], noise_positions: list[int], noise_char: str, body: str
):
    """XSS-02 & #302: ASCII control characters / mixed case cannot bypass sanitizeUrl."""
    cased = "".join(
        ch.upper() if case_bits[i % len(case_bits)] else ch.lower()
        for i, ch in enumerate(scheme)
    )
    chars = list(cased + ":")
    for pos in sorted(noise_positions, reverse=True):
        idx = pos % (len(chars) + 1)
        chars.insert(idx, noise_char)
    attack_url = "".join(chars) + body

    bridge = get_node_bridge()
    out = bridge.call("sanitize_url_all", url=attack_url)
    assert out["renderer"] == "#"
    assert out["status"] == "#"


@PURE_SETTINGS
@given(
    scheme=st.sampled_from(["http", "https"]),
    host=st.from_regex(r"[a-z][a-z0-9]{1,10}\.(com|org|net)", fullmatch=True),
    path=st.from_regex(r"(/[a-zA-Z0-9._~-]{1,10}){0,3}", fullmatch=True),
)
def test_prop_frontend_sanitize_url_preserves_clean_http_urls(scheme: str, host: str, path: str):
    url = f"{scheme}://{host}{path}"
    bridge = get_node_bridge()
    out = bridge.call("sanitize_url_all", url=f"  {url}  ")
    assert out["renderer"] == url
    assert out["status"] == url


# ---------------------------------------------------------------------------
# 2. Frontend Currency Formatting & XSS Safety (#294, #302)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    amount=st.floats(min_value=0.0, max_value=1e9, allow_nan=False, allow_infinity=False),
    symbol=st.one_of(st.sampled_from(["$", "€", "£", "дин", "kr", "zł", "R$"]), xss_payloads),
    position=st.sampled_from(["left", "right"]),
)
def test_prop_format_currency_html_honors_position_and_escapes_symbol(
    amount: float, symbol: str, position: str
):
    bridge = get_node_bridge()
    html = bridge.call("format_currency_html", amount=amount, symbol=symbol, position=position)

    # Extract formatted amount span and verify numeric rendering never produces NaN/undefined.
    m_amt = re.search(r"<span>([^<]*)</span>", html)
    assert m_amt is not None, html
    assert "NaN" not in m_amt.group(1) and "undefined" not in m_amt.group(1)

    # Extract inner symbol text inside <span class="currency-symbol...">...</span>
    m = re.search(r'<span class="currency-symbol([^"]*)">(.*?)</span>', html, re.S)
    assert m is not None, html
    extra_cls, inner_sym = m.group(1), m.group(2)
    assert "<" not in inner_sym and ">" not in inner_sym and '"' not in inner_sym and "'" not in inner_sym

    if position == "right":
        assert "currency-right" in extra_cls
        assert html.endswith("</span>")
        assert html.index('class="currency-symbol') > html.index("<span>")
    else:
        assert "currency-right" not in extra_cls
        assert html.startswith('<span class="currency-symbol">')


# ---------------------------------------------------------------------------
# 3. Frontend Date Formatting, UTC Safety & Warranty Status Processing
#    (0.9.9.4, 0.9.9.9, #250, b5286f4, 3c27b7c)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(d1=valid_dates, d2=valid_dates)
def test_prop_frontend_dates_utc_formatting_and_duration_bounds(d1: dt.date, d2: dt.date):
    start, end = (d1, d2) if d1 <= d2 else (d2, d1)
    bridge = get_node_bridge()
    res = bridge.call(
        "dates_ops",
        iso=f"{start.isoformat()}T00:00:00Z",
        startIso=start.isoformat(),
        endIso=end.isoformat(),
    )
    # Zero off-by-one UTC shift (0.9.9.4).
    assert res["ymd"] == start.isoformat()
    assert str(start.year) in res["formatted"]
    assert f"{start.day:02d}" in res["formatted"]

    dur = res["duration"]
    assert dur is not None
    assert dur["years"] >= 0
    assert 0 <= dur["months"] < 12
    assert 0 <= dur["days"] <= 31


@PURE_SETTINGS
@given(
    days_offset=st.integers(-365, 365),
    is_lifetime=st.booleans(),
    is_voided=st.booleans(),
    expiring_soon_days=st.integers(1, 90),
    dur_years=st.integers(0, 5),
)
def test_prop_process_warranty_data_status_void_expiry_today_and_input_method(
    days_offset: int,
    is_lifetime: bool,
    is_voided: bool,
    expiring_soon_days: int,
    dur_years: int,
):
    """#250, b5286f4, 0.9.9.9, 3c27b7c:
      - Void ALWAYS wins over lifetime/expired/active.
      - Expiring today (days_offset == 0) is NEVER expired.
      - Non-lifetime with (0,0,0) duration preserves original_input_method == 'exact_date'."""
    today = dt.date.today()
    exp = today + dt.timedelta(days=days_offset)
    purchase = min(today - dt.timedelta(days=30), exp - dt.timedelta(days=1))

    warranty = {
        "id": 1,
        "product_name": "Gadget",
        "purchase_date": purchase.isoformat(),
        "expiration_date": None if is_lifetime else exp.isoformat(),
        "is_lifetime": is_lifetime,
        "is_voided": is_voided,
        "warranty_duration_years": dur_years,
        "warranty_duration_months": 0,
        "warranty_duration_days": 0,
    }
    bridge = get_node_bridge()
    res = bridge.call("process_warranty_data", warranty=warranty, expiringSoonDays=expiring_soon_days)

    if is_voided:
        assert res["status"] == "void"
    elif is_lifetime:
        assert res["status"] == "active"
        assert res["daysRemaining"] == "Infinity"
    else:
        if days_offset < 0:
            assert res["status"] == "expired"
        elif days_offset == 0:
            assert res["status"] != "expired"
            assert res["status"] == "expiring"
        elif days_offset < expiring_soon_days:
            assert res["status"] == "expiring"
        else:
            assert res["status"] == "active"

        expected_method = "exact_date" if dur_years == 0 else "duration"
        assert res["original_input_method"] == expected_method


@pytest.mark.parametrize("tz", ["America/New_York", "Pacific/Honolulu", "UTC", "Europe/Berlin", "Pacific/Auckland"])
@pytest.mark.parametrize(
    "today,expiry,days",
    [
        ("2026-12-25", "2026-12-24", -1),
        ("2026-12-25", "2026-12-25", 0),
        ("2026-12-25", "2026-12-26", 1),
        ("2026-03-01", "2026-04-15", 45),  # spans a DST change
        ("2026-10-01", "2026-11-15", 45),  # spans a DST change
    ],
)
def test_frontend_counts_calendar_days_to_expiry_in_any_timezone(tz: str, today: str, expiry: str, days: int):
    res = get_node_bridge().call("expiry_in_timezone", tz=tz, today=today, expiry=expiry)

    assert res["daysRemaining"] == days
    expected = "expired" if days < 0 else "expiring" if days < 30 else "active"
    assert res["status"] == expected
    assert res["statusPage"] == expected


@pytest.mark.parametrize("tz", ["America/New_York", "Pacific/Honolulu", "UTC", "Europe/Berlin", "Pacific/Auckland"])
def test_frontend_dates_helpers_and_naive_iso_are_timezone_independent(tz: str):
    bridge = get_node_bridge()

    # Exact-date duration must match calendar months/days west of UTC too
    # (2026-02-01 -> 2026-03-01 previously returned 28 days west of UTC).
    dur_res = bridge.call(
        "dates_in_timezone",
        tz=tz,
        today="2026-12-25",
        start="2026-02-01",
        end="2026-03-01",
        formatInput="2026-12-25T00:00:00",
    )
    assert dur_res["duration"] == {"years": 0, "months": 1, "days": 0}
    assert dur_res["formatted"] == "Dec 25, 2026"

    # Product age must agree on the same calendar day regardless of local hour or offset
    # (early morning in Auckland UTC+13 or evening in Honolulu UTC-10).
    for local_hour in (2, 22):
        same_day = bridge.call(
            "dates_in_timezone", tz=tz, today="2026-12-25", localHour=local_hour, purchase="2026-12-25"
        )
        assert same_day["ageText"] == "Today"
        assert same_day["ageDays"] == 0

        yesterday = bridge.call(
            "dates_in_timezone", tz=tz, today="2026-12-25", localHour=local_hour, purchase="2026-12-24"
        )
        assert yesterday["ageText"] == "1 day"
        assert yesterday["ageDays"] == 1

        future = bridge.call(
            "dates_in_timezone", tz=tz, today="2026-12-25", localHour=local_hour, purchase="2026-12-26"
        )
        assert future["ageText"] == "Unknown"
        assert future["ageDays"] == 0

    # DST-spanning product age in days must be exact.
    dst_age = bridge.call(
        "dates_in_timezone", tz=tz, today="2026-11-15", localHour=12, purchase="2026-10-01"
    )
    assert dst_age["ageDays"] == 45

    # Naive ISO midnight timestamps (without Z) must not shift back a day east of UTC.
    naive_exp = bridge.call("expiry_in_timezone", tz=tz, today="2026-12-25", expiry="2026-12-25T00:00:00")
    assert naive_exp["daysRemaining"] == 0
    assert naive_exp["status"] == "expiring"
    assert naive_exp["statusPage"] == "expiring"


# ---------------------------------------------------------------------------
# 4. Frontend CSV Export Filter Alignment (0.10.1.14, #304 ac79bfe)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    items=st.lists(
        st.fixed_dictionaries({
            "id": st.integers(1, 10000),
            "product_name": st.sampled_from(["AlphaLaptop", "BetaPhone", "GammaWatch"]),
            "vendor": st.sampled_from(["Acme", "Globex", "Initech"]),
            "model_number": st.sampled_from(["MOD-100", "MOD-200", ""]),
            "notes": st.sampled_from(["special note", "receipt ok", ""]),
            "serial_numbers": st.sampled_from([["SN-999"], ["SN-111"], []]),
            "status": st.sampled_from(["active", "expiring", "expired", "void"]),
            "is_archived": st.booleans(),
            "tags": st.sampled_from([[{"id": 1, "name": "Tech"}], [{"id": 2, "name": "Home"}], []]),
        }),
        min_size=1,
        max_size=12,
        unique_by=lambda d: d["id"],
    ),
    status_filter=st.sampled_from(["all", "active", "expiring", "expired", "void", "archived"]),
    search=st.sampled_from(["", "mod-100", "sn-999", "special", "acme", "tech"]),
)
def test_prop_filter_warranties_for_export_respects_archive_status_and_all_search_fields(
    items: list[dict], status_filter: str, search: str
):
    bridge = get_node_bridge()
    got_ids = set(
        bridge.call(
            "filter_warranties_export",
            warranties=items,
            filters={"status": status_filter, "search": search},
            options={"isArchivedView": False},
        )
    )
    by_id = {w["id"]: w for w in items}
    for wid in got_ids:
        w = by_id[wid]
        if status_filter == "archived":
            assert w["is_archived"] is True
        elif status_filter != "all":
            assert w["is_archived"] is False
            assert w["status"] == status_filter
        if search:
            haystack = " ".join([
                w["product_name"],
                w["vendor"],
                w["model_number"],
                w["notes"],
                " ".join(w["serial_numbers"]),
                " ".join(t["name"] for t in w["tags"]),
            ]).lower()
            assert search.lower() in haystack


# ---------------------------------------------------------------------------
# 5. Scope-Switch Ownership Defense-in-Depth (1.0.8 e3ded97)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    warranty_owner_id=st.integers(1, 5),
    current_user_id=st.integers(1, 5),
    is_admin=st.booleans(),
    is_global_view=st.booleans(),
)
def test_prop_warranty_renderer_edit_controls_depend_strictly_on_owner_or_admin(
    warranty_owner_id: int, current_user_id: int, is_admin: bool, is_global_view: bool
):
    """e3ded97: even if isGlobalView flips mid-flight, a non-owner non-admin
    NEVER sees edit/delete controls for another user's warranty."""
    bridge = get_node_bridge()
    res = bridge.call(
        "render_warranty_can_edit",
        warranty={
            "id": 77,
            "user_id": warranty_owner_id,
            "user_display_name": f"owner{warranty_owner_id}",
            "product_name": "Device",
            "purchase_date": "2025-01-01",
            "expiration_date": "2027-01-01",
            "is_lifetime": False,
            "serial_numbers": [],
            "tags": [],
            "is_archived": False,
        },
        user={"id": current_user_id, "username": f"u{current_user_id}", "is_admin": is_admin},
        isGlobalView=is_global_view,
    )
    can_edit = is_admin or (warranty_owner_id == current_user_id)
    assert res["hasEditBtn"] is can_edit
    assert res["hasDeleteBtn"] is can_edit
    assert res["hasClaimsBtn"] is can_edit
    assert res["hasPlaceholder"] is (not can_edit)


# ---------------------------------------------------------------------------
# 6. JWT Expiry Gate (auth-redirect.js, #225) & secureFilePath (file-utils.js)
# ---------------------------------------------------------------------------

def _make_fake_jwt(payload: dict) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


@PURE_SETTINGS
@given(
    is_protected=st.booleans(),
    on_oidc_redirect_page=st.booleans(),
    token_state=st.sampled_from([
        "valid",
        "expired",
        "expired_epoch_zero",
        "expired_negative",
        "malformed",
        "missing",
    ]),
    delta_secs=st.integers(10, 86400),
)
def test_prop_auth_redirect_js_clears_expired_tokens_and_avoids_oidc_loop(
    is_protected: bool, on_oidc_redirect_page: bool, token_state: str, delta_secs: int
):
    now_sec = 1_750_000_000
    if token_state == "valid":
        token = _make_fake_jwt({"sub": "1", "exp": now_sec + delta_secs})
    elif token_state == "expired":
        token = _make_fake_jwt({"sub": "1", "exp": now_sec - delta_secs})
    elif token_state == "expired_epoch_zero":
        token = _make_fake_jwt({"sub": "1", "exp": 0})
    elif token_state == "expired_negative":
        token = _make_fake_jwt({"sub": "1", "exp": -delta_secs})
    elif token_state == "malformed":
        token = "not.a.valid-base64!!!"
    else:
        token = None

    pathname = "/auth-redirect.html" if on_oidc_redirect_page else ("/index.html" if is_protected else "/login.html")
    bridge = get_node_bridge()
    res = bridge.call(
        "auth_redirect_eval",
        pathname=pathname,
        isProtected=is_protected,
        token=token,
        nowMs=now_sec * 1000,
    )

    if on_oidc_redirect_page:
        assert res["redirectedTo"] is None
        return

    if token_state in ("expired", "expired_epoch_zero", "expired_negative", "malformed"):
        assert res["tokenRemaining"] is False
        assert res["userInfoRemaining"] is False

    is_auth = token_state == "valid"
    if is_protected and not is_auth:
        assert res["redirectedTo"] == "login.html"
    elif (not is_protected) and is_auth:
        assert res["redirectedTo"] == "index.html"
    else:
        assert res["redirectedTo"] is None


@PURE_SETTINGS
@given(fname=st.from_regex(r"[a-zA-Z0-9._-]{1,30}", fullmatch=True))
def test_prop_secure_file_path_rewrites_uploads_prefixes_identically(fname: str):
    bridge = get_node_bridge()
    assert bridge.call("secure_file_path", path=f"uploads/{fname}") == f"/api/secure-file/{fname}"
    assert bridge.call("secure_file_path", path=f"/uploads/{fname}") == f"/api/secure-file/{fname}"


# ---------------------------------------------------------------------------
# 7. Universal Invariants: All Locales (de77441, c88e834, #304, #337)
# ---------------------------------------------------------------------------

def _flatten_locale(obj, prefix=""):
    out = {}
    for k, v in obj.items():
        full = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.update(_flatten_locale(v, full))
        else:
            out[full] = v
    return out


def test_prop_all_locales_complete_placeholder_parity_plurals_and_api_names(client):
    """Exhaustive property over all supported locales & every key in en/translation.json."""
    en_flat = _flatten_locale(json.loads((LOCALES_DIR / "en" / "translation.json").read_text(encoding="utf-8")))
    placeholder_re = re.compile(r"\{\{\s*([^}\s]+)\s*\}\}")

    for lang in SUPPORTED_LANGUAGES:
        loc_path = LOCALES_DIR / lang / "translation.json"
        assert loc_path.is_file(), f"Missing locale file for {lang}"
        flat = _flatten_locale(json.loads(loc_path.read_text(encoding="utf-8")))
        missing = set(en_flat) - set(flat)
        assert not missing, f"{lang} missing keys: {sorted(missing)[:10]}"

        for key, en_val in en_flat.items():
            val = flat[key]
            assert isinstance(val, str) and val.strip(), f"{lang}:{key} is empty"
            assert set(placeholder_re.findall(val)) == set(placeholder_re.findall(en_val)), (
                f"{lang}:{key} placeholder mismatch: {val!r} vs {en_val!r}"
            )

        # #304: no raw <strong> HTML tags in oidc_only_mode_desc.
        assert "<strong>" not in flat.get("settings.oidc_only_mode_desc", ""), lang

    # Polish CLDR plural forms (#304 / c88e834).
    pl_flat = _flatten_locale(json.loads((LOCALES_DIR / "pl" / "translation.json").read_text(encoding="utf-8")))
    for unit in ("year", "month", "day"):
        assert f"warranties.{unit}_few" in pl_flat
        assert f"warranties.{unit}_many" in pl_flat

    # /api/locales must return a non-empty display name for EVERY language (incl. Hebrew, Danish).
    r = client.get("/api/locales")
    assert r.status_code == 200
    body = r.get_json()
    locales_list = body.get("locales", body) if isinstance(body, dict) else body
    by_code = {item["code"]: item["name"] for item in locales_list}
    for lang in SUPPORTED_LANGUAGES:
        assert by_code.get(lang, "").strip(), f"/api/locales missing name for {lang}"
    assert by_code["he"] == "עברית"
    assert by_code["da"] == "Dansk"


# ---------------------------------------------------------------------------
# 8. Universal Invariants: HTML Assets, Scripts, CSS, Service Worker
#    (89f5c71, 0740780, 0.9.9.9, 0.9.9.4, a88d341, MISC-01, #197, #212, #303)
# ---------------------------------------------------------------------------

def test_prop_all_frontend_html_pages_have_valid_unique_local_assets_and_no_forbidden_externals():
    html_files = sorted(FRONTEND_DIR.glob("*.html"))
    assert html_files

    for page in html_files:
        raw_src = page.read_text(encoding="utf-8")
        # Strip HTML comments so commented-out legacy references are ignored.
        src = re.sub(r"<!--.*?-->", "", raw_src, flags=re.S)

        # Every local <script src="..."> and <link rel="stylesheet" href="..."> must exist on disk.
        script_srcs = re.findall(r'<script\b[^>]*\bsrc=["\']([^"\']+)["\']', src, re.I)
        link_hrefs = re.findall(r'<link\b[^>]*\bhref=["\']([^"\']+)["\']', src, re.I)

        normalized_scripts = []
        for s in script_srcs:
            assert "cdnjs.cloudflare.com" not in s, f"{page.name} loads remote CDN script {s}"
            assert "buymeacoffee.com" not in s, f"{page.name} loads remote buymeacoffee script {s}"
            assert "i18n-debug.js" not in s, f"{page.name} references deleted debug script"
            if not s.startswith(("http://", "https://", "//")):
                clean = s.split("?", 1)[0].lstrip("/")
                assert (FRONTEND_DIR / clean).is_file(), f"{page.name} broken script ref: {s}"
                normalized_scripts.append(clean)

        # No duplicate script includes on any page (0740780 status.js, 0.9.9.9 auth.js).
        assert len(normalized_scripts) == len(set(normalized_scripts)), (
            f"{page.name} has duplicate script includes: {normalized_scripts}"
        )

        for href in link_hrefs:
            assert "cdnjs.cloudflare.com" not in href, f"{page.name} loads remote CDN stylesheet {href}"
            if not href.startswith(("http://", "https://", "//", "data:")):
                clean = href.split("?", 1)[0].lstrip("/")
                assert (FRONTEND_DIR / clean).is_file(), f"{page.name} broken link ref: {href}"

        # No broken Unsplash URLs (#304 / ac79bfe).
        assert "images.unsplash.com" not in src, f"{page.name} contains broken Unsplash URL"

        # Any page with a mobile menu toggle button MUST include mobile-menu.js (a88d341).
        if 'id="mobileMenuToggle"' in src:
            assert any(s.endswith("mobile-menu.js") for s in normalized_scripts), (
                f"{page.name} has #mobileMenuToggle without mobile-menu.js"
            )

        # Every page except redirect-only helpers includes theme-loader.js (0.9.9.4).
        if page.name != "auth-redirect.html":
            assert any(s.endswith("theme-loader.js") for s in normalized_scripts), (
                f"{page.name} missing theme-loader.js"
            )


def test_prop_service_worker_precache_exists_and_skips_api_and_no_store():
    """MISC-01 (d81b807), 1.0.3 network-first scripts, #303 skip /api/ & no-store."""
    sw = (FRONTEND_DIR / "sw.js").read_text(encoding="utf-8")
    m = re.search(r"(?:ASSETS_TO_CACHE|PRECACHE_ASSETS|urlsToCache)\s*=\s*\[(.*?)\]", sw, re.S)
    assert m is not None, "Could not locate precache list in sw.js"
    entries = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
    assert entries
    for entry in entries:
        clean = entry.split("?", 1)[0].lstrip("/")
        if clean in ("", ".", "./"):
            continue
        assert (FRONTEND_DIR / clean).is_file(), f"sw.js precaches non-existent file: {entry}"

    assert "/api/" in sw
    assert "no-store" in sw
    # Per-URL fault-tolerant caching (never atomic cache.addAll() rollback, MISC-01).
    sw_no_comments = re.sub(r"//.*", "", sw)
    assert "cache.addAll(" not in sw_no_comments


@PURE_SETTINGS
@given(
    has_local_inv=st.booleans(),
    has_paperless_inv=st.booleans(),
    has_url_inv=st.booleans(),
    has_local_man=st.booleans(),
    has_paperless_man=st.booleans(),
    has_url_man=st.booleans(),
    has_url_other=st.booleans(),
)
def test_prop_warranty_card_shows_document_links_for_any_local_paperless_or_url_attachment(
    has_local_inv: bool,
    has_paperless_inv: bool,
    has_url_inv: bool,
    has_local_man: bool,
    has_paperless_man: bool,
    has_url_man: bool,
    has_url_other: bool,
):
    """0.10.1.7 (Paperless docs visible on cards) & 1.0.0 (URL-only docs visible without notes)."""
    bridge = get_node_bridge()
    w = {
        "id": 88,
        "user_id": 1,
        "product_name": "DocCheck",
        "purchase_date": "2025-01-01",
        "expiration_date": "2027-01-01",
        "is_lifetime": False,
        "serial_numbers": [],
        "tags": [],
        "notes": "",
        "invoice_path": "uploads/inv.pdf" if has_local_inv else None,
        "paperless_invoice_id": 101 if has_paperless_inv else None,
        "invoice_url": "https://example.com/inv.pdf" if has_url_inv else None,
        "manual_path": "uploads/man.pdf" if has_local_man else None,
        "paperless_manual_id": 102 if has_paperless_man else None,
        "manual_url": "https://example.com/man.pdf" if has_url_man else None,
        "other_document_url": "https://example.com/other.pdf" if has_url_other else None,
    }
    res = bridge.call(
        "render_warranty_can_edit",
        warranty=w,
        user={"id": 1, "username": "owner", "is_admin": False},
        isGlobalView=False,
    )
    html = res["html"]
    any_doc = any([
        has_local_inv, has_paperless_inv, has_url_inv,
        has_local_man, has_paperless_man, has_url_man, has_url_other,
    ])
    if any_doc:
        assert "document-link" in html or "openSecureFile" in html or "openPaperlessDocument" in html or "https://example.com/" in html


def test_prop_html_form_and_i18n_regressions_product_url_other_doc_accept_and_loading_guard():
    """0.9.9.7 productUrl type=text, #222 otherDocument accepts PDF/images,
    0.9.9.4 single darkMode key, #306 dynamic fields clear data-i18n."""
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    settings_js = (FRONTEND_DIR / "settings-new.js").read_text(encoding="utf-8")
    i18n_js = (FRONTEND_DIR / "js" / "i18n.js").read_text(encoding="utf-8")

    # 0.9.9.7: productUrl must be type="text" so hidden wizard tabs don't trigger unfocusable errors.
    m_url = re.search(r'<input[^>]*id=["\']productUrl["\'][^>]*>', index_html)
    assert m_url and 'type="text"' in m_url.group(0)

    # #222: otherDocument picker accepts PDF & image formats in addition to archives.
    m_other = re.search(r'<input[^>]*id=["\']otherDocument["\'][^>]*>', index_html)
    assert m_other is not None
    for ext in (".pdf", ".png", ".jpg", ".zip"):
        assert ext in m_other.group(0).lower(), f"otherDocument missing {ext}"

    # #306: Settings clears data-i18n on dynamic profile fields so translatePage() can't revert to Loading...
    assert "removeAttribute('data-i18n')" in settings_js or 'removeAttribute("data-i18n")' in settings_js

    # #306: updateDynamicTitles runs inside translatePage after [data-i18n] updates.
    assert "updateDynamicTitles" in i18n_js

    # 0.9.9.4: legacy user-prefixed darkMode keys stay removed.
    for js_file in (FRONTEND_DIR / "theme-loader.js", FRONTEND_DIR / "status.js"):
        src = js_file.read_text(encoding="utf-8")
        assert "user_darkMode" not in src and "admin_darkMode" not in src


def test_prop_css_regressions_toast_clickthrough_popover_zindex_and_no_100vw_footer_overflow():
    """#197 toast pointer-events, f41e173 Total Value z-index, 0.10.1.3 / 1.0.0 no 100vw footer, #319 retirement."""
    style = (FRONTEND_DIR / "style.css").read_text(encoding="utf-8")
    settings_css = (FRONTEND_DIR / "settings-styles.css").read_text(encoding="utf-8")

    assert "pointer-events: none" in style
    assert ".toast-fade-out" in style
    assert "visibility: hidden" in style
    assert "images.unsplash.com" not in style
    assert "100vw" not in style
    assert "-50vw" not in settings_css
    assert not (FRONTEND_DIR / "footer-fix.js").exists()
    assert not (FRONTEND_DIR / "script.js").exists()


# ---------------------------------------------------------------------------
# 9. Universal Invariants: Migrations, Compose, Nginx, Supervisord, Requirements
# ---------------------------------------------------------------------------

def test_prop_all_sql_migrations_avoid_hardcoded_db_and_format_conflicts_and_guard_createrole():
    """0.9.9.7 hardcoded DB name, 0.10.1.6 format string mix, 0.10.1.7 & 1.0.1 safe CREATEROLE."""
    sql_files = sorted((BACKEND_DIR / "migrations").glob("*.sql"))
    assert len(sql_files) >= 50

    for sql_file in sql_files:
        text = sql_file.read_text(encoding="utf-8")
        # 0.9.9.7: no hardcoded 'warranty_db' database name in GRANT/ALTER statements.
        assert not re.search(r"\bDATABASE\s+warranty_db\b", text, re.I), sql_file.name

        # 0.10.1.6: if a migration uses Python %(name)s parameter placeholders, any
        # RAISE NOTICE format string must escape literal '%' as '%%' so psycopg2 never fails.
        if re.search(r"%\([a-zA-Z_][a-zA-Z0-9_]*\)s", text):
            for raise_line in re.findall(r"RAISE\s+NOTICE\s+'([^']*)'", text, re.I):
                stripped = re.sub(r"%\([a-zA-Z_][a-zA-Z0-9_]*\)s", "", raise_line).replace("%%", "")
                assert "%" not in stripped, (
                    f"{sql_file.name} mixes %(param)s with unescaped '%' in RAISE NOTICE: {raise_line!r}"
                )

        # 0.10.1.7 & 1.0.1: any CREATEROLE grant/alter must live inside an exception-safe DO block.
        if "CREATEROLE" in text.upper():
            assert "EXCEPTION" in text.upper(), f"{sql_file.name} uses CREATEROLE without EXCEPTION handler"


def test_prop_all_compose_files_valid_yaml_no_secret_or_db_defaults_and_no_init_sql():
    """CFG-05 (627bbd9), CFG-06 (1c53fbf), #221 (40cbac9), 0a91742."""
    for rel in ("docker-compose.yml", "Docker/docker-compose.yml"):
        raw = (REPO_ROOT / rel).read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw)
        assert isinstance(parsed, dict) and "services" in parsed, rel
        assert "backend/init.sql" not in raw, f"{rel} mounts non-existent backend/init.sql"
        assert "APP_SECRET_KEY" not in raw, f"{rel} references wrong APP_SECRET_KEY variable"
        assert "your_secret_key" not in raw.lower(), f"{rel} contains known SECRET_KEY default"
        assert not re.search(r"SECRET_KEY=\$\{SECRET_KEY:-[^}]+\}", raw), (
            f"{rel} provides a non-empty SECRET_KEY default"
        )
        assert not re.search(r"DB_ADMIN_PASSWORD=\$\{DB_ADMIN_PASSWORD:-[^}]+\}", raw), (
            f"{rel} provides a non-empty DB_ADMIN_PASSWORD default"
        )


def test_prop_nginx_supervisord_and_requirements_invariants():
    """CFG-08, #211, #238, #303, #293, a94fa74, #318 nginx-wrapper cp."""
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    assert "server_tokens off;" in nginx
    assert not re.search(r"error_log\s+\S+\s+debug\s*;", nginx)
    assert "/test-uploads" not in nginx
    assert "X-Debug-Message" not in nginx
    assert "$http_host" in nginx
    assert "X-Content-Type-Options" in nginx
    assert "Content-Security-Policy" in nginx

    wrapper = (REPO_ROOT / "Docker" / "nginx-wrapper.sh").read_text(encoding="utf-8")
    assert "cp /run/nginx-init/default.conf" in wrapper
    assert "mv /run/nginx-init/default.conf" not in wrapper

    sup = (REPO_ROOT / "Docker" / "supervisord.conf").read_text(encoding="utf-8")
    assert "HOME=" in sup and "/home/warracker" in sup

    reqs = (BACKEND_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^packaging==", reqs, re.M), "#293: packaging must be pinned explicitly"
    assert re.search(r"^psycogreen==", reqs, re.M), "#239: psycogreen must be pinned"
