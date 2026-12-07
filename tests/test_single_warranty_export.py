"""Tests for single-warranty PDF/Excel/CSV/ZIP/QR exports (#152)."""

import io
import zipfile

from backend.warranty_single_export import (
    build_qr_png,
    build_single_csv,
    build_single_pdf,
    build_single_xlsx,
    build_single_zip,
    warranty_deep_link,
)

WARRANTY = {
    'product_name': 'Test Headphones',
    'vendor': 'Acme',
    'model_number': 'AC-1',
    'purchase_date': '2025-01-15',
    'expiration_date': '2027-01-15',
    'is_lifetime': False,
    'warranty_duration_years': 2,
    'warranty_duration_months': 0,
    'warranty_duration_days': 0,
    'warranty_type': 'Manufacturer',
    'status': 'active',
    'purchase_price': '99.99',
    'currency': 'USD',
    'serial_numbers': ['SN-1'],
    'tags': [{'name': 'audio'}],
    'product_url': 'https://example.com/headphones',
    'notes': 'Keep the receipt.',
}


def test_deep_link_accepts_only_http_https():
    assert warranty_deep_link('https://warracker.example.com/', 42) == 'https://warracker.example.com/index.html?warranty=42'
    assert warranty_deep_link('javascript:alert(1)', 42) == '/index.html?warranty=42'
    assert warranty_deep_link('', 42) == '/index.html?warranty=42'


def test_qr_png_is_a_png():
    png = build_qr_png('https://warracker.example.com/index.html?warranty=42')
    assert png[:8] == b'\x89PNG\r\n\x1a\n'


def test_single_csv_has_17_headers_and_one_row():
    lines = build_single_csv(WARRANTY, 'active').strip().split('\n')
    assert len(lines) == 2
    assert lines[0].count(',') == 16
    assert 'Test Headphones' in lines[1]


def test_single_xlsx_is_a_workbook_with_three_sheets():
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(build_single_xlsx(WARRANTY, [], [], 'active')))
    assert workbook.sheetnames == ['Warranty', 'Claims', 'Documents']
    assert workbook['Warranty']['B2'].value == 'Test Headphones'


def test_single_pdf_starts_with_pdf_magic():
    pdf = build_single_pdf(WARRANTY, [], [], build_qr_png('https://example.com'), 'active')
    assert pdf[:5] == b'%PDF-'


def test_single_zip_contains_csv_pdf_xlsx_qr_and_manifest():
    zip_bytes = build_single_zip(
        csv_text=build_single_csv(WARRANTY, 'active'),
        manifest={'format': 'warracker-single-warranty-export', 'version': 1, 'warranty_id': 42},
        local_files=[],
        qr_png=build_qr_png('https://example.com'),
        pdf_bytes=b'%PDF-fake',
        xlsx_bytes=b'PK-fake',
    )
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        assert set(archive.namelist()) == {
            'warranties.csv', 'warranty.pdf', 'warranty.xlsx', 'qr.png', 'manifest.json', 'README.txt',
        }
