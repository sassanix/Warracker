"""Backup ZIP export (#182): CSV plus local documents, owner scoped."""
import io
import json
import zipfile


def test_backup_zip_includes_csv_documents_and_manifest(client, user_factory, warranty_factory, db_connection):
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


def test_backup_zip_import_restores_warranty_documents_and_claims(client, user_factory, warranty_factory, db_connection):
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

    imported = client.post(
        "/api/warranties/import/backup",
        headers=importer["headers"],
        data={"backup_file": (io.BytesIO(exported.data), "warracker_backup.zip")},
        content_type="multipart/form-data",
    )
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
