"""Property-based tests for input validation, date parsing, warranty duration math,
claims validation, URL normalization, and bcrypt password-length boundaries.

Historical bugs turned into universal properties:
  - CSV-04 (b8833e8, 80e304f): unambiguous date allow-list (ISO + named months),
    rejecting ambiguous numeric dates in CSV import and claim endpoints.
  - Whitespace-only product name (7fe84e7) & >255 char product name (ff8440b, 5979f9d).
  - Serial number >255 chars returning 500 instead of 400 (7f66984).
  - Tag name >50 chars returning 500 (5d41301) & cross-user tag name collisions
    (0.9.9.9 / migration 024_fix_tags_constraint.sql).
  - Warranty duration math: empty strings default to 0 (0.9.9.6), months >= 12 and
    days >= 366 allowed (0.10.1.6 / migration 042), negative / >999 years / all-zero
    rejected, expiration_date < purchase_date rejected (5979f9d, ff8440b).
  - Expiry change history transitions & 255-char reason limit (#209, 7fb987a).
  - Bcrypt 72-byte UTF-8 password limit returning 500 (586872e).
  - Claim status validation (5979f9d), claim on voided warranty (2ba0300),
    optional empty description/resolution causing 500 (#122, 0.10.1.11).
  - Archive/void endpoints returning 500 on empty JSON body (b5286f4).
  - Web URL validation & scheme/control-character blocking (#303 M-01, #42).
  - Database Decimal serialization (c07d207).
"""
from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from dateutil.relativedelta import relativedelta
from hypothesis import assume, given
from hypothesis import strategies as st

from backend.auth_utils import is_password_too_long, is_valid_email, is_valid_password
from backend.warranties_routes import (
    CSV_DATE_FORMATS,
    _add_warranty_duration,
    _validate_http_url,
    convert_decimals as warranty_convert_decimals,
    parse_unambiguous_date,
)
from property_helpers import (
    API_SETTINGS,
    PURE_SETTINGS,
    multibyte_over72_passwords,
    pg_safe_chars,
    unicode_whitespace_strings,
    valid_dates,
)

VALID_CLAIM_STATUSES = {
    "Submitted",
    "In Review",
    "Approved",
    "Denied",
    "Resolved",
    "Completed",
    "Cancelled",
}


# ---------------------------------------------------------------------------
# 1. Unambiguous Date Parsing (CSV-04: b8833e8, 80e304f)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    d=valid_dates,
    fmt=st.sampled_from(CSV_DATE_FORMATS),
    case_mode=st.sampled_from(["orig", "lower", "upper"]),
    lead_ws=st.sampled_from(["", " ", "  ", "\t"]),
    trail_ws=st.sampled_from(["", " ", "  ", "\t"]),
)
def test_prop_parse_unambiguous_date_accepts_all_allowed_formats(
    d: dt.date, fmt: str, case_mode: str, lead_ws: str, trail_ws: str
):
    rendered = d.strftime(fmt)
    if case_mode == "lower":
        rendered = rendered.lower()
    elif case_mode == "upper":
        rendered = rendered.upper()
    assert parse_unambiguous_date(f"{lead_ws}{rendered}{trail_ws}") == d


@PURE_SETTINGS
@given(
    d=valid_dates,
    hour=st.integers(0, 23),
    minute=st.integers(0, 59),
    second=st.integers(0, 59),
)
def test_prop_parse_unambiguous_date_passes_date_and_datetime_through(
    d: dt.date, hour: int, minute: int, second: int
):
    assert parse_unambiguous_date(d) == d
    assert parse_unambiguous_date(dt.datetime(d.year, d.month, d.day, hour, minute, second)) == d


@PURE_SETTINGS
@given(
    a=st.integers(1, 12),
    b=st.integers(1, 28),
    year=st.integers(1970, 2099),
    style=st.sampled_from(["slash_mdy", "slash_ymd", "dot_dmy", "dash_mdy", "dash_dmy"]),
)
def test_prop_parse_unambiguous_date_rejects_all_ambiguous_numeric_formats(
    a: int, b: int, year: int, style: str
):
    if style == "slash_mdy":
        raw = f"{a:02d}/{b:02d}/{year}"
    elif style == "slash_ymd":
        raw = f"{year}/{a:02d}/{b:02d}"
    elif style == "dot_dmy":
        raw = f"{b:02d}.{a:02d}.{year}"
    elif style == "dash_mdy":
        raw = f"{a:02d}-{b:02d}-{year}"
    else:
        raw = f"{b:02d}-{a:02d}-{year}"
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_unambiguous_date(raw)


