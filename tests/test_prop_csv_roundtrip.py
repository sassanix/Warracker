"""Property-based tests for CSV export/import round-tripping, formula
neutralization, header normalization, savepoint isolation, short-row handling,
duplicate suffixing, and currency defaults.

Historical bugs turned into universal properties:
  - CSV-02 (db09e9e, 80e304f): formula-leading values (=, +, -, @, \\t, \\r) are
    neutralized identically by both importExport.js and status.js and stripped
    cleanly on re-import.
  - CSV export/import data loss & comma-tag corruption (85d75e7): all 17 columns
    (including Notes, Currency, ModelNumber, WarrantyType) and tags/serials
    containing commas round-trip intact via JSON-encoded list cells.
  - Legacy CSV export '#' truncation (#245 / 0750d6f): '#' inside product names,
    notes, tags, and serials survives export -> import intact.
  - BOM / mixed-case / whitespace CSV headers rejected (#236 / 65f184c).
  - Overlong ProductName leaking Postgres error & short-row NoneType crash (8628690).
  - Oversized CSV field (>128KB) returning 500 instead of 400 (c6f2e02).
  - CSV-01 (2046d74) & pool autocommit leak (53aa04e): per-row savepoints confine
    failures so success_count matches committed DB rows and autocommit stays False.
  - CSV-03 (2046d74): duplicate suffixing produces unique sequential names.
  - CSV import defaulting to USD instead of user's currency (0.10.1.1, #289).
"""
from __future__ import annotations

import datetime as dt
import io
import uuid

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from backend import db_handler
from backend.statistics_routes import CURRENCY_SYMBOL_TO_CODE
from property_helpers import (
    API_SETTINGS,
    PURE_SETTINGS,
    csv_formula_strings,
    get_node_bridge,
    pg_safe_chars,
)

FULL_HEADERS = [
    "ProductName",
    "PurchaseDate",
    "IsLifetime",
    "WarrantyDurationYears",
    "WarrantyDurationMonths",
    "WarrantyDurationDays",
    "ExpirationDate",
    "Status",
    "PurchasePrice",
    "SerialNumber",
    "ProductURL",
    "Tags",
    "Vendor",
    "Notes",
    "Currency",
    "ModelNumber",
    "WarrantyType",
]

# Characters that survive CSV strip() + PostgreSQL UTF-8 cleanly.
_csv_cell_chars = st.characters(
    blacklist_categories=("Cs", "Cc"),
    blacklist_characters=("\x00",),
)
# Trimmed non-empty string with interesting punctuation (#, commas, quotes, formula prefixes).
_interesting_text = st.builds(
    lambda prefix, core, suffix: (prefix + core + suffix).strip(),
    st.sampled_from(["", "=", "+", "-", "@", "#"]),
    st.text(alphabet=st.one_of(st.sampled_from(list("abcXYZ0123 ,#\"'-_+/()")), _csv_cell_chars), min_size=1, max_size=28),
    st.sampled_from(["", "#end", ",tail"]),
).filter(lambda s: 1 <= len(s) <= 80 and s == s.strip() and not s.startswith(("\t", "\r")))


def _post_csv(client, headers, body_bytes: bytes, filename: str = "import.csv"):
    return client.post(
        "/api/warranties/import",
        headers=headers,
        data={"csv_file": (io.BytesIO(body_bytes), filename)},
        content_type="multipart/form-data",
    )


# ---------------------------------------------------------------------------
# 1. CSV-02 Formula Neutralization Parity & Safety (Real JS in Node)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(value=st.one_of(csv_formula_strings, st.text(alphabet=pg_safe_chars, min_size=0, max_size=60)))
def test_prop_both_js_exporters_neutralize_formulas_identically(value: str):
    bridge = get_node_bridge()
    res = bridge.call("neutralize_csv_both", value=value)
    assert res["main"] == res["status"], f"Exporter drift for {value!r}: {res}"

    out = res["main"]
    stripped_spaces = value.lstrip(" ")
    first_non_space = stripped_spaces[0] if stripped_spaces else ""
    stripped_ws = value.lstrip()
    first_non_ws = stripped_ws[0] if stripped_ws else ""

    # Note: JS String.prototype.trimStart() strips Unicode whitespace too; check trigger invariant.
    if first_non_space in ("\t", "\r") or first_non_ws in ("=", "+", "-", "@"):
        assert out == "\t" + value
        assert out.startswith("\t")
    else:
        # Either unchanged or neutralized if leading Unicode whitespace preceded a trigger.
        assert out in (value, "\t" + value)
        if out == value and value:
            assert first_non_space not in ("\t", "\r")
            assert first_non_ws not in ("=", "+", "-", "@")


# ---------------------------------------------------------------------------
# 2. Full 17-Column Export (Node) -> Import (Flask+Postgres) Round-Trip
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def csv_user(admin_user, user_factory):
    return user_factory()


