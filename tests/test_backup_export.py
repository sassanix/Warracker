"""Backup ZIP export and import (#182): CSV, local documents, claims, and hardening."""
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import struct
import zipfile

import backend.warranties_routes as warranties_routes

REPO = Path(__file__).resolve().parent.parent
LOCALES = REPO / "locales"


def _make_backup_zip(csv_text, manifest, extra_files=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if csv_text is not None:
            zf.writestr("warranties.csv", csv_text)
        if manifest is not None:
            zf.writestr("manifest.json", manifest if isinstance(manifest, str) else json.dumps(manifest))
        for name, content in (extra_files or []):
            zf.writestr(name, content)
    buf.seek(0)
    return buf.getvalue()


def _import_zip(client, headers, zip_bytes, filename="warracker_backup.zip"):
    return client.post(
        "/api/warranties/import/backup",
        headers=headers,
        data={"backup_file": (io.BytesIO(zip_bytes), filename)},
        content_type="multipart/form-data",
    )


def test_backup_zip_includes_csv_documents_and_manifest(client, admin_user, user_factory, warranty_factory, db_connection):
    owner = user_factory()
    other = user_factory()
    headers = owner["headers"]

    created = warranty_factory(
        headers,
        product_name="=BackupWidget",
        invoice=(io.BytesIO(b"%PDF-1.4\ninvoice-bytes"), "invoice.pdf"),
    )
    assert created.status_code == 201, created.get_data(as_text=True)
    wid = created.get_json()["id"]

    other_created = warranty_factory(other["headers"], product_name="OtherWidget")
    assert other_created.status_code == 201, other_created.get_data(as_text=True)
    other_wid = other_created.get_json()["id"]

    with db_connection.cursor() as cur:
        cur.execute(
            "UPDATE warranties SET paperless_manual_id = %s WHERE id = %s",
            (4242, wid),
        )
    db_connection.commit()

    response = client.post(
        "/api/warranties/export/backup",
        headers=headers,
        json={"warranty_ids": [wid, other_wid]},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.headers["X-Warracker-Exported-Warranties"] == "1"
    assert response.headers["X-Warracker-Exported-Documents"] == "1"

    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = archive.namelist()
        assert "warranties.csv" in names
        assert "manifest.json" in names
        assert "README.txt" in names

        csv_text = archive.read("warranties.csv").decode("utf-8")
        assert "ProductName" in csv_text
        assert "\t=BackupWidget" in csv_text
        assert "OtherWidget" not in csv_text

        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["warranty_count"] == 1
        assert manifest["document_count"] == 1
        assert manifest["documents"][0]["document_type"] == "invoice"
        assert manifest["external_documents"] == [{
            "warranty_id": wid,
            "document_type": "manual",
            "source": "paperless",
            "paperless_document_id": 4242,
        }]

        document_name = manifest["documents"][0]["zip_path"]
        assert archive.read(document_name) == b"%PDF-1.4\ninvoice-bytes"


def test_backup_zip_rejects_empty_selection(client, user_factory):
    user = user_factory()
    response = client.post(
        "/api/warranties/export/backup",
        headers=user["headers"],
        json={"warranty_ids": []},
    )
    assert response.status_code == 400


def test_backup_zip_import_restores_warranty_documents_and_claims(client, admin_user, user_factory, warranty_factory, db_connection):
    owner = user_factory()
    importer = user_factory()
    headers = owner["headers"]

    created = warranty_factory(
        headers,
        product_name="RestoreWidget",
        invoice=(io.BytesIO(b"%PDF-1.4\nrestore-invoice"), "invoice.pdf"),
    )
    assert created.status_code == 201, created.get_data(as_text=True)
    wid = created.get_json()["id"]

    claim = client.post(
        f"/api/warranties/{wid}/claims",
        headers=headers,
        json={"claim_date": "2025-06-10", "status": "Submitted", "claim_number": "CLM-182"},
    )
    assert claim.status_code == 201, claim.get_data(as_text=True)
    cid = claim.get_json()["id"]
    claim_doc = client.post(
        f"/api/warranties/{wid}/claims/{cid}/documents",
        headers=headers,
        data={"file": (io.BytesIO(b"%PDF-1.4\nclaim-doc"), "claim.pdf")},
        content_type="multipart/form-data",
    )
    assert claim_doc.status_code == 201, claim_doc.get_data(as_text=True)

    exported = client.post(
        "/api/warranties/export/backup",
        headers=headers,
        json={"warranty_ids": [wid]},
    )
    assert exported.status_code == 200, exported.get_data(as_text=True)

    imported = _import_zip(client, importer["headers"], exported.data)
    assert imported.status_code == 200, imported.get_data(as_text=True)
    result = imported.get_json()
    assert result["success_count"] == 1
    assert result["document_count"] == 2
    assert result["claim_count"] == 1

    with db_connection.cursor() as cur:
        cur.execute(
            """
            SELECT w.id, w.invoice_path, c.id, d.file_path
            FROM warranties w
            JOIN users u ON u.id = w.user_id
            JOIN warranty_claims c ON c.warranty_id = w.id
            JOIN claim_documents d ON d.claim_id = c.id
            WHERE u.username = %s AND w.product_name = %s
            """,
            (importer["username"], "RestoreWidget"),
        )
        row = cur.fetchone()
    assert row is not None
    assert row[1].startswith("uploads/")
    assert row[3].startswith("uploads/")


def test_backup_zip_preserves_high_precision_prices_and_zero_price(client, admin_user, user_factory, warranty_factory, db_connection):
    owner = user_factory()
    importer = user_factory()
    cases = [
        ("PriceMid", "12345.67", Decimal("12345.67")),
        ("PriceBig", "1234567.89", Decimal("1234567.89")),
        ("PriceZero", "0.00", Decimal("0.00")),
    ]
    wids = []
    for name, price_str, _ in cases:
        r = warranty_factory(owner["headers"], product_name=name, purchase_price=price_str)
        assert r.status_code == 201, r.get_data(as_text=True)
        wids.append(r.get_json()["id"])

    exported = client.post("/api/warranties/export/backup", headers=owner["headers"], json={"warranty_ids": wids})
    assert exported.status_code == 200, exported.get_data(as_text=True)

    with zipfile.ZipFile(io.BytesIO(exported.data)) as zf:
        csv_text = zf.read("warranties.csv").decode("utf-8")
    assert '"12345.67"' in csv_text
    assert '"1234567.89"' in csv_text
    assert "e+06" not in csv_text.lower()

    imported = _import_zip(client, importer["headers"], exported.data)
    assert imported.status_code == 200, imported.get_data(as_text=True)
    assert imported.get_json()["success_count"] == 3

    with db_connection.cursor() as cur:
        cur.execute(
            """
            SELECT w.product_name, w.purchase_price
            FROM warranties w
            JOIN users u ON u.id = w.user_id
            WHERE u.username = %s
            """,
            (importer["username"],),
        )
        restored = dict(cur.fetchall())

    for name, _, expected in cases:
        assert restored[name] == expected


def test_backup_zip_round_trip_preserves_metadata_non_ascii_extension_and_bounds_filenames(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    owner = user_factory()
    headers = owner["headers"]

    tag_resp = client.post("/api/tags", headers=headers, json={"name": "HomeLab", "color": "#22aa88"})
    assert tag_resp.status_code == 201, tag_resp.get_data(as_text=True)
    tag_id = tag_resp.get_json()["id"]

    created = warranty_factory(
        headers,
        product_name="RoundTripNAS",
        vendor="Synology",
        notes="Rack unit",
        model_number="DS923+",
        currency="EUR",
        **{"serial_numbers[]": ["SN-ALPHA", "SN-BETA"]},
        tag_ids=json.dumps([tag_id]),
        invoice_url="https://example.com/inv.pdf",
        manual_url="https://example.com/man.pdf",
        other_document_url="https://example.com/other.pdf",
        invoice=(io.BytesIO(b"%PDF-1.4\norig-invoice"), "my_receipt.pdf"),
    )
    assert created.status_code == 201, created.get_data(as_text=True)
    wid = created.get_json()["id"]

    claim = client.post(
        f"/api/warranties/{wid}/claims",
        headers=headers,
        json={"claim_date": "2025-07-01", "status": "Approved", "claim_number": "CLM-RT"},
    )
    assert claim.status_code == 201, claim.get_data(as_text=True)
    cid = claim.get_json()["id"]
    claim_doc = client.post(
        f"/api/warranties/{wid}/claims/{cid}/documents",
        headers=headers,
        data={"file": (io.BytesIO(b"%PDF-1.4\ncjk-claim"), "請求書.pdf")},
        content_type="multipart/form-data",
    )
    assert claim_doc.status_code == 201, claim_doc.get_data(as_text=True)

    assert client.patch(f"/api/warranties/{wid}/archive", headers=headers, json={"archived": True}).status_code == 200
    assert client.patch(f"/api/warranties/{wid}/void", headers=headers, json={"voided": True}).status_code == 200

    # Repeated export -> import cycles must not grow filenames unboundedly
    current_user = owner
    current_wid = wid
    stored_lengths = []
    for _ in range(4):
        exp = client.post(
            "/api/warranties/export/backup",
            headers=current_user["headers"],
            json={"warranty_ids": [current_wid]},
        )
        assert exp.status_code == 200, exp.get_data(as_text=True)
        next_user = user_factory()
        imp = _import_zip(client, next_user["headers"], exp.data)
        assert imp.status_code == 200, imp.get_data(as_text=True)
        with db_connection.cursor() as cur:
            cur.execute(
                """
                SELECT w.id, w.invoice_path, w.archived_at, w.voided_at,
                       w.invoice_url, w.manual_url, w.other_document_url,
                       w.vendor, w.notes, w.model_number, w.currency,
                       d.file_path
                FROM warranties w
                JOIN users u ON u.id = w.user_id
                JOIN warranty_claims c ON c.warranty_id = w.id
                JOIN claim_documents d ON d.claim_id = c.id
                WHERE u.username = %s AND w.product_name = 'RoundTripNAS'
                """,
                (next_user["username"],),
            )
            row = cur.fetchone()
            assert row is not None
            current_wid = row[0]
            cur.execute("SELECT serial_number FROM serial_numbers WHERE warranty_id = %s ORDER BY serial_number", (current_wid,))
            serials = [r[0] for r in cur.fetchall()]
            cur.execute(
                "SELECT t.name FROM tags t JOIN warranty_tags wt ON t.id = wt.tag_id WHERE wt.warranty_id = %s",
                (current_wid,),
            )
            tags = [r[0] for r in cur.fetchall()]
        invoice_path, archived_at, voided_at, inv_url, man_url, oth_url, vendor, notes, model_num, currency, claim_path = row[1:]
        assert archived_at is not None
        assert voided_at is not None
        assert inv_url == "https://example.com/inv.pdf"
        assert man_url == "https://example.com/man.pdf"
        assert oth_url == "https://example.com/other.pdf"
        assert (vendor, notes, model_num, currency) == ("Synology", "Rack unit", "DS923+", "EUR")
        assert serials == ["SN-ALPHA", "SN-BETA"]
        assert tags == ["HomeLab"]
        assert invoice_path.endswith(".pdf")
        assert claim_path.endswith(".pdf")  # Non-ASCII 請求書.pdf retains .pdf extension
        stored_lengths.append((len(os.path.basename(invoice_path)), len(os.path.basename(claim_path))))
        current_user = next_user

    # Filename lengths stay constant across repeated round-trips (no prefix accumulation)
    assert stored_lengths[-1][0] == stored_lengths[0][0]
    assert stored_lengths[-1][1] == stored_lengths[0][1]
    assert max(max(pair) for pair in stored_lengths) < 120


def test_backup_zip_rejects_malformed_payloads_zip_slip_duplicates_and_corrupt_crc(client, admin_user, user_factory):
    user = user_factory()
    headers = user["headers"]

    # Non-dict JSON body and boolean warranty_ids on export
    assert client.post("/api/warranties/export/backup", headers=headers, json=[1, 2]).status_code == 400
    assert client.post("/api/warranties/export/backup", headers=headers, json={"warranty_ids": [True]}).status_code == 400

    valid_csv = "ProductName,PurchaseDate,ExpirationDate\nSafeItem,2025-01-01,2026-01-01\n"
    valid_manifest = {"format": "warracker-backup-zip", "version": 2, "warranties": []}

    # Unsafe member paths (Zip Slip, absolute, backslash, dotfile)
    for bad_path in ("../escape.pdf", "/etc/passwd", "docs\\bad.pdf", ".secret"):
        bad_zip = _make_backup_zip(valid_csv, valid_manifest, extra_files=[(bad_path, b"x")])
        r = _import_zip(client, headers, bad_zip)
        assert r.status_code == 400, f"expected 400 for {bad_path}: {r.status_code}"

    # Duplicate member paths in ZIP
    import warnings
    dup_buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(dup_buf, "w") as zf:
            zf.writestr("warranties.csv", valid_csv)
            zf.writestr("manifest.json", json.dumps(valid_manifest))
            zf.writestr("documents/a.pdf", b"%PDF-1.4\none")
            zf.writestr("documents/a.pdf", b"%PDF-1.4\ntwo")
    assert _import_zip(client, headers, dup_buf.getvalue()).status_code == 400

    # Missing required members / bad format / non-dict manifest / non-list manifest keys
    assert _import_zip(client, headers, _make_backup_zip(valid_csv, None)).status_code == 400
    assert _import_zip(client, headers, _make_backup_zip(None, valid_manifest)).status_code == 400
    assert _import_zip(client, headers, _make_backup_zip(valid_csv, "[]")).status_code == 400
    assert _import_zip(client, headers, _make_backup_zip(valid_csv, {"format": "other"})).status_code == 400
    assert _import_zip(client, headers, _make_backup_zip(valid_csv, {**valid_manifest, "documents": {}})).status_code == 400

    # Corrupted central-directory CRC on manifest.json returns 400 (never 500)
    corrupt_bytes = bytearray(_make_backup_zip(valid_csv, valid_manifest))
    cd_idx = corrupt_bytes.find(b"PK\x01\x02")
    assert cd_idx != -1
    corrupt_bytes[cd_idx + 16] ^= 0xFF
    r_corrupt = _import_zip(client, headers, bytes(corrupt_bytes))
    assert r_corrupt.status_code == 400, r_corrupt.get_data(as_text=True)


def test_backup_zip_enforces_total_extracted_budget_against_amplification_and_spoofed_sizes(
    app, client, admin_user, user_factory, db_connection
):
    user = user_factory()
    headers = user["headers"]
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    before_files = set(upload_dir.iterdir())

    csv_text = "ProductName,PurchaseDate,ExpirationDate\nBombItem,2025-01-01,2026-01-01\n"
    payload = b"%PDF-1.4\n" + (b"A" * 2048)

    # 1. Manifest amplification: one 2 KB ZIP member referenced 5 times (> 4 KB budget)
    amp_manifest = {
        "format": "warracker-backup-zip",
        "version": 2,
        "warranties": [{"source_warranty_id": 1, "csv_row_number": 2}],
        "claims": [{"source_claim_id": 10, "source_warranty_id": 1, "claim_date": "2025-02-01", "status": "Submitted"}],
        "documents": [
            {"warranty_id": 1, "claim_id": 10, "document_type": "claim", "zip_path": "documents/shared.pdf", "original_filename": f"doc{i}.pdf"}
            for i in range(5)
        ],
        "external_documents": [],
    }
    amp_zip = _make_backup_zip(csv_text, amp_manifest, extra_files=[("documents/shared.pdf", payload)])

    # 2. Spoofed file_size header (file_size=0 in ZIP central directory while actual decompressed bytes > budget)
    spoof_manifest = {
        "format": "warracker-backup-zip",
        "version": 2,
        "warranties": [{"source_warranty_id": 1, "csv_row_number": 2}],
        "claims": [],
        "documents": [
            {"warranty_id": 1, "document_type": "invoice", "zip_path": "documents/big.pdf", "original_filename": "big.pdf"}
        ],
        "external_documents": [],
    }
    raw_spoof = bytearray(
        _make_backup_zip(csv_text, spoof_manifest, extra_files=[("documents/big.pdf", b"%PDF-1.4\n" + os.urandom(16384))])
    )
    # Patch uncompressed size in central directory header for documents/big.pdf to 0
    cd_marker = b"PK\x01\x02"
    pos = 0
    while True:
        idx = raw_spoof.find(cd_marker, pos)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", raw_spoof, idx + 28)[0]
        member_name = bytes(raw_spoof[idx + 46 : idx + 46 + name_len])
        if member_name == b"documents/big.pdf":
            struct.pack_into("<I", raw_spoof, idx + 24, 0)
        pos = idx + 4

    prev_budget = app.config.get("BACKUP_MAX_TOTAL_BYTES")
    app.config["BACKUP_MAX_TOTAL_BYTES"] = 4096
    try:
        r_amp = _import_zip(client, headers, amp_zip)
        assert r_amp.status_code == 400, r_amp.get_data(as_text=True)
        assert "too large" in r_amp.get_json()["error"].lower()

        r_spoof = _import_zip(client, headers, bytes(raw_spoof))
        assert r_spoof.status_code == 400, r_spoof.get_data(as_text=True)
        spoof_err = r_spoof.get_json()["error"].lower()
        assert "too large" in spoof_err or "corrupted" in spoof_err
    finally:
        if prev_budget is None:
            app.config.pop("BACKUP_MAX_TOTAL_BYTES", None)
        else:
            app.config["BACKUP_MAX_TOTAL_BYTES"] = prev_budget

    # Neither aborted import may leave orphaned files on disk or DB rows
    assert set(upload_dir.iterdir()) == before_files
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM warranties w JOIN users u ON u.id = w.user_id WHERE u.username = %s",
            (user["username"],),
        )
        assert cur.fetchone()[0] == 0


def test_backup_zip_rejects_disallowed_extensions_and_deduplicates_warranty_doc_types(
    app, client, admin_user, user_factory
):
    user = user_factory()
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    before_files = set(upload_dir.iterdir())

    csv_text = "ProductName,PurchaseDate,ExpirationDate\nExtCheck,2025-01-01,2026-01-01\n"
    manifest = {
        "format": "warracker-backup-zip",
        "version": 2,
        "warranties": [{"source_warranty_id": 1, "csv_row_number": 2}],
        "claims": [],
        "documents": [
            {"warranty_id": 1, "document_type": "invoice", "zip_path": "documents/ok1.pdf", "original_filename": "ok1.pdf"},
            {"warranty_id": 1, "document_type": "invoice", "zip_path": "documents/dup2.pdf", "original_filename": "dup2.pdf"},
            {"warranty_id": 1, "document_type": "manual", "zip_path": "documents/xss.html", "original_filename": "xss.html"},
            {"warranty_id": 1, "document_type": "photo", "zip_path": "documents/notimg.pdf", "original_filename": "notimg.pdf"},
        ],
        "external_documents": [],
    }
    zip_bytes = _make_backup_zip(
        csv_text,
        manifest,
        extra_files=[
            ("documents/ok1.pdf", b"%PDF-1.4\nfirst"),
            ("documents/dup2.pdf", b"%PDF-1.4\nsecond"),
            ("documents/xss.html", b"<script>alert(1)</script>"),
            ("documents/notimg.pdf", b"%PDF-1.4\nnot-a-photo"),
        ],
    )

    resp = _import_zip(client, user["headers"], zip_bytes)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["success_count"] == 1
    assert body["document_count"] == 1
    assert body["skipped_documents"] == 3
    # Only the single accepted invoice file was written to UPLOAD_FOLDER
    assert len(set(upload_dir.iterdir()) - before_files) == 1


def test_backup_zip_enforces_paperless_ownership_and_skips_invalid_ids(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    owner = user_factory()
    other = user_factory()

    created = warranty_factory(owner["headers"], product_name="PaperlessItem")
    assert created.status_code == 201
    wid = created.get_json()["id"]

    claim = client.post(
        f"/api/warranties/{wid}/claims",
        headers=owner["headers"],
        json={"claim_date": "2025-05-01", "status": "Submitted"},
    )
    assert claim.status_code == 201
    cid = claim.get_json()["id"]

    with db_connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (owner["username"],))
        owner_id = cur.fetchone()[0]
        cur.execute(
            "UPDATE warranties SET paperless_invoice_id = 5001 WHERE id = %s",
            (wid,),
        )
        cur.execute(
            "INSERT INTO claim_documents (claim_id, original_filename, file_path, paperless_document_id) "
            "VALUES (%s, 'paperless.pdf', NULL, 5002)",
            (cid,),
        )
        cur.execute(
            "INSERT INTO paperless_document_ownership (paperless_document_id, user_id) "
            "VALUES (5001, %s), (5002, %s) ON CONFLICT DO NOTHING",
            (owner_id, owner_id),
        )
    db_connection.commit()

    exported = client.post(
        "/api/warranties/export/backup",
        headers=owner["headers"],
        json={"warranty_ids": [wid]},
    )
    assert exported.status_code == 200

    # Another non-admin user must NOT be able to relink owner's Paperless documents
    other_imp = _import_zip(client, other["headers"], exported.data)
    assert other_imp.status_code == 200, other_imp.get_data(as_text=True)
    other_body = other_imp.get_json()
    assert other_body["success_count"] == 1
    assert other_body["skipped_documents"] == 2

    with db_connection.cursor() as cur:
        cur.execute(
            """
            SELECT w.paperless_invoice_id,
                   (SELECT COUNT(*) FROM claim_documents d
                    JOIN warranty_claims c ON d.claim_id = c.id
                    WHERE c.warranty_id = w.id)
            FROM warranties w JOIN users u ON u.id = w.user_id
            WHERE u.username = %s AND w.product_name = 'PaperlessItem'
            """,
            (other["username"],),
        )
        row = cur.fetchone()
    assert row == (None, 0)

    # Owner re-importing their own backup CAN relink both Paperless documents
    owner_imp = _import_zip(client, owner["headers"], exported.data)
    assert owner_imp.status_code == 200, owner_imp.get_data(as_text=True)
    assert owner_imp.get_json()["skipped_documents"] == 0

    # Invalid Paperless IDs (non-int, bool, negative, overflow) are skipped without failing the row
    csv_text = "ProductName,PurchaseDate,ExpirationDate\nBadPPL,2025-01-01,2026-01-01\n"
    bad_ppl_manifest = {
        "format": "warracker-backup-zip",
        "version": 2,
        "warranties": [{
            "source_warranty_id": 1,
            "csv_row_number": 2,
            "paperless_invoice_id": "not-an-int",
            "paperless_manual_id": True,
            "paperless_photo_id": -5,
            "paperless_other_id": 999999999999,
        }],
        "claims": [{"source_claim_id": 7, "source_warranty_id": 1, "status": "Submitted", "claim_number": "C" * 300}],
        "documents": [],
        "external_documents": [
            {"warranty_id": 1, "claim_id": 7, "document_type": "claim", "paperless_document_id": "bad"}
        ],
    }
    bad_ppl_resp = _import_zip(client, other["headers"], _make_backup_zip(csv_text, bad_ppl_manifest))
    assert bad_ppl_resp.status_code == 200, bad_ppl_resp.get_data(as_text=True)
    bad_body = bad_ppl_resp.get_json()
    assert bad_body["success_count"] == 1
    assert bad_body["claim_count"] == 1  # Missing claim_date defaulted cleanly; overlong claim_number truncated
    assert bad_body["skipped_documents"] == 5


def test_backup_zip_savepoint_rollback_preserves_tag_cache_and_cleans_up_files(
    app, client, admin_user, user_factory, db_connection, monkeypatch
):
    user = user_factory()
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    before_files = set(upload_dir.iterdir())

    csv_text = (
        "ProductName,PurchaseDate,ExpirationDate,Tags\n"
        'FailRow,2025-01-01,2026-01-01,"[""SharedRollbackTag""]"\n'
        'GoodRow,2025-01-01,2026-01-01,"[""SharedRollbackTag""]"\n'
    )
    manifest = {
        "format": "warracker-backup-zip",
        "version": 2,
        "warranties": [
            {"source_warranty_id": 1, "csv_row_number": 2},
            {"source_warranty_id": 2, "csv_row_number": 3},
        ],
        "claims": [],
        "documents": [
            {"warranty_id": 1, "document_type": "invoice", "zip_path": "documents/r1_inv.pdf", "original_filename": "r1_inv.pdf"},
            {"warranty_id": 1, "document_type": "manual", "zip_path": "documents/r1_boom.pdf", "original_filename": "r1_boom.pdf"},
            {"warranty_id": 2, "document_type": "invoice", "zip_path": "documents/r2_inv.pdf", "original_filename": "r2_inv.pdf"},
        ],
        "external_documents": [],
    }
    zip_bytes = _make_backup_zip(
        csv_text,
        manifest,
        extra_files=[
            ("documents/r1_inv.pdf", b"%PDF-1.4\nrow1-invoice"),
            ("documents/r1_boom.pdf", b"%PDF-1.4\nrow1-boom"),
            ("documents/r2_inv.pdf", b"%PDF-1.4\nrow2-invoice"),
        ],
    )

    real_read = warranties_routes._read_backup_member

    def flaky_read(archive, info, max_bytes, total_budget=None):
        if info.filename == "documents/r1_boom.pdf":
            raise OSError("simulated disk error mid-row")
        return real_read(archive, info, max_bytes, total_budget=total_budget)

    monkeypatch.setattr(warranties_routes, "_read_backup_member", flaky_read)

    resp = _import_zip(client, user["headers"], zip_bytes)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["success_count"] == 1
    assert body["failure_count"] == 1
    assert body["document_count"] == 1  # Only GoodRow's invoice counted

    # Exactly 1 new file on disk (FailRow's r1_inv.pdf was cleaned up on rollback)
    new_files = set(upload_dir.iterdir()) - before_files
    assert len(new_files) == 1

    # GoodRow succeeded AND linked SharedRollbackTag cleanly (tag cache wasn't poisoned by FailRow's rollback)
    with db_connection.cursor() as cur:
        cur.execute(
            """
            SELECT w.product_name, t.name
            FROM warranties w
            JOIN users u ON u.id = w.user_id
            JOIN warranty_tags wt ON wt.warranty_id = w.id
            JOIN tags t ON t.id = wt.tag_id
            WHERE u.username = %s
            """,
            (user["username"],),
        )
        rows = cur.fetchall()
    assert rows == [("GoodRow", "SharedRollbackTag")]


def test_backup_zip_locale_keys_translated_across_all_20_locales():
    en_data = json.loads((LOCALES / "en" / "translation.json").read_text(encoding="utf-8"))
    en_backup = en_data["actions"]["backup_zip"]
    en_skipped = en_data["messages"]["backup_documents_skipped"]
    assert "{{count}}" in en_skipped

    for locale_file in sorted(LOCALES.glob("*/translation.json")):
        lang = locale_file.parent.name
        data = json.loads(locale_file.read_text(encoding="utf-8"))
        val_backup = data["actions"].get("backup_zip", "")
        val_skipped = data["messages"].get("backup_documents_skipped", "")
        assert val_backup.strip(), f"{lang} missing actions.backup_zip"
        assert "{{count}}" in val_skipped, f"{lang} missing {{{{count}}}} in messages.backup_documents_skipped"
        if lang != "en":
            assert val_backup != en_backup, f"{lang} has untranslated actions.backup_zip"
            assert val_skipped != en_skipped, f"{lang} has untranslated messages.backup_documents_skipped"

