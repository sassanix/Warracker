"""Tests for single-warranty PDF/Excel/CSV/ZIP/QR exports and deep links (#152)."""

from decimal import Decimal
import io
import json
from pathlib import Path
import subprocess
import zipfile

from openpyxl import load_workbook
from PIL import Image as PilImage

from backend.warranty_single_export import (
    build_qr_png,
    build_single_csv,
    build_single_pdf,
    build_single_xlsx,
    build_single_zip,
    warranty_deep_link,
    warranty_detail_rows,
)

REPO = Path(__file__).resolve().parent.parent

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


def test_single_csv_has_17_headers_exact_prices_and_formula_neutralization():
    w = {**WARRANTY, 'product_name': '=AT&T Router', 'purchase_price': Decimal('1234567.89')}
    lines = build_single_csv(w, 'active').strip().split('\n')
    assert len(lines) == 2
    assert lines[0].count(',') == 16
    assert '\t=AT&T Router' in lines[1]
    assert '"1234567.89"' in lines[1]


def test_single_xlsx_has_single_status_row_and_neutralizes_formulas_and_control_chars():
    w = {
        **WARRANTY,
        'product_name': '=HYPERLINK("http://evil.example","Click")',
        'vendor': '+CMD|calc\x00\x0b',
        'purchase_price': Decimal('12345.67'),
    }
    claims = [{
        'claim_date': '2025-06-01',
        'status': 'Submitted',
        'claim_number': '=1+1',
        'description': '@SUM(A1:A2)\x07',
        'resolution': '-2+3',
        'resolution_date': '2025-06-10',
    }]
    docs = [{'document_type': 'manual', 'name': '', 'url': 'https://example.com/manual.pdf', 'paperless_document_id': None}]

    workbook = load_workbook(io.BytesIO(build_single_xlsx(w, claims, docs, 'expiring')))
    assert workbook.sheetnames == ['Warranty', 'Claims', 'Documents']

    ws = workbook['Warranty']
    fields = [ws.cell(row=r, column=1).value for r in range(2, ws.max_row + 1)]
    assert fields.count('Status') == 1
    status_row = fields.index('Status') + 2
    assert ws.cell(row=status_row, column=2).value == 'expiring'

    # Formula strings must be stored as plain text (data_type == 's'), never formulas ('f')
    prod_cell = ws['B2']
    assert prod_cell.data_type == 's'
    assert prod_cell.value.startswith('\t=')
    assert '\x00' not in ws['B3'].value and '\x0b' not in ws['B3'].value

    claim_num_cell = workbook['Claims']['C2']
    assert claim_num_cell.data_type == 's'
    assert claim_num_cell.value.startswith('\t=')

    assert workbook['Documents']['D2'].value == 'https://example.com/manual.pdf'


def test_single_pdf_escapes_xml_markup_wraps_long_text_and_handles_portrait_exif_photo(tmp_path):
    # Portrait image with EXIF Orientation tag (6 = rotate 90 CW)
    photo_file = tmp_path / 'portrait.jpg'
    img = PilImage.new('RGB', (400, 900), color=(40, 120, 200))
    exif = img.getexif()
    exif[274] = 6
    img.save(photo_file, format='JPEG', exif=exif)

    w = {
        **WARRANTY,
        'product_name': 'AT&T <img src="/etc/passwd"/> & B&H "Special"',
        'notes': ('Very long note with <script> & symbols. ' * 25) + '\nSecond line.',
    }
    claims = [{
        'claim_date': '2025-06-01',
        'status': 'Resolved',
        'claim_number': 'CLM & <001>',
        'description': 'Screen cracked & <flickering>',
        'resolution': 'Replaced unit & extended support',
        'resolution_date': '2025-06-15',
    }]
    docs = [
        {'document_type': 'invoice', 'original_filename': 'B&H <invoice>.pdf'},
        {'document_type': 'manual', 'name': '', 'url': 'https://example.com/m?a=1&b=2'},
    ]
    rows = warranty_detail_rows(w, status='active')
    assert [label for label, _ in rows].count('Status') == 1

    pdf = build_single_pdf(w, claims, docs, build_qr_png('https://example.com/index.html?warranty=1'), 'active', str(photo_file))
    assert pdf[:5] == b'%PDF-'
    assert len(pdf) > 1000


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