@API_SETTINGS
@given(
    product_core=_interesting_text,
    vendor=_interesting_text,
    notes=_interesting_text,
    model_number=_interesting_text,
    warranty_type=_interesting_text,
    purchase_date=st.dates(min_value=dt.date(2020, 1, 1), max_value=dt.date(2030, 12, 31)),
    is_lifetime=st.booleans(),
    duration_days=st.integers(1, 730),
    price_cents=st.integers(1, 500000),
    currency=st.sampled_from(["USD", "EUR", "GBP", "RSD", "NOK", "DKK", "JPY", "INR"]),
    tags=st.lists(
        st.builds(
            lambda a, b: f"{a}, {b}" if b else a,
            st.from_regex(r"[A-Za-z][A-Za-z0-9#_-]{1,12}", fullmatch=True),
            st.one_of(st.just(""), st.from_regex(r"[A-Za-z0-9#-]{1,10}", fullmatch=True)),
        ),
        min_size=0,
        max_size=3,
        unique_by=str.lower,
    ),
    serials=st.lists(
        st.from_regex(r"[A-Z0-9][A-Z0-9,#-]{1,14}[A-Z0-9]", fullmatch=True),
        min_size=0,
        max_size=3,
    ),
)
def test_prop_csv_17_column_export_import_roundtrip_preserves_all_fields_commas_hashes_and_formulas(
    client, csv_user, db_connection,
    product_core: str, vendor: str, notes: str, model_number: str, warranty_type: str,
    purchase_date: dt.date, is_lifetime: bool, duration_days: int, price_cents: int,
    currency: str, tags: list[str], serials: list[str],
):
    """Exports via the real JS formatter in Node, imports via Flask API, and verifies
    zero loss across all 17 columns, comma-bearing tags/serials, '#' chars, and formula triggers."""
    unique_name = f"{product_core}_{uuid.uuid4().hex[:6]}"
    assume(len(unique_name) <= 200)
    expiration = None if is_lifetime else (purchase_date + dt.timedelta(days=duration_days))
    price = round(price_cents / 100.0, 2)

    warranty_obj = {
        "product_name": unique_name,
        "purchase_date": purchase_date.isoformat(),
        "is_lifetime": is_lifetime,
        "warranty_duration_years": 0,
        "warranty_duration_months": 0,
        "warranty_duration_days": 0 if is_lifetime else duration_days,
        "expiration_date": expiration.isoformat() if expiration else "",
        "status": "active",
        "purchase_price": price,
        "serial_numbers": serials,
        "product_url": "https://example.com/item#frag",
        "tags": [{"name": t} for t in tags],
        "vendor": vendor,
        "notes": notes,
        "currency": currency,
        "model_number": model_number,
        "warranty_type": warranty_type,
    }

    bridge = get_node_bridge()
    csv_row = bridge.call("format_csv_row", warranty=warranty_obj)
    csv_text = ",".join(FULL_HEADERS) + "\n" + csv_row + "\n"

    r = _post_csv(client, csv_user["headers"], csv_text.encode("utf-8"))
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert body["success_count"] == 1, body
    assert body["failure_count"] == 0, body

    with db_connection.cursor() as cur:
        cur.execute(
            """
            SELECT id, product_name, purchase_date, is_lifetime, expiration_date,
                   purchase_price, product_url, vendor, notes, currency, model_number, warranty_type
            FROM warranties
            WHERE product_name = %s AND purchase_date = %s
            ORDER BY id DESC LIMIT 1
            """,
            (unique_name, purchase_date),
        )
        row = cur.fetchone()
        assert row is not None, f"Row not persisted for {unique_name!r}"
        wid = row[0]
        assert row[1] == unique_name
        assert row[2] == purchase_date
        assert bool(row[3]) is is_lifetime
        assert row[4] == expiration
        assert float(row[5]) == pytest.approx(price, abs=0.01)
        assert row[6] == "https://example.com/item#frag"
        assert row[7] == vendor
        assert row[8] == notes
        assert row[9] == currency
        assert row[10] == model_number
        assert row[11] == warranty_type

        cur.execute("SELECT serial_number FROM serial_numbers WHERE warranty_id = %s", (wid,))
        stored_serials = [r[0] for r in cur.fetchall()]
        assert sorted(stored_serials) == sorted(serials)

        cur.execute(
            "SELECT t.name FROM tags t JOIN warranty_tags wt ON t.id = wt.tag_id WHERE wt.warranty_id = %s",
            (wid,),
        )
        stored_tags = [r[0] for r in cur.fetchall()]
        assert {t.lower() for t in stored_tags} == {t.lower() for t in tags}


# ---------------------------------------------------------------------------
# 3. BOM / Case / Whitespace Header Normalization (#236)
# ---------------------------------------------------------------------------

