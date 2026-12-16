"""Tests for CSV and Backup ZIP duplicate detection and interactive merging (issue #179)."""

import csv
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import subprocess

import pytest

from backend.import_merge import (
    build_merged_fields,
    compute_differing_fields,
    normalize_warranty_snapshot,
    parse_default_duplicate_action,
    parse_resolutions_payload,
)

REPO = Path(__file__).resolve().parent.parent
LOCALES = REPO / "locales"

CSV_HEADERS = [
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


def _make_csv(rows):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_HEADERS)
    writer.writeheader()
    for row in rows:
        full = {h: "" for h in CSV_HEADERS}
        full.update(row)
        writer.writerow(full)
    return buf.getvalue().encode("utf-8")


def _preview_csv(client, headers, csv_bytes, filename="import.csv"):
    return client.post(
        "/api/warranties/import/preview",
        headers=headers,
        data={"csv_file": (io.BytesIO(csv_bytes), filename)},
        content_type="multipart/form-data",
    )


def _import_csv(client, headers, csv_bytes, resolutions=None, default_action=None, filename="import.csv"):
    data = {"csv_file": (io.BytesIO(csv_bytes), filename)}
    if resolutions is not None:
        data["resolutions"] = resolutions if isinstance(resolutions, str) else json.dumps(resolutions)
    if default_action is not None:
        data["default_duplicate_action"] = default_action
    return client.post(
        "/api/warranties/import",
        headers=headers,
        data=data,
        content_type="multipart/form-data",
    )