def test_single_export_api_owner_global_view_privacy_redaction_and_access_control(
    client, admin_user, user_factory, warranty_factory, db_connection, monkeypatch
):
    owner = user_factory()
    reader = user_factory()

    created = warranty_factory(
        owner['headers'],
        product_name='AT&T Fiber Gateway',
        purchase_price='199.95',
        manual_url='https://example.com/gateway-manual.pdf',
        other_document_url='https://private.example/secret-other.pdf',
        invoice=(io.BytesIO(b'%PDF-1.4\nshared-invoice'), 'invoice.pdf'),
        other_document=(io.BytesIO(b'%PDF-1.4\nprivate-other-doc'), 'private_receipt.pdf'),
    )
    assert created.status_code == 201, created.get_data(as_text=True)
    wid = created.get_json()['id']

    claim = client.post(
        f'/api/warranties/{wid}/claims',
        headers=owner['headers'],
        json={
            'claim_date': '2025-07-01',
            'status': 'Submitted',
            'claim_number': 'SECRET-CLM-99',
            'description': 'Private claim details & notes',
        },
    )
    assert claim.status_code == 201, claim.get_data(as_text=True)
    cid = claim.get_json()['id']
    claim_doc = client.post(
        f'/api/warranties/{wid}/claims/{cid}/documents',
        headers=owner['headers'],
        data={'file': (io.BytesIO(b'%PDF-1.4\nprivate-claim-doc'), 'secret_claim.pdf')},
        content_type='multipart/form-data',
    )
    assert claim_doc.status_code == 201, claim_doc.get_data(as_text=True)

    # Prefer non-localhost APP_BASE_URL over Compose-default localhost FRONTEND_URL
    monkeypatch.setenv('FRONTEND_URL', 'http://localhost:8005')
    monkeypatch.setenv('APP_BASE_URL', 'https://warracker.example.com')

    # Unauthenticated and invalid format checks
    assert client.get(f'/api/warranties/{wid}/export?format=pdf').status_code == 401
    assert client.get(f'/api/warranties/{wid}/export?format=exe', headers=owner['headers']).status_code == 400
    assert client.get('/api/warranties/999999/export?format=pdf', headers=owner['headers']).status_code == 404

    # Owner gets QR with exact X-Warracker-Deep-Link header and no-store cache control
    qr_resp = client.get(f'/api/warranties/{wid}/qr', headers=owner['headers'])
    assert qr_resp.status_code == 200
    assert qr_resp.data[:8] == b'\x89PNG\r\n\x1a\n'
    assert qr_resp.headers['X-Warracker-Deep-Link'] == f'https://warracker.example.com/index.html?warranty={wid}'
    assert 'no-store' in qr_resp.headers.get('Cache-Control', '')

    # Owner gets PDF, CSV, XLSX, and ZIP containing invoice, URL-only manual, other_document, claims & claim docs
    for fmt, prefix in (('pdf', b'%PDF-'), ('csv', b'"ProductName"')):
        r = client.get(f'/api/warranties/{wid}/export?format={fmt}', headers=owner['headers'])
        assert r.status_code == 200, r.get_data(as_text=True)
        assert r.data.startswith(prefix)

    owner_zip = client.get(f'/api/warranties/{wid}/export?format=zip', headers=owner['headers'])
    assert owner_zip.status_code == 200, owner_zip.get_data(as_text=True)
    with zipfile.ZipFile(io.BytesIO(owner_zip.data)) as zf:
        names = zf.namelist()
        assert any('/invoice-' in n for n in names)
        assert any('/other-' in n for n in names)
        assert any('/claims/' in n for n in names)
        manifest = json.loads(zf.read('manifest.json'))
        doc_types = {d['document_type'] for d in manifest['documents']}
        assert {'invoice', 'manual', 'other', 'claim'}.issubset(doc_types)
        wb = load_workbook(io.BytesIO(zf.read('warranty.xlsx')))
        assert wb['Claims']['C2'].value == 'SECRET-CLM-99'

    # Ensure global view is enabled for non-admins
    with db_connection.cursor() as cur:
        cur.execute(
            "INSERT INTO site_settings (key, value) VALUES ('global_view_enabled', 'true'), ('global_view_admin_only', 'false') "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        )
    db_connection.commit()

    # Non-owner global-view reader MUST NOT receive other_document, claims, or claim_documents
    reader_get = client.get(f'/api/warranties/{wid}', headers=reader['headers'])
    assert reader_get.status_code == 200
    reader_json = reader_get.get_json()
    assert reader_json['other_document_path'] is None
    assert reader_json['other_document_url'] is None
    assert reader_json['paperless_other_id'] is None

    reader_zip = client.get(f'/api/warranties/{wid}/export?format=zip', headers=reader['headers'])
    assert reader_zip.status_code == 200, reader_zip.get_data(as_text=True)
    with zipfile.ZipFile(io.BytesIO(reader_zip.data)) as zf:
        names = zf.namelist()
        assert any('/invoice-' in n for n in names)
        assert not any('/other-' in n for n in names), f'leaked other_document in ZIP: {names}'
        assert not any('/claims/' in n for n in names), f'leaked claim_document in ZIP: {names}'
        manifest = json.loads(zf.read('manifest.json'))
        reader_doc_types = {d['document_type'] for d in manifest['documents']}
        assert 'other' not in reader_doc_types
        assert 'claim' not in reader_doc_types
        wb = load_workbook(io.BytesIO(zf.read('warranty.xlsx')))
        assert wb['Claims'].max_row == 1  # Header row only; no private claims leaked

    # Admin still gets full access including claims and other_document
    admin_zip = client.get(f'/api/warranties/{wid}/export?format=zip', headers=admin_user['headers'])
    assert admin_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(admin_zip.data)) as zf:
        assert any('/other-' in n for n in zf.namelist())
        assert any('/claims/' in n for n in zf.namelist())

    # With global view disabled, non-owner gets 404 on single GET, QR, and export
    with db_connection.cursor() as cur:
        cur.execute("UPDATE site_settings SET value = 'false' WHERE key = 'global_view_enabled'")
    db_connection.commit()
    try:
        assert client.get(f'/api/warranties/{wid}', headers=reader['headers']).status_code == 404
        assert client.get(f'/api/warranties/{wid}/qr', headers=reader['headers']).status_code == 404
        assert client.get(f'/api/warranties/{wid}/export?format=pdf', headers=reader['headers']).status_code == 404
    finally:
        with db_connection.cursor() as cur:
            cur.execute("UPDATE site_settings SET value = 'true' WHERE key = 'global_view_enabled'")
        db_connection.commit()