@PURE_SETTINGS
@given(
    bad=st.one_of(
        unicode_whitespace_strings,
        st.sampled_from([
            "2024-02-30", "2023-02-29", "2025-13-01", "2025-00-10",
            "2025-04-31", "2025-01-00", "March 3 2026x", "not a date",
        ]),
        st.none(),
        st.integers(),
    )
)
def test_prop_parse_unambiguous_date_rejects_invalid_and_empty_inputs(bad):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_unambiguous_date(bad)


# ---------------------------------------------------------------------------
# 2. Password 72-Byte UTF-8 Limit & Strength / Email Validation (586872e)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(password=st.text(alphabet=pg_safe_chars, min_size=0, max_size=120))
def test_prop_is_password_too_long_matches_exact_utf8_byte_limit(password: str):
    assert is_password_too_long(password) is (len(password.encode("utf-8")) > 72)


@PURE_SETTINGS
@given(password=multibyte_over72_passwords())
def test_prop_multibyte_passwords_exceeding_72_bytes_are_always_flagged(password: str):
    assert len(password.encode("utf-8")) > 72
    assert is_password_too_long(password) is True


@PURE_SETTINGS
@given(password=st.text(alphabet=pg_safe_chars, min_size=0, max_size=40))
def test_prop_is_valid_password_exact_character_class_invariant(password: str):
    expected = (
        len(password) >= 8
        and any("A" <= c <= "Z" for c in password)
        and any("a" <= c <= "z" for c in password)
        and any("0" <= c <= "9" for c in password)
    )
    assert is_valid_password(password) is expected


@PURE_SETTINGS
@given(email=st.text(alphabet=pg_safe_chars, min_size=0, max_size=80))
def test_prop_is_valid_email_never_raises_and_requires_at_and_domain_dot(email: str):
    res = is_valid_email(email)
    assert isinstance(res, bool)
    if res:
        assert "@" in email
        local, domain = email.split("@", 1)
        assert local and "." in domain


@API_SETTINGS
@given(overlong_pw=multibyte_over72_passwords())
def test_prop_over72_byte_passwords_return_400_never_500_across_auth_endpoints(
    client, user_factory, overlong_pw: str
):
    uname = f"pw72_{uuid.uuid4().hex[:8]}"
    # Register must reject with 400 (never 500 ValueError from bcrypt).
    r_reg = client.post("/api/auth/register", json={
        "username": uname,
        "email": f"{uname}@test.local",
        "password": overlong_pw,
    })
    assert r_reg.status_code == 400, r_reg.get_data(as_text=True)

    # Login with overlong password must return 400 (never 500).
    r_login = client.post("/api/auth/login", json={
        "username": uname,
        "password": overlong_pw,
    })
    assert r_login.status_code == 400, r_login.get_data(as_text=True)

    # Password reset completion with overlong password must return 400.
    r_reset = client.post("/api/auth/password/reset", json={
        "token": "dummy-token",
        "password": overlong_pw,
    })
    assert r_reset.status_code == 400, r_reset.get_data(as_text=True)


# ---------------------------------------------------------------------------
# 3. URL Validation & Scheme / Control-Char Blocking (#303 M-01, #42)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    scheme=st.sampled_from(["javascript", "data", "vbscript", "file", "ftp", "blob", "about", "JAVASCRIPT", "DaTa"]),
    payload=st.text(alphabet=st.characters(min_codepoint=33, max_codepoint=126), min_size=1, max_size=30),
)
def test_prop_validate_http_url_rejects_all_non_http_schemes(scheme: str, payload: str):
    with pytest.raises(ValueError):
        _validate_http_url(f"{scheme}:{payload}")


@PURE_SETTINGS
@given(
    ctrl=st.integers(min_value=0, max_value=31).map(chr) | st.just("\x7f"),
    prefix=st.sampled_from(["https://example.com/", "http://host.org/a", "example.com/p"]),
    suffix=st.sampled_from(["x", "path", "1"]),
)
def test_prop_validate_http_url_rejects_embedded_control_characters(
    ctrl: str, prefix: str, suffix: str
):
    with pytest.raises(ValueError):
        _validate_http_url(f"{prefix}{ctrl}{suffix}")