@API_SETTINGS
@given(
    use_bom=st.booleans(),
    case_flags=st.lists(st.booleans(), min_size=4, max_size=4),
    spaces=st.lists(st.integers(0, 3), min_size=4, max_size=4),
    extra_col=st.from_regex(r"ExtraCol[0-9]{1,3}", fullmatch=True),
)
def test_prop_csv_import_accepts_bom_arbitrary_case_whitespace_and_extra_headers(
    client, csv_user, use_bom: bool, case_flags: list[bool], spaces: list[int], extra_col: str
):
    base_cols = ["ProductName", "PurchaseDate", "WarrantyDurationYears", "Vendor"]
    mangled = []
    for col, upper, pad in zip(base_cols, case_flags, spaces):
        c = col.upper() if upper else col.lower()
        mangled.append((" " * pad) + c + (" " * pad))
    mangled.append(extra_col)

    name = f"Hdr_{uuid.uuid4().hex[:8]}"
    csv_str = ",".join(mangled) + f"\n{name},2025-03-15,1,Acme,ignored_value\n"
    raw_bytes = ("\ufeff" + csv_str).encode("utf-8") if use_bom else csv_str.encode("utf-8")

    r = _post_csv(client, csv_user["headers"], raw_bytes)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()["success_count"] == 1


# ---------------------------------------------------------------------------
# 4. Short Rows, Overlong ProductName, Oversized Fields (8628690, c6f2e02)
# ---------------------------------------------------------------------------

@API_SETTINGS
@given(num_cells=st.integers(1, 10))
def test_prop_csv_short_rows_never_crash_with_500(client, csv_user, num_cells: int):
    header = ",".join(FULL_HEADERS)
    # Build a row with far fewer cells than the 17 headers.
    cells = [f"Short_{uuid.uuid4().hex[:6]}", "2025-04-01", "TRUE"] + [""] * max(0, num_cells - 3)
    row = ",".join(cells[:num_cells])
    r = _post_csv(client, csv_user["headers"], f"{header}\n{row}\n".encode("utf-8"))
    assert r.status_code in (200, 400), r.get_data(as_text=True)
    assert r.status_code != 500


@API_SETTINGS
@given(extra_len=st.integers(1, 150))
def test_prop_csv_overlong_product_name_returns_clean_row_error_not_pg_error(
    client, csv_user, extra_len: int
):
    long_name = "P" * (255 + extra_len)
    body = f"ProductName,PurchaseDate,IsLifetime\n{long_name},2025-01-01,TRUE\n"
    r = _post_csv(client, csv_user["headers"], body.encode("utf-8"))
    assert r.status_code == 400
    errs = r.get_json()["errors"][0]["errors"]
    assert any("255 characters or less" in e for e in errs), errs
    assert not any("character varying" in e.lower() for e in errs), errs


def test_prop_csv_oversized_cell_returns_400_csv_field_too_large(client, csv_user):
    """c6f2e02: cells exceeding Python's 128KB csv field limit return 400, never 500."""
    huge_notes = "x" * 140_000
    body = f"ProductName,PurchaseDate,IsLifetime,Notes\nHugeCell,2025-01-01,TRUE,{huge_notes}\n"
    r = _post_csv(client, csv_user["headers"], body.encode("utf-8"))
    assert r.status_code == 400, r.get_data(as_text=True)
    assert r.get_json().get("code") == "csv_field_too_large"


# ---------------------------------------------------------------------------
# 5. Savepoint Isolation & Pool Autocommit Cleanliness (CSV-01, 53aa04e)
# ---------------------------------------------------------------------------