def test_auth_redirect_preserves_numeric_warranty_deep_link():
    script = (REPO / 'frontend' / 'auth-redirect.js').read_text(encoding='utf-8')
    node_code = f"""
const vm = require('vm');
function runCase(search) {{
  const storage = {{}};
  const session = {{}};
  let redirectedTo = null;
  const ctx = {{
    URLSearchParams,
    localStorage: {{
      getItem: (k) => (k in storage ? storage[k] : null),
      setItem: (k, v) => {{ storage[k] = String(v); }},
      removeItem: (k) => {{ delete storage[k]; }},
    }},
    sessionStorage: {{
      getItem: (k) => (k in session ? session[k] : null),
      setItem: (k, v) => {{ session[k] = String(v); }},
      removeItem: (k) => {{ delete session[k]; }},
    }},
    document: {{ currentScript: {{ getAttribute: () => 'true' }} }},
    window: {{
      location: {{
        pathname: '/index.html',
        search,
        get href() {{ return redirectedTo; }},
        set href(v) {{ redirectedTo = v; }},
      }},
      atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    }},
    console,
  }};
  vm.runInNewContext({json.dumps(script)}, ctx);
  return {{ redirectedTo, pending: session.warracker_pending_warranty || null }};
}}
const ok = runCase('?warranty=42');
const bad = runCase('?warranty=javascript:alert(1)');
if (ok.redirectedTo !== 'login.html' || ok.pending !== '42') {{
  throw new Error('Expected numeric warranty deep link preserved: ' + JSON.stringify(ok));
}}
if (bad.redirectedTo !== 'login.html' || bad.pending !== null) {{
  throw new Error('Expected non-numeric warranty param ignored: ' + JSON.stringify(bad));
}}
"""
    proc = subprocess.run(['node', '-e', node_code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_single_export_base_url_prefers_request_host_over_localhost_env(monkeypatch):
    from flask import Flask
    from backend import warranties_routes

    app = Flask(__name__)

    monkeypatch.setenv('FRONTEND_URL', 'http://localhost:8005')
    monkeypatch.setenv('APP_BASE_URL', 'http://127.0.0.1:8005')
    with app.test_request_context('/', base_url='https://warracker.lan:8443'):
        assert warranties_routes._single_export_base_url() == 'https://warracker.lan:8443'

    # Direct localhost backend request must preserve configured localhost FRONTEND_URL port
    with app.test_request_context('/', base_url='http://127.0.0.1:5000'):
        assert warranties_routes._single_export_base_url() == 'http://localhost:8005'

    monkeypatch.setenv('APP_BASE_URL', 'https://warracker.example.com/')
    with app.test_request_context('/', base_url='https://warracker.lan:8443'):
        assert warranties_routes._single_export_base_url() == 'https://warracker.example.com'

    monkeypatch.delenv('FRONTEND_URL', raising=False)
    monkeypatch.delenv('APP_BASE_URL', raising=False)
    with app.test_request_context('/', base_url='http://127.0.0.1:5000'):
        assert warranties_routes._single_export_base_url() == 'http://127.0.0.1:5000'


def test_qr_url_parser_and_shared_ocr_review_modal():
    import_export_src = (REPO / 'frontend' / 'js' / 'components' / 'importExport.js').read_text(encoding='utf-8')
    shared_modals_src = (REPO / 'frontend' / 'js' / 'components' / 'sharedModals.js').read_text(encoding='utf-8')
    # Extract extractWarrantyIdFromQrValue cleanly without browser-only imports
    start = import_export_src.index('function extractWarrantyIdFromQrValue')
    end = import_export_src.index('\nfunction ', start + 1)
    fn_src = import_export_src[start:end]

    node_code = f"""
globalThis.window = {{ location: {{ origin: 'https://warracker.example.com' }} }};
{fn_src}
const cases = [
  ['https://warracker.example.com/index.html?warranty=42', 42],
  ['http://192.168.1.50:8005/?warranty=7', 7],
  ['/index.html?warranty=15', 15],
  ['?warranty=9', 9],
  ['https://warracker.example.com/index.html?warranty=0', null],
  ['javascript:alert(1)?warranty=42', null],
  ['data:text/html,?warranty=42', null],
  ['https://example.com/not-a-warranty', null],
  ['', null],
];
for (const [input, expected] of cases) {{
  const actual = extractWarrantyIdFromQrValue(input);
  if (actual !== expected) {{
    throw new Error(`extractWarrantyIdFromQrValue(${{JSON.stringify(input)}}) = ${{actual}}, expected ${{expected}}`);
  }}
}}
const sharedSrc = {json.dumps(shared_modals_src)};
if (!sharedSrc.includes('id="ocrReviewModal"') || !sharedSrc.includes('ocrReviewModal:')) {{
  throw new Error('sharedModals.js must provide ocrReviewModal builder');
}}
"""
    proc = subprocess.run(['node', '-e', node_code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_single_pdf_skips_oversized_photo_instead_of_decoding_it(tmp_path, monkeypatch):
    import backend.warranty_single_export as single_export

    photo_file = tmp_path / 'oversized.png'
    PilImage.new('RGB', (8000, 8000), color=(40, 120, 200)).save(photo_file)
    assert photo_file.stat().st_size < 300_000

    qr = build_qr_png('https://example.com/index.html?warranty=1')
    with_photo = build_single_pdf(WARRANTY, [], [], qr, 'active', str(photo_file))
    assert with_photo[:5] == b'%PDF-'
    # Only the QR code image is embedded; the oversized photo is skipped.
    assert with_photo.count(b'/Subtype /Image') == 1

    # A normal photo under the cap is still embedded alongside the QR code.
    normal_file = tmp_path / 'normal.jpg'
    PilImage.new('RGB', (400, 300), color=(40, 120, 200)).save(normal_file)
    normal_pdf = build_single_pdf(WARRANTY, [], [], qr, 'active', str(normal_file))
    assert normal_pdf.count(b'/Subtype /Image') == 2

    # Boundary: exactly at a lowered cap embeds, one pixel over skips.
    monkeypatch.setattr(single_export, '_MAX_PHOTO_PIXELS', 120_000)
    at_cap = build_single_pdf(WARRANTY, [], [], qr, 'active', str(normal_file))
    assert at_cap.count(b'/Subtype /Image') == 2
    monkeypatch.setattr(single_export, '_MAX_PHOTO_PIXELS', 119_999)
    over_cap = build_single_pdf(WARRANTY, [], [], qr, 'active', str(normal_file))
    assert over_cap.count(b'/Subtype /Image') == 1


def test_single_pdf_rejects_disguised_ico_oversized_webp_and_non_jpeg_cap(tmp_path, monkeypatch):
    import struct
    from PIL import IcoImagePlugin, WebPImagePlugin
    import backend.warranty_single_export as single_export

    qr = build_qr_png('https://example.com/index.html?warranty=1')

    # Disguised ICO renamed to .png must be skipped without invoking IcoImageFile._open().
    png_buf = io.BytesIO()
    PilImage.new('RGB', (32, 32), color=(40, 120, 200)).save(png_buf, format='PNG')
    png_bytes = png_buf.getvalue()
    ico_file = tmp_path / 'disguised.png'
    ico_file.write_bytes(
        struct.pack('<HHH', 0, 1, 1)
        + struct.pack('<BBBBHHII', 32, 32, 0, 0, 1, 32, len(png_bytes), 22)
        + png_bytes
    )
    monkeypatch.setattr(
        IcoImagePlugin.IcoImageFile, '_open',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('ICO decoder must not run')),
    )
    ico_pdf = build_single_pdf(WARRANTY, [], [], qr, 'active', str(ico_file))
    assert ico_pdf[:5] == b'%PDF-'
    assert ico_pdf.count(b'/Subtype /Image') == 1

    # 30-byte VP8X WebP header claiming 13000x13000 must fail before WebPAnimDecoder runs.
    w_minus_1 = (13000 - 1).to_bytes(3, 'little')
    h_minus_1 = (13000 - 1).to_bytes(3, 'little')
    webp_bomb = tmp_path / 'bomb.webp'
    webp_bomb.write_bytes(
        b'RIFF' + struct.pack('<I', 22) + b'WEBPVP8X' + struct.pack('<I', 10)
        + b'\x00\x00\x00\x00' + w_minus_1 + h_minus_1
    )
    monkeypatch.setattr(
        WebPImagePlugin._webp, 'WebPAnimDecoder',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('WebPAnimDecoder must not run')),
    )
    webp_pdf = build_single_pdf(WARRANTY, [], [], qr, 'active', str(webp_bomb))
    assert webp_pdf[:5] == b'%PDF-'
    assert webp_pdf.count(b'/Subtype /Image') == 1

    # Non-JPEG cap is enforced separately from the JPEG cap.
    monkeypatch.setattr(single_export, '_MAX_PHOTO_PIXELS', 120_000)
    monkeypatch.setattr(single_export, '_MAX_NON_JPEG_PHOTO_PIXELS', 50_000)
    jpg_file = tmp_path / 'ok.jpg'
    png_file = tmp_path / 'too_big.png'
    PilImage.new('RGB', (400, 300), color=(40, 120, 200)).save(jpg_file, format='JPEG')
    PilImage.new('RGB', (400, 300), color=(40, 120, 200)).save(png_file, format='PNG')
    assert build_single_pdf(WARRANTY, [], [], qr, 'active', str(jpg_file)).count(b'/Subtype /Image') == 2
    assert build_single_pdf(WARRANTY, [], [], qr, 'active', str(png_file)).count(b'/Subtype /Image') == 1

    # Large EXIF-rotated JPEG (>1200 px) drafts, downscales, transposes, and embeds cleanly.
    monkeypatch.setattr(single_export, '_MAX_PHOTO_PIXELS', 50_000_000)
    large_jpg = tmp_path / 'large_rotated.jpg'
    im = PilImage.new('RGB', (1600, 2400), color=(40, 120, 200))
    exif = im.getexif()
    exif[274] = 6
    im.save(large_jpg, format='JPEG', exif=exif)
    rotated_pdf = build_single_pdf(WARRANTY, [], [], qr, 'active', str(large_jpg))
    assert rotated_pdf.count(b'/Subtype /Image') == 2