@PURE_SETTINGS
@given(
    host=st.from_regex(r"[a-z][a-z0-9]{1,12}\.(com|org|net|io)", fullmatch=True),
    path=st.from_regex(r"(/[a-zA-Z0-9._~-]{1,12}){0,3}", fullmatch=True),
    scheme=st.sampled_from(["http://", "https://", ""]),
)
def test_prop_validate_http_url_accepts_and_normalizes_valid_urls(
    host: str, path: str, scheme: str
):
    raw = f"{scheme}{host}{path}"
    out = _validate_http_url(raw)
    if scheme:
        assert out == raw
    else:
        assert out == f"https://{raw}"
    # Protocol-relative URLs are always rejected.
    with pytest.raises(ValueError):
        _validate_http_url(f"//{host}{path}")


@PURE_SETTINGS
@given(ws=unicode_whitespace_strings)
def test_prop_validate_http_url_passes_none_and_blank_through(ws: str):
    assert _validate_http_url(None) is None
    assert _validate_http_url(ws) == ""


# ---------------------------------------------------------------------------
# 4. Decimal Serialization (c07d207)
# ---------------------------------------------------------------------------

_json_decimal_tree = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(-10**6, 10**6),
        st.decimals(min_value=Decimal("-100000"), max_value=Decimal("100000"), places=2, allow_nan=False, allow_infinity=False),
        st.text(alphabet=pg_safe_chars, max_size=15),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(st.text(alphabet="abcdef_", min_size=1, max_size=6), children, max_size=4),
    ),
    max_leaves=12,
)


@PURE_SETTINGS
@given(tree=_json_decimal_tree)
def test_prop_convert_decimals_eliminates_all_decimals_consistently(tree):
    r1 = warranty_convert_decimals(tree)

    def _assert_no_decimals(node):
        assert not isinstance(node, Decimal)
        if isinstance(node, dict):
            for v in node.values():
                _assert_no_decimals(v)
        elif isinstance(node, list):
            for item in node:
                _assert_no_decimals(item)

    _assert_no_decimals(r1)


@PURE_SETTINGS
@given(
    purchase_date=st.dates(min_value=dt.date(1970, 1, 1), max_value=dt.date(2099, 12, 31)),
    years=st.integers(0, 100),
    months=st.integers(0, 240),
    days=st.integers(0, 4000),
)
def test_prop_add_warranty_duration_matches_relativedelta_exactly(
    purchase_date: dt.date, years: int, months: int, days: int
):
    """PR #318 (9d39641): fast pure-Python _add_warranty_duration must match
    dateutil.relativedelta(years=..., months=..., days=...) across all dates
    including leap days (Feb 29), month ends (Jan 31 + 1m), and large durations."""
    expected = purchase_date + relativedelta(years=years, months=months, days=days)
    actual = _add_warranty_duration(purchase_date, years=years, months=months, days=days)
    assert actual == expected


# ---------------------------------------------------------------------------
# 5. API Validation Properties: Product Name, Serials, Tags, Durations, Dates, Claims
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def val_user(admin_user, user_factory):
    return user_factory()


@pytest.fixture(scope="module")
def val_user_b(admin_user, user_factory):
    return user_factory()


@API_SETTINGS
@given(ws=unicode_whitespace_strings)
def test_prop_whitespace_only_product_name_always_rejected(client, val_user, ws: str):
    r = client.post(
        "/api/warranties",
        headers=val_user["headers"],
        data={
            "product_name": ws,
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
        },
    )
    assert r.status_code == 400, r.get_data(as_text=True)


@API_SETTINGS
@given(
    extra_len=st.integers(1, 200),
    char=st.sampled_from(["a", "X", "é", "9"]),
)
def test_prop_overlong_product_name_and_serial_return_400_with_codes(
    client, val_user, extra_len: int, char: str
):
    overlong = char * (255 + extra_len)

    r_name = client.post(
        "/api/warranties",
        headers=val_user["headers"],
        data={
            "product_name": overlong,
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
        },
    )
    assert r_name.status_code == 400
    assert r_name.get_json().get("code") == "product_name_too_long"

    r_serial = client.post(
        "/api/warranties",
        headers=val_user["headers"],
        data={
            "product_name": "ValidProduct",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
            "serial_numbers[]": [overlong],
        },
    )
    assert r_serial.status_code == 400
    assert r_serial.get_json().get("code") == "serial_number_too_long"