@API_SETTINGS
@given(
    row_kinds=st.lists(
        st.sampled_from([
            "valid",
            "bad_date",
            "empty_name",
            "overlong_name",
            "negative_price",
            "bad_url",
            "overlong_serial",
        ]),
        min_size=2,
        max_size=10,
    )
)
def test_prop_csv_savepoints_isolate_every_bad_row_and_preserve_pool_autocommit(
    client, csv_user, db_connection, row_kinds: list[str]
):
    """CSV-01 & 53aa04e: for any interleaving of good and failing rows,
    success_count equals exact DB row count, failure_count equals bad row count,
    and pooled connections are never left with autocommit=True."""
    user = csv_user
    batch_tag = uuid.uuid4().hex[:8]
    header = "ProductName,PurchaseDate,IsLifetime,PurchasePrice,ProductURL,SerialNumber"
    lines = [header]
    expected_good = 0
    expected_bad = 0

    for idx, kind in enumerate(row_kinds):
        if kind == "valid":
            lines.append(f"Good_{batch_tag}_{idx},2025-05-01,TRUE,19.99,https://example.com,SN{idx}")
            expected_good += 1
        elif kind == "bad_date":
            lines.append(f"BadDate_{batch_tag}_{idx},03/04/2025,TRUE,10,https://example.com,SN{idx}")
            expected_bad += 1
        elif kind == "empty_name":
            lines.append(f",2025-05-01,TRUE,10,https://example.com,SN{idx}")
            expected_bad += 1
        elif kind == "overlong_name":
            lines.append(f"{'A' * 260},2025-05-01,TRUE,10,https://example.com,SN{idx}")
            expected_bad += 1
        elif kind == "negative_price":
            lines.append(f"Neg_{batch_tag}_{idx},2025-05-01,TRUE,-5,https://example.com,SN{idx}")
            expected_bad += 1
        elif kind == "bad_url":
            lines.append(f"JsUrl_{batch_tag}_{idx},2025-05-01,TRUE,10,javascript:alert(1),SN{idx}")
            expected_bad += 1
        else:  # overlong_serial triggers a PostgreSQL varchar(255) DB error inside SAVEPOINT
            lines.append(f"LongSN_{batch_tag}_{idx},2025-05-01,TRUE,10,https://example.com,{'S' * 265}")
            expected_bad += 1

    r = _post_csv(client, user["headers"], ("\n".join(lines) + "\n").encode("utf-8"))
    if expected_good == 0:
        assert r.status_code == 400
    else:
        assert r.status_code == 200, r.get_data(as_text=True)

    body = r.get_json()
    assert body["success_count"] == expected_good
    assert body["failure_count"] == expected_bad

    # Verify DB persisted the EXACT count of valid rows.
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM warranties WHERE product_name LIKE %s",
            (f"Good_{batch_tag}_%",),
        )
        persisted = cur.fetchone()[0]
    assert persisted == expected_good

    # Verify connection returned to pool has autocommit == False (53aa04e).
    conn = db_handler.get_db_connection()
    try:
        assert conn.autocommit is False
    finally:
        db_handler.release_db_connection(conn)


# ---------------------------------------------------------------------------
# 6. Linear Duplicate Suffixing (CSV-03)
# ---------------------------------------------------------------------------

@API_SETTINGS
@given(
    n_dups=st.integers(2, 12),
    preexisting_suffixes=st.lists(st.integers(1, 5), max_size=3, unique=True),
)
def test_prop_csv_duplicate_suffixing_produces_distinct_sequential_names(
    client, csv_user, db_connection, n_dups: int, preexisting_suffixes: list[int]
):
    base = f"DupProd_{uuid.uuid4().hex[:8]}"
    pdate = "2025-06-15"

    # Optionally pre-seed some suffixed variants to verify DB-aware skipping.
    if preexisting_suffixes:
        seed_lines = ["ProductName,PurchaseDate,IsLifetime"] + [
            f"{base} ({s}),{pdate},TRUE" for s in preexisting_suffixes
        ]
        rs = _post_csv(client, csv_user["headers"], ("\n".join(seed_lines) + "\n").encode("utf-8"))
        assert rs.status_code == 200

    lines = ["ProductName,PurchaseDate,IsLifetime"] + [f"{base},{pdate},TRUE" for _ in range(n_dups)]
    r = _post_csv(client, csv_user["headers"], ("\n".join(lines) + "\n").encode("utf-8"))
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()["success_count"] == n_dups

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT product_name FROM warranties WHERE product_name = %s OR product_name LIKE %s",
            (base, f"{base} (%)"),
        )
        names = [row[0] for row in cur.fetchall()]
    assert len(names) == n_dups + len(preexisting_suffixes)
    assert len(set(names)) == len(names)


# ---------------------------------------------------------------------------
# 7. Default User Currency Preference on CSV Import (0.10.1.1, #289)
# ---------------------------------------------------------------------------

@API_SETTINGS
@given(symbol_and_code=st.sampled_from(sorted(CURRENCY_SYMBOL_TO_CODE.items())))
def test_prop_csv_import_blank_currency_uses_user_preferred_currency(
    client, csv_user, db_connection, symbol_and_code: tuple[str, str]
):
    symbol, expected_code = symbol_and_code
    user = csv_user
    rp = client.put(
        "/api/auth/preferences",
        headers=user["headers"],
        json={"currency_symbol": symbol},
    )
    assert rp.status_code == 200, rp.get_data(as_text=True)

    pname = f"Curr_{uuid.uuid4().hex[:8]}"
    body = f"ProductName,PurchaseDate,IsLifetime,Currency\n{pname},2025-07-01,TRUE,\n"
    r = _post_csv(client, user["headers"], body.encode("utf-8"))
    assert r.status_code == 200, r.get_data(as_text=True)

    with db_connection.cursor() as cur:
        cur.execute("SELECT currency FROM warranties WHERE product_name = %s", (pname,))
        stored = cur.fetchone()[0]
    assert stored == expected_code