def _fetch_warranty_full(db_connection, warranty_id):
    with db_connection.cursor() as cur:
        cur.execute(
            """
            SELECT id, product_name, purchase_date, expiration_date, is_lifetime,
                   warranty_duration_years, warranty_duration_months, warranty_duration_days,
                   purchase_price, currency, vendor, warranty_type, model_number,
                   product_url, notes, archived_at, voided_at, invoice_path
            FROM warranties WHERE id = %s
            """,
            (warranty_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cur.execute("SELECT serial_number FROM serial_numbers WHERE warranty_id = %s ORDER BY id", (warranty_id,))
        serials = [r[0] for r in cur.fetchall()]
        cur.execute(
            "SELECT t.name FROM warranty_tags wt JOIN tags t ON t.id = wt.tag_id WHERE wt.warranty_id = %s ORDER BY t.name",
            (warranty_id,),
        )
        tags = [r[0] for r in cur.fetchall()]
        return {
            "id": row[0],
            "product_name": row[1],
            "purchase_date": row[2].isoformat() if row[2] else None,
            "expiration_date": row[3].isoformat() if row[3] else None,
            "is_lifetime": row[4],
            "years": row[5],
            "months": row[6],
            "days": row[7],
            "purchase_price": float(row[8]) if row[8] is not None else None,
            "currency": row[9],
            "vendor": row[10],
            "warranty_type": row[11],
            "model_number": row[12],
            "product_url": row[13],
            "notes": row[14],
            "archived_at": row[15],
            "voided_at": row[16],
            "invoice_path": row[17],
            "serial_numbers": serials,
            "tags": tags,
        }


# ---------------------------------------------------------------------------
# Pure unit tests for backend/import_merge.py
# ---------------------------------------------------------------------------


def test_parse_resolutions_payload_valid_and_invalid():
    assert parse_resolutions_payload(None) == {}
    assert parse_resolutions_payload("") == {}

    parsed = parse_resolutions_payload(
        json.dumps(
            {
                "2": {"action": "keep_existing"},
                "3": {"action": "overwrite", "target_id": 12},
                "4": {"action": "merge", "target_id": "15", "fields": ["notes", "tags", "notes"]},
                "5": {"action": "keep_both"},
            }
        )
    )
    assert parsed == {
        2: {"action": "keep_existing"},
        3: {"action": "overwrite", "target_id": 12},
        4: {"action": "merge", "target_id": 15, "fields": ["notes", "tags"]},
        5: {"action": "keep_both"},
    }

    # Backup-only fields allowed only when allow_backup_fields=True
    with pytest.raises(ValueError):
        parse_resolutions_payload(
            json.dumps({"2": {"action": "merge", "target_id": 1, "fields": ["attachments"]}}),
            allow_backup_fields=False,
        )
    ok_backup = parse_resolutions_payload(
        json.dumps({"2": {"action": "merge", "target_id": 1, "fields": ["attachments", "status_flags"]}}),
        allow_backup_fields=True,
    )
    assert ok_backup[2]["fields"] == ["attachments", "status_flags"]

    for bad in (
        "not json",
        "[]",
        json.dumps({"1": {"action": "keep_existing"}}),
        json.dumps({"2": {"action": "bogus"}}),
        json.dumps({"2": {"action": "overwrite"}}),
        json.dumps({"2": {"action": "overwrite", "target_id": True}}),
        json.dumps({"2": {"action": "overwrite", "target_id": -5}}),
        json.dumps({"2": {"action": "merge", "target_id": 1, "fields": "notes"}}),
        json.dumps({"2": {"action": "merge", "target_id": 1, "fields": ["sql_injection"]}}),
    ):
        with pytest.raises(ValueError):
            parse_resolutions_payload(bad)

    assert parse_default_duplicate_action(None) == "keep_both"
    assert parse_default_duplicate_action("keep_existing") == "keep_existing"
    with pytest.raises(ValueError):
        parse_default_duplicate_action("merge")


def test_diff_and_build_merged_fields_semantics():
    existing = normalize_warranty_snapshot(
        {
            "id": 7,
            "product_name": "ThinkPad X1",
            "purchase_date": "2025-02-01",
            "expiration_date": "2027-02-01",
            "is_lifetime": False,
            "warranty_duration_years": 2,
            "warranty_duration_months": 0,
            "warranty_duration_days": 0,
            "purchase_price": Decimal("1499.00"),
            "currency": "USD",
            "vendor": "Lenovo",
            "warranty_type": "Manufacturer",
            "model_number": "21KC",
            "serial_numbers": ["SN-2", "SN-1"],
            "tags": ["Work", "Laptop"],
            "product_url": "",
            "notes": "Original",
        }
    )
    same_reordered = normalize_warranty_snapshot(
        {
            "product_name": "ThinkPad X1",
            "purchase_date": "2025-02-01",
            "expiration_date": "2027-02-01",
            "is_lifetime": False,
            "warranty_duration_years": 2,
            "warranty_duration_months": 0,
            "warranty_duration_days": 0,
            "purchase_price": 1499.0,
            "currency": "usd",
            "vendor": "Lenovo",
            "warranty_type": "Manufacturer",
            "model_number": "21KC",
            "serial_numbers": ["SN-1", "SN-2"],
            "tags": ["laptop", "WORK"],
            "product_url": "",
            "notes": "Original",
        }
    )
    assert compute_differing_fields(existing, same_reordered) == []

    incoming = normalize_warranty_snapshot(
        {
            "product_name": "ThinkPad X1",
            "purchase_date": "2025-02-01",
            "expiration_date": "2028-02-01",
            "is_lifetime": False,
            "warranty_duration_years": 3,
            "warranty_duration_months": 0,
            "warranty_duration_days": 0,
            "purchase_price": 1599.5,
            "currency": "USD",
            "vendor": "Best Buy",
            "warranty_type": "Extended",
            "model_number": "21KC-001",
            "serial_numbers": ["SN-9"],
            "tags": ["Office"],
            "product_url": "https://example.com/x1",
            "notes": "Updated note",
        }
    )
    diffs = compute_differing_fields(existing, incoming)
    assert set(diffs) == {
        "warranty_coverage",
        "purchase_price",
        "vendor",
        "warranty_type",
        "model_number",
        "serial_numbers",
        "tags",
        "product_url",
        "notes",
    }

    merged = build_merged_fields(existing, incoming, "merge", ["warranty_coverage", "notes"])
    assert merged["warranty_duration_years"] == 3
    assert merged["expiration_date"].isoformat() == "2028-02-01"
    assert merged["expiry_changed"] is True
    assert merged["notes"] == "Updated note"
    # Unselected fields stay as existing
    assert merged["vendor"] == "Lenovo"
    assert merged["purchase_price"] == 1499.0
    assert merged["replace_serial_numbers"] is False
    assert merged["replace_tags"] is False


# ---------------------------------------------------------------------------
# API integration tests: CSV preview & merge resolutions
# ---------------------------------------------------------------------------


def _create_warranty(warranty_factory, headers, **fields):
    data = dict(fields)
    if "warranty_duration_years" in data and "exact_expiration_date" not in data:
        data["exact_expiration_date"] = ""
    if "serial_numbers" in data:
        data["serial_numbers[]"] = data.pop("serial_numbers")
    resp = warranty_factory(headers, **data)
    assert resp.status_code in (200, 201), resp.get_data(as_text=True)
    return resp.get_json()


def _user_id(db_connection, username):
    with db_connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (username,))
        return cur.fetchone()[0]


def test_csv_preview_detects_existing_intra_file_and_errors_without_mutating_db(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    user = user_factory()
    headers = user["headers"]
    uid = _user_id(db_connection, user["username"])

    w_existing = _create_warranty(
        warranty_factory,
        headers,
        product_name="Bosch Dishwasher",
        purchase_date="2025-03-10",
        warranty_duration_years="2",
        purchase_price="899.0",
        vendor="Best Buy",
        notes="Old note",
        serial_numbers=["SN-A"],
    )
    wid = w_existing["id"]

    csv_bytes = _make_csv(
        [
            # Row 2: matches existing (case-insensitive) with differing price & notes
            {
                "ProductName": "bosch dishwasher",
                "PurchaseDate": "2025-03-10",
                "IsLifetime": "FALSE",
                "WarrantyDurationYears": "2",
                "PurchasePrice": "949.99",
                "Vendor": "Best Buy",
                "Notes": "New note",
                "SerialNumber": "SN-A",
            },
            # Row 3: brand new warranty
            {
                "ProductName": "Dyson Vacuum",
                "PurchaseDate": "2025-04-01",
                "IsLifetime": "FALSE",
                "WarrantyDurationYears": "2",
                "PurchasePrice": "499.00",
                "Vendor": "Target",
            },
            # Row 4: intra-file duplicate of row 3
            {
                "ProductName": "Dyson Vacuum",
                "PurchaseDate": "2025-04-01",
                "IsLifetime": "FALSE",
                "WarrantyDurationYears": "3",
                "PurchasePrice": "549.00",
                "Vendor": "Target",
            },
            # Row 5: intra-file duplicate of row 2 (which already matched DB row)
            {
                "ProductName": "Bosch Dishwasher",
                "PurchaseDate": "2025-03-10",
                "IsLifetime": "FALSE",
                "WarrantyDurationYears": "5",
            },
            # Row 6: invalid row (missing duration and expiration date)
            {
                "ProductName": "Broken Row",
                "PurchaseDate": "2025-05-01",
                "IsLifetime": "FALSE",
            },
        ]
    )

    resp = _preview_csv(client, headers, csv_bytes)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["file_type"] == "csv"
    assert body["total_rows"] == 5
    assert body["new_count"] == 1
    assert body["conflict_count"] == 3
    assert body["existing_duplicate_count"] == 1
    assert body["intra_file_duplicate_count"] == 2
    assert body["error_count"] == 1
    assert body["errors"][0]["row"] == 6

    c_by_row = {c["row"]: c for c in body["conflicts"]}
    assert c_by_row[2]["conflict_type"] == "existing"
    assert c_by_row[2]["existing_warranty_id"] == wid
    assert c_by_row[2]["identical"] is False
    assert "purchase_price" in c_by_row[2]["differing_fields"]
    assert "notes" in c_by_row[2]["differing_fields"]
    assert "product_name" in c_by_row[2]["differing_fields"]

    assert c_by_row[4]["conflict_type"] == "intra_file"
    assert c_by_row[4]["earlier_row"] == 3
    assert c_by_row[5]["conflict_type"] == "intra_file"
    assert c_by_row[5]["earlier_row"] == 2

    # Verify DB was NOT modified by preview
    with db_connection.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM warranties WHERE user_id = %s", (uid,))
        assert cur.fetchone()[0] == 1


def test_csv_import_keep_existing_overwrite_merge_and_keep_both(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    user = user_factory()
    headers = user["headers"]
    uid = _user_id(db_connection, user["username"])

    w_keep = _create_warranty(
        warranty_factory,
        headers,
        product_name="KeepItem",
        purchase_date="2025-01-10",
        warranty_duration_years="1",
        purchase_price="100.0",
        vendor="OriginalVendor",
        notes="Keep this note",
    )
    w_overwrite = _create_warranty(
        warranty_factory,
        headers,
        product_name="OverwriteItem",
        purchase_date="2025-01-11",
        warranty_duration_years="1",
        purchase_price="200.0",
        vendor="OldShop",
        notes="Old overwrite note",
        serial_numbers=["OLD-SN"],
    )
    w_merge = _create_warranty(
        warranty_factory,
        headers,
        product_name="MergeItem",
        purchase_date="2025-01-12",
        warranty_duration_years="1",
        purchase_price="300.0",
        vendor="KeepVendor",
        model_number="MOD-OLD",
        notes="Old merge note",
        serial_numbers=["SN-OLD"],
    )
    w_both = _create_warranty(
        warranty_factory,
        headers,
        product_name="BothItem",
        purchase_date="2025-01-13",
        warranty_duration_years="1",
        purchase_price="400.0",
        vendor="BothVendor",
    )

    csv_bytes = _make_csv(
        [
            # Row 2: keep_existing
            {
                "ProductName": "KeepItem",
                "PurchaseDate": "2025-01-10",
                "WarrantyDurationYears": "5",
                "PurchasePrice": "999.00",
                "Vendor": "ShouldNotApply",
                "Notes": "ShouldNotApply",
            },
            # Row 3: overwrite (including duration change -> expiry history + new tag + new serial)
            {
                "ProductName": "OverwriteItem",
                "PurchaseDate": "2025-01-11",
                "WarrantyDurationYears": "3",
                "PurchasePrice": "250.50",
                "Vendor": "NewShop",
                "Notes": "Replaced completely",
                "SerialNumber": '["NEW-SN-1", "NEW-SN-2"]',
                "Tags": '["ReplacedTag"]',
            },
            # Row 4: selective merge -> take ONLY warranty_coverage, notes, serial_numbers
            {
                "ProductName": "MergeItem",
                "PurchaseDate": "2025-01-12",
                "IsLifetime": "TRUE",
                "PurchasePrice": "999.99",
                "Vendor": "IgnoreThisVendor",
                "ModelNumber": "MOD-IGNORE",
                "Notes": "Merged note from CSV",
                "SerialNumber": "SN-MERGED",
                "Tags": "IgnoreTag",
            },
            # Row 5: keep_both -> creates BothItem (1)
            {
                "ProductName": "BothItem",
                "PurchaseDate": "2025-01-13",
                "WarrantyDurationYears": "2",
                "PurchasePrice": "450.00",
                "Vendor": "SecondUnitVendor",
            },
            # Row 6: brand new warranty
            {
                "ProductName": "BrandNewItem",
                "PurchaseDate": "2025-01-14",
                "WarrantyDurationYears": "2",
                "PurchasePrice": "50.00",
            },
            # Row 7: intra-file duplicate of row 6 -> skipped
            {
                "ProductName": "BrandNewItem",
                "PurchaseDate": "2025-01-14",
                "WarrantyDurationYears": "4",
                "PurchasePrice": "75.00",
            },
        ]
    )

    resolutions = {
        "2": {"action": "keep_existing"},
        "3": {"action": "overwrite", "target_id": w_overwrite["id"]},
        "4": {
            "action": "merge",
            "target_id": w_merge["id"],
            "fields": ["warranty_coverage", "notes", "serial_numbers"],
        },
        "5": {"action": "keep_both"},
        "7": {"action": "keep_existing"},
    }

    resp = _import_csv(client, headers, csv_bytes, resolutions=resolutions)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["imported_count"] == 2  # BothItem (1) + BrandNewItem
    assert body["updated_count"] == 2   # OverwriteItem + MergeItem
    assert body["skipped_count"] == 2   # KeepItem + intra-file dup of BrandNewItem
    assert body["success_count"] == 4   # imported + updated
    assert body["failure_count"] == 0

    # Verify KeepItem untouched
    got_keep = _fetch_warranty_full(db_connection, w_keep["id"])
    assert got_keep["vendor"] == "OriginalVendor"
    assert got_keep["purchase_price"] == 100.0
    assert got_keep["notes"] == "Keep this note"

    # Verify OverwriteItem replaced in place with same ID and expiry history recorded
    got_over = _fetch_warranty_full(db_connection, w_overwrite["id"])
    assert got_over["years"] == 3
    assert got_over["expiration_date"] == "2028-01-11"
    assert got_over["purchase_price"] == 250.5
    assert got_over["vendor"] == "NewShop"
    assert got_over["notes"] == "Replaced completely"
    assert got_over["serial_numbers"] == ["NEW-SN-1", "NEW-SN-2"]
    assert got_over["tags"] == ["ReplacedTag"]

    # Verify MergeItem took ONLY selected fields and preserved unselected fields
    got_merge = _fetch_warranty_full(db_connection, w_merge["id"])
    assert got_merge["is_lifetime"] is True
    assert got_merge["expiration_date"] is None
    assert got_merge["notes"] == "Merged note from CSV"
    assert got_merge["serial_numbers"] == ["SN-MERGED"]
    # Unselected fields untouched
    assert got_merge["vendor"] == "KeepVendor"
    assert got_merge["purchase_price"] == 300.0
    assert got_merge["model_number"] == "MOD-OLD"
    assert got_merge["tags"] == []

    # Verify expiry history logged for both OverwriteItem and MergeItem
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT warranty_id, new_is_lifetime, reason FROM warranty_expiry_history WHERE warranty_id IN (%s, %s) ORDER BY warranty_id",
            (w_overwrite["id"], w_merge["id"]),
        )
        hist = cur.fetchall()
        assert len(hist) == 2
        assert all(r[2] == "Updated via CSV import merge" for r in hist)

        # Verify BothItem (1) and BrandNewItem exist, and total count is 6
        cur.execute("SELECT product_name FROM warranties WHERE user_id = %s ORDER BY id", (uid,))
        names = [r[0] for r in cur.fetchall()]
        assert "BothItem" in names
        assert "BothItem (1)" in names
        assert names.count("BrandNewItem") == 1
        assert len(names) == 6


def test_csv_import_all_skipped_returns_200_and_default_duplicate_action(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    user = user_factory()
    headers = user["headers"]
    w = _create_warranty(
        warranty_factory,
        headers,
        product_name="SoloItem",
        purchase_date="2025-06-01",
        warranty_duration_years="1",
        vendor="OrigVendor",
    )

    csv_bytes = _make_csv(
        [
            {
                "ProductName": "SoloItem",
                "PurchaseDate": "2025-06-01",
                "WarrantyDurationYears": "4",
                "Vendor": "ChangedVendor",
            }
        ]
    )

    # All skipped via default_duplicate_action=keep_existing -> 200 OK
    resp_skip = _import_csv(client, headers, csv_bytes, default_action="keep_existing")
    assert resp_skip.status_code == 200
    body_skip = resp_skip.get_json()
    assert body_skip["imported_count"] == 0
    assert body_skip["updated_count"] == 0
    assert body_skip["skipped_count"] == 1
    assert _fetch_warranty_full(db_connection, w["id"])["vendor"] == "OrigVendor"

    # Overwrite via default_duplicate_action=overwrite
    resp_over = _import_csv(client, headers, csv_bytes, default_action="overwrite")
    assert resp_over.status_code == 200
    body_over = resp_over.get_json()
    assert body_over["updated_count"] == 1
    assert _fetch_warranty_full(db_connection, w["id"])["vendor"] == "ChangedVendor"
    assert _fetch_warranty_full(db_connection, w["id"])["years"] == 4


def test_csv_import_merge_blocks_cross_user_idor_target_id(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    victim = user_factory()
    attacker = user_factory()

    victim_w = _create_warranty(
        warranty_factory,
        victim["headers"],
        product_name="VictimDevice",
        purchase_date="2025-02-02",
        warranty_duration_years="2",
        vendor="VictimStore",
        notes="Private victim notes",
    )

    csv_bytes = _make_csv(
        [
            {
                "ProductName": "VictimDevice",
                "PurchaseDate": "2025-02-02",
                "WarrantyDurationYears": "5",
                "Vendor": "AttackerStore",
                "Notes": "Pwned",
            }
        ]
    )

    for action in ("overwrite", "merge"):
        spec = {"action": action, "target_id": victim_w["id"]}
        if action == "merge":
            spec["fields"] = ["notes", "vendor"]
        resp = _import_csv(client, attacker["headers"], csv_bytes, resolutions={"2": spec})
        assert resp.status_code == 400
        body = resp.get_json()
        assert body["failure_count"] == 1
        assert "Target warranty not found for merge." in body["errors"][0]["errors"]

    # Victim warranty completely untouched
    got = _fetch_warranty_full(db_connection, victim_w["id"])
    assert got["vendor"] == "VictimStore"
    assert got["notes"] == "Private victim notes"


# ---------------------------------------------------------------------------
# Backup ZIP preview & merge integration tests
# ---------------------------------------------------------------------------


def test_backup_zip_preview_selective_merge_and_idempotent_overwrite(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    user = user_factory()
    headers = user["headers"]
    uid = _user_id(db_connection, user["username"])

    w = _create_warranty(
        warranty_factory,
        headers,
        product_name="Espresso Machine",
        purchase_date="2025-03-15",
        warranty_duration_years="2",
        purchase_price="650.0",
        vendor="Breville",
        notes="Initial backup note",
        invoice=(io.BytesIO(b"%PDF-1.4\nbackup-invoice\n"), "receipt.pdf"),
    )
    wid = w["id"]

    # Add a claim so Backup ZIP carries both a document and a claim
    r_claim = client.post(
        f"/api/warranties/{wid}/claims",
        headers=headers,
        json={
            "claim_date": "2025-06-01",
            "status": "Submitted",
            "claim_number": "CLM-179",
            "description": "Pump rattle",
        },
    )
    assert r_claim.status_code in (200, 201)

    # Export Backup ZIP
    r_exp = client.post(
        "/api/warranties/export/backup",
        headers=headers,
        json={"warranty_ids": [wid]},
    )
    assert r_exp.status_code == 200
    zip_bytes = r_exp.data

    # Edit warranty locally so it diverges from the exported Backup ZIP
    r_edit = client.put(
        f"/api/warranties/{wid}",
        headers=headers,
        data={
            "product_name": "Espresso Machine",
            "purchase_date": "2025-03-15",
            "warranty_duration_years": "2",
            "warranty_duration_months": "0",
            "warranty_duration_days": "0",
            "purchase_price": "700.00",
            "vendor": "LocalEditedVendor",
            "notes": "Edited locally",
        },
        content_type="multipart/form-data",
    )
    assert r_edit.status_code == 200

    # Preview Backup ZIP: detects existing match and surfaces attachments + field diffs
    r_prev = client.post(
        "/api/warranties/import/preview",
        headers=headers,
        data={"backup_file": (io.BytesIO(zip_bytes), "backup.zip")},
        content_type="multipart/form-data",
    )
    assert r_prev.status_code == 200, r_prev.get_json()
    prev = r_prev.get_json()
    assert prev["file_type"] == "zip"
    assert prev["conflict_count"] == 1
    conflict = prev["conflicts"][0]
    assert conflict["conflict_type"] == "existing"
    assert conflict["existing_warranty_id"] == wid
    assert "vendor" in conflict["differing_fields"]
    assert "notes" in conflict["differing_fields"]
    assert "attachments" in conflict["differing_fields"]
    assert conflict["incoming"]["attachments"]["documents"] == 1
    assert conflict["incoming"]["attachments"]["claims"] == 1

    # 1) Keep existing -> skips without creating duplicate warranties or claims
    r_skip = client.post(
        "/api/warranties/import/backup",
        headers=headers,
        data={
            "backup_file": (io.BytesIO(zip_bytes), "backup.zip"),
            "resolutions": json.dumps({"2": {"action": "keep_existing"}}),
        },
        content_type="multipart/form-data",
    )
    assert r_skip.status_code == 200
    assert r_skip.get_json()["skipped_count"] == 1
    assert _fetch_warranty_full(db_connection, wid)["notes"] == "Edited locally"

    # 2) Selective merge: restore ONLY notes from Backup ZIP, keep LocalEditedVendor and 700.00
    r_merge = client.post(
        "/api/warranties/import/backup",
        headers=headers,
        data={
            "backup_file": (io.BytesIO(zip_bytes), "backup.zip"),
            "resolutions": json.dumps({"2": {"action": "merge", "target_id": wid, "fields": ["notes"]}}),
        },
        content_type="multipart/form-data",
    )
    assert r_merge.status_code == 200, r_merge.get_json()
    assert r_merge.get_json()["updated_count"] == 1
    got_merged = _fetch_warranty_full(db_connection, wid)
    assert got_merged["notes"] == "Initial backup note"
    assert got_merged["vendor"] == "LocalEditedVendor"
    assert got_merged["purchase_price"] == 700.0

    # 3) Overwrite from Backup ZIP: restores vendor/price and deduplicates existing claim (no duplicate claim!)
    r_over = client.post(
        "/api/warranties/import/backup",
        headers=headers,
        data={
            "backup_file": (io.BytesIO(zip_bytes), "backup.zip"),
            "resolutions": json.dumps({"2": {"action": "overwrite", "target_id": wid}}),
        },
        content_type="multipart/form-data",
    )
    assert r_over.status_code == 200, r_over.get_json()
    assert r_over.get_json()["updated_count"] == 1
    got_over = _fetch_warranty_full(db_connection, wid)
    assert got_over["vendor"] == "Breville"
    assert got_over["purchase_price"] == 650.0
    assert got_over["invoice_path"]

    with db_connection.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM warranties WHERE user_id = %s", (uid,))
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT COUNT(*) FROM warranty_claims WHERE warranty_id = %s", (wid,))
        assert cur.fetchone()[0] == 1


# ---------------------------------------------------------------------------
# Frontend JS helper & i18n coverage tests
# ---------------------------------------------------------------------------


def test_frontend_import_merge_helpers_via_node():
    script = """
globalThis.window = globalThis;
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
globalThis.sessionStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
globalThis.document = {
  addEventListener: () => {},
  getElementById: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
};
const { buildResolutionsPayload, formatImportFieldValue } = await import('./frontend/js/components/importExport.js');

const decisions = new Map([
  [2, { action: 'keep_existing', targetId: 10, fields: new Set() }],
  [3, { action: 'overwrite', targetId: 11, fields: new Set(['notes']) }],
  [4, { action: 'merge', targetId: 12, fields: new Set(['notes', 'tags']) }],
  [5, { action: 'merge', targetId: 13, fields: new Set() }],
  [6, { action: 'keep_both', targetId: 14, fields: new Set() }],
]);
const payload = buildResolutionsPayload(decisions);
const formatted = {
  life: formatImportFieldValue('warranty_coverage', { warranty_coverage: { is_lifetime: true } }),
  dur: formatImportFieldValue('warranty_coverage', {
    warranty_coverage: { is_lifetime: false, warranty_duration_years: 2, warranty_duration_months: 6, warranty_duration_days: 0, expiration_date: '2027-07-01' }
  }),
  tags: formatImportFieldValue('tags', { tags: ['Home', 'Kitchen'] }),
  att: formatImportFieldValue('attachments', { attachments: { documents: 2, claims: 1, document_urls: 0, paperless_links: 1 } }),
};
console.log(JSON.stringify({ payload, formatted }));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["payload"] == {
        "2": {"action": "keep_existing"},
        "3": {"action": "overwrite", "target_id": 11},
        "4": {"action": "merge", "target_id": 12, "fields": ["notes", "tags"]},
        "5": {"action": "keep_existing"},
        "6": {"action": "keep_both"},
    }
    assert out["formatted"]["life"] == "Lifetime"
    assert out["formatted"]["dur"] == "2y 6m (2027-07-01)"
    assert out["formatted"]["tags"] == "Home, Kitchen"
    assert out["formatted"]["att"] == "2 doc(s), 1 claim(s), 1 Paperless"


def test_import_merge_locale_keys_translated_across_all_locales():
    from backend.localization import SUPPORTED_LANGUAGES

    en = json.loads((LOCALES / "en" / "translation.json").read_text(encoding="utf-8"))
    action_keys = (
        "keep_existing",
        "overwrite_existing",
        "choose_fields",
        "keep_both",
        "skip_duplicate",
        "confirm_import",
        "show_all_fields",
        "show_differences_only",
    )
    msg_keys = (
        "import_merge_title",
        "import_merge_summary",
        "import_merge_apply_all",
        "import_merge_existing_col",
        "import_merge_incoming_col",
        "import_merge_field_col",
        "import_merge_matches_existing",
        "import_merge_identical",
        "import_merge_intra_file",
        "import_merge_errors_heading",
        "import_merge_footer_summary",
        "import_merge_result",
        "import_merge_field_coverage",
        "import_merge_field_status",
        "import_merge_field_attachments",
    )

    locale_files = sorted(LOCALES.glob("*/translation.json"))
    assert len(locale_files) == len(SUPPORTED_LANGUAGES)
    for loc_file in locale_files:
        lang = loc_file.parent.name
        data = json.loads(loc_file.read_text(encoding="utf-8"))
        for k in action_keys:
            val = data["actions"].get(k)
            assert isinstance(val, str) and val.strip(), (lang, "actions", k)
            if lang != "en":
                assert val != en["actions"][k], (lang, "actions", k, "not translated")
        for k in msg_keys:
            val = data["messages"].get(k)
            assert isinstance(val, str) and val.strip(), (lang, "messages", k)
            if lang != "en":
                assert val != en["messages"][k], (lang, "messages", k, "not translated")