@API_SETTINGS
@given(
    extra_len=st.integers(1, 80),
    char=st.sampled_from(["t", "Z", "ü"]),
)
def test_prop_overlong_tag_names_return_400_never_500(client, val_user, extra_len: int, char: str):
    r = client.post(
        "/api/tags",
        headers=val_user["headers"],
        json={"name": char * (50 + extra_len), "color": "#112233"},
    )
    assert r.status_code == 400, r.get_data(as_text=True)


@API_SETTINGS
@given(
    tag_core=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
        min_size=1,
        max_size=25,
    )
)
def test_prop_different_users_can_create_identically_named_tags(
    client, val_user, val_user_b, tag_core: str
):
    """Migration 024_fix_tags_constraint.sql: uniqueness is per-(name, user_id)."""
    tag_name = f"{tag_core}_{uuid.uuid4().hex[:6]}"
    r1 = client.post("/api/tags", headers=val_user["headers"], json={"name": tag_name, "color": "#123456"})
    assert r1.status_code in (200, 201), r1.get_data(as_text=True)
    # Same user duplicate must fail cleanly (409 or 400, never 500).
    r1_dup = client.post("/api/tags", headers=val_user["headers"], json={"name": tag_name, "color": "#123456"})
    assert r1_dup.status_code in (400, 409), r1_dup.get_data(as_text=True)
    # Different user MUST succeed with the exact same tag name.
    r2 = client.post("/api/tags", headers=val_user_b["headers"], json={"name": tag_name, "color": "#654321"})
    assert r2.status_code in (200, 201), r2.get_data(as_text=True)


@API_SETTINGS
@given(
    purchase=st.dates(min_value=dt.date(2000, 1, 1), max_value=dt.date(2040, 12, 31)),
    years=st.integers(0, 50),
    months=st.integers(0, 48),   # >11 months explicitly allowed (0.10.1.6 / migration 042)
    days=st.integers(0, 800),    # >365 days explicitly allowed (0.10.1.6 / migration 042)
    use_empty_for_zero=st.booleans(),
)
def test_prop_duration_calculation_matches_relativedelta_and_allows_large_months_days(
    client, val_user, db_connection,
    purchase: dt.date, years: int, months: int, days: int, use_empty_for_zero: bool,
):
    assume(years > 0 or months > 0 or days > 0)
    expected_exp = purchase + relativedelta(years=years, months=months, days=days)
    data = {
        "product_name": f"Dur_{uuid.uuid4().hex[:6]}",
        "purchase_date": purchase.isoformat(),
        "warranty_duration_years": "" if (use_empty_for_zero and years == 0) else str(years),
        "warranty_duration_months": "" if (use_empty_for_zero and months == 0) else str(months),
        "warranty_duration_days": "" if (use_empty_for_zero and days == 0) else str(days),
    }
    r = client.post("/api/warranties", headers=val_user["headers"], data=data)
    assert r.status_code == 201, r.get_data(as_text=True)
    wid = r.get_json()["id"]
    with db_connection.cursor() as cur:
        cur.execute("SELECT expiration_date FROM warranties WHERE id = %s", (wid,))
        stored_exp = cur.fetchone()[0]
    assert stored_exp == expected_exp
    assert stored_exp >= purchase


@API_SETTINGS
@given(
    purchase=st.dates(min_value=dt.date(2001, 1, 1), max_value=dt.date(2050, 12, 31)),
    delta_days=st.integers(-3650, 3650),
)
def test_prop_exact_expiration_before_vs_on_or_after_purchase(
    client, val_user, db_connection, purchase: dt.date, delta_days: int
):
    expiration = purchase + dt.timedelta(days=delta_days)
    r = client.post(
        "/api/warranties",
        headers=val_user["headers"],
        data={
            "product_name": f"Exact_{uuid.uuid4().hex[:6]}",
            "purchase_date": purchase.isoformat(),
            "exact_expiration_date": expiration.isoformat(),
        },
    )
    if delta_days < 0:
        assert r.status_code == 400
        assert r.get_json().get("code") == "expiration_before_purchase"
    else:
        assert r.status_code == 201, r.get_data(as_text=True)
        wid = r.get_json()["id"]
        with db_connection.cursor() as cur:
            cur.execute(
                "SELECT expiration_date, warranty_duration_years, warranty_duration_months, warranty_duration_days "
                "FROM warranties WHERE id = %s",
                (wid,),
            )
            row = cur.fetchone()
        assert row == (expiration, 0, 0, 0)


@API_SETTINGS
@given(
    bad_status=st.text(alphabet=pg_safe_chars, min_size=1, max_size=30).filter(
        lambda s: s.strip() not in VALID_CLAIM_STATUSES
    ),
    empty_desc=st.sampled_from(["", None]),
    empty_res=st.sampled_from(["", None]),
)
def test_prop_claims_validation_empty_optionals_and_void_blocking(
    client, val_user, warranty_factory, bad_status: str, empty_desc, empty_res
):
    w = warranty_factory(val_user["headers"], product_name=f"Clm_{uuid.uuid4().hex[:6]}")
    assert w.status_code == 201
    wid = w.get_json()["id"]

    # Invalid claim status must be rejected with stable error code + valid_statuses.
    r_bad = client.post(
        f"/api/warranties/{wid}/claims",
        headers=val_user["headers"],
        json={"claim_date": "2025-06-01", "status": bad_status},
    )
    assert r_bad.status_code == 400
    body = r_bad.get_json()
    assert body.get("code") == "invalid_claim_status"
    assert isinstance(body.get("valid_statuses"), list)

    # Empty/null description & resolution must succeed (#122, 0.10.1.11).
    payload = {"claim_date": "15 Jun 2025", "status": "Submitted"}
    if empty_desc is not None:
        payload["description"] = empty_desc
    if empty_res is not None:
        payload["resolution"] = empty_res
    r_ok = client.post(f"/api/warranties/{wid}/claims", headers=val_user["headers"], json=payload)
    assert r_ok.status_code == 201, r_ok.get_data(as_text=True)

    # Empty JSON body on archive/void must return 400, never 500 (b5286f4).
    r_arch_empty = client.patch(f"/api/warranties/{wid}/archive", headers=val_user["headers"], json={})
    assert r_arch_empty.status_code == 400
    r_void_empty = client.patch(f"/api/warranties/{wid}/void", headers=val_user["headers"], json={})
    assert r_void_empty.status_code == 400

    # Voided warranty blocks new claims with code warranty_voided (2ba0300).
    assert client.patch(f"/api/warranties/{wid}/void", headers=val_user["headers"], json={"voided": True}).status_code == 200
    r_void_clm = client.post(
        f"/api/warranties/{wid}/claims",
        headers=val_user["headers"],
        json={"claim_date": "2025-07-01", "status": "Submitted"},
    )
    assert r_void_clm.status_code == 400
    assert r_void_clm.get_json().get("code") == "warranty_voided"

    # Un-voiding restores claim creation.
    assert client.patch(f"/api/warranties/{wid}/void", headers=val_user["headers"], json={"voided": False}).status_code == 200
    r_restored = client.post(
        f"/api/warranties/{wid}/claims",
        headers=val_user["headers"],
        json={"claim_date": "2025-07-02", "status": "Submitted"},
    )
    assert r_restored.status_code == 201


@API_SETTINGS
@given(
    new_offset_days=st.integers(1, 1500),
    reason_len=st.integers(0, 320),
)
def test_prop_expiry_history_records_exact_transitions_and_enforces_reason_limit(
    client, val_user, warranty_factory, new_offset_days: int, reason_len: int
):
    """Issue #209 & 7fb987a: expiry transitions recorded iff expiry changes; reason <= 255."""
    r = warranty_factory(
        val_user["headers"],
        product_name=f"Hist_{uuid.uuid4().hex[:6]}",
        purchase_date="2025-01-01",
        exact_expiration_date="2026-01-01",
    )
    assert r.status_code == 201
    wid = r.get_json()["id"]
    new_exp = (dt.date(2026, 1, 1) + dt.timedelta(days=new_offset_days)).isoformat()
    reason = "r" * reason_len

    r_upd = client.put(
        f"/api/warranties/{wid}",
        headers=val_user["headers"],
        data={
            "product_name": "UpdatedName",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": new_exp,
            "expiry_change_reason": reason,
        },
    )
    if reason_len > 255:
        assert r_upd.status_code == 400
    else:
        assert r_upd.status_code == 200, r_upd.get_data(as_text=True)
        hist = client.get(f"/api/warranties/{wid}/expiry-history", headers=val_user["headers"]).get_json()
        entries = hist["history"] if isinstance(hist, dict) else hist
        assert len(entries) == 1
        assert entries[0]["previous_expiration_date"] == "2026-01-01"
        assert entries[0]["new_expiration_date"] == new_exp
        # Non-expiry edit must NOT add another history row.
        r_noop = client.put(
            f"/api/warranties/{wid}",
            headers=val_user["headers"],
            data={
                "product_name": "UpdatedAgain",
                "purchase_date": "2025-01-01",
                "exact_expiration_date": new_exp,
            },
        )
        assert r_noop.status_code == 200
        hist2 = client.get(f"/api/warranties/{wid}/expiry-history", headers=val_user["headers"]).get_json()
        entries2 = hist2["history"] if isinstance(hist2, dict) else hist2
        assert len(entries2) == 1


@API_SETTINGS
@given(
    currency=st.sampled_from(["EUR", "GBP", "RSD", "JPY", "NOK", "CAD"]),
)
def test_prop_editing_warranty_without_currency_preserves_stored_currency(
    client, val_user, warranty_factory, db_connection, currency: str
):
    """29f88a7 (1.0.3): editing a warranty without sending currency preserves existing currency."""
    r = warranty_factory(
        val_user["headers"],
        product_name=f"KeepCcy_{uuid.uuid4().hex[:6]}",
        currency=currency,
    )
    assert r.status_code == 201
    wid = r.get_json()["id"]

    ru = client.put(
        f"/api/warranties/{wid}",
        headers=val_user["headers"],
        data={
            "product_name": "KeepCcyUpdated",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
        },
    )
    assert ru.status_code == 200, ru.get_data(as_text=True)
    with db_connection.cursor() as cur:
        cur.execute("SELECT currency FROM warranties WHERE id = %s", (wid,))
        assert cur.fetchone()[0] == currency


@API_SETTINGS
@given(
    note_texts=st.lists(
        st.from_regex(r"Note [A-Za-z0-9_-]{3,20}", fullmatch=True),
        min_size=2,
        max_size=5,
    )
)
def test_prop_team_notes_newest_and_oldest_sort_and_delete_permissions(
    client, admin_user, val_user, val_user_b, warranty_factory, note_texts: list[str]
):
    """#307 (09176a6) & 6d9b5b3 & 7fb987a: team notes default to newest-first,
    ?sort=oldest reverses order, and deletion is allowed only for author/owner/admin."""
    r = warranty_factory(val_user["headers"], product_name=f"Notes_{uuid.uuid4().hex[:6]}")
    assert r.status_code == 201
    wid = r.get_json()["id"]

    created_ids = []
    for txt in note_texts:
        rn = client.post(
            f"/api/warranties/{wid}/notes",
            headers=val_user["headers"],
            json={"text": txt},
        )
        assert rn.status_code == 201, rn.get_data(as_text=True)
        created_ids.append(rn.get_json()["id"])

    # Default, sort=newest, and unrecognized sort return descending order; sort=oldest/asc return ascending.
    default_list = client.get(f"/api/warranties/{wid}/notes", headers=val_user["headers"]).get_json()
    newest_list = client.get(f"/api/warranties/{wid}/notes?sort=newest", headers=val_user["headers"]).get_json()
    fallback_list = client.get(f"/api/warranties/{wid}/notes?sort=bogus", headers=val_user["headers"]).get_json()
    oldest_list = client.get(f"/api/warranties/{wid}/notes?sort=oldest", headers=val_user["headers"]).get_json()
    asc_list = client.get(f"/api/warranties/{wid}/notes?sort=asc", headers=val_user["headers"]).get_json()

    assert [e["id"] for e in default_list] == list(reversed(created_ids))
    assert [e["id"] for e in newest_list] == list(reversed(created_ids))
    assert [e["id"] for e in fallback_list] == list(reversed(created_ids))
    assert [e["id"] for e in oldest_list] == created_ids
    assert [e["id"] for e in asc_list] == created_ids

    # Non-owner, non-author, non-admin cannot delete owner's note entry.
    r_forbid = client.delete(
        f"/api/warranties/{wid}/notes/{created_ids[0]}",
        headers=val_user_b["headers"],
    )
    assert r_forbid.status_code == 403

    # Admin CAN delete the note entry.
    r_admin_del = client.delete(
        f"/api/warranties/{wid}/notes/{created_ids[0]}",
        headers=admin_user["headers"],
    )
    assert r_admin_del.status_code == 200
