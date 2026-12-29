"""Tests for invoice OCR text parsing and API endpoints (scan-to-prefill)."""

import io
import shutil
import subprocess

from PIL import Image, ImageDraw
import pytest

from backend.invoice_ocr import parse_invoice_text
import backend.warranties_routes as warranties_routes

RECEIPT = """\
Best Buy
123 Main Street
Toronto, ON
Date: 15 Mar 2026
Invoice # BB-88412

Samsung 65in QLED TV  $1,499.00
HDMI Cable 2m  $19.99

Subtotal  $1,518.99
Tax  $197.47
Total  $1,716.46
"""


def test_receipt_parses_vendor_date_and_line_items():
    result = parse_invoice_text(RECEIPT)
    assert result['fields']['vendor'] == 'Best Buy'
    assert result['fields']['purchase_date'] == '2026-03-15'
    assert len(result['line_items']) == 2
    assert result['line_items'][0]['description'] == 'Samsung 65in QLED TV'
    assert result['line_items'][0]['price'] == 1499.00


def test_picked_item_is_the_most_expensive_line():
    result = parse_invoice_text(RECEIPT)
    assert result['fields']['product_name'] == 'Samsung 65in QLED TV'
    assert result['fields']['purchase_price'] == 1499.00
    assert result['fields']['currency'] == 'USD'


def test_iso_date_and_model_and_multiple_serials():
    text = """\
INVOICE
Amazon
Order date: 2026-01-20
Due date: 2026-02-20
Model Name: Dishwasher Series
Bosch Dishwasher SMS6ZCI00E  $899.00
Model: SMS6ZCI00E
Serial: BSH-SMS62Z-004210
S/N: BSH-EXTRA-998811
Total: $899.00
"""
    result = parse_invoice_text(text)
    assert result['fields']['vendor'] == 'Amazon'  # Skipped generic "INVOICE" header
    assert result['fields']['purchase_date'] == '2026-01-20'  # Preferred Order date over Due date
    assert result['fields']['model_number'] == 'SMS6ZCI00E'  # Did not falsely capture "Name"
    assert result['fields']['serial_numbers'] == ['BSH-SMS62Z-004210', 'BSH-EXTRA-998811']


def test_numeric_dates_handle_us_mmddyyyy_dmy_and_same_day_month():
    # US MM/DD/YYYY with day > 12 must NOT be dropped
    us_res = parse_invoice_text('Target\n03/25/2026\nAir Fryer $89.99\nTotal $89.99\n')
    assert us_res['fields']['purchase_date'] == '2026-03-25'
    assert 'date_ambiguous' not in us_res['warnings']

    # Unambiguous DD/MM/YYYY with day > 12
    eu_res = parse_invoice_text('MediaMarkt\n25/03/2026\nToaster 49,99 €\nTotal 49,99 €\n')
    assert eu_res['fields']['purchase_date'] == '2026-03-25'
    assert 'date_ambiguous' not in eu_res['warnings']

    # Same day and month is unambiguous
    same_res = parse_invoice_text('Shop\n04/04/2026\nLamp $20.00\nTotal $20.00\n')
    assert same_res['fields']['purchase_date'] == '2026-04-04'
    assert 'date_ambiguous' not in same_res['warnings']

    # Distinct day & month <= 12 is flagged ambiguous
    ambig_res = parse_invoice_text('Shop\n03/04/2026\nWidget $10.00\nTotal $10.00\n')
    assert ambig_res['fields']['purchase_date'] == '2026-04-03'
    assert 'date_ambiguous' in ambig_res['warnings']


def test_european_comma_prices_card_products_multi_price_lines_and_discounts():
    text = """\
TAX INVOICE
Saturn Electronics
Date: 18 Jan 2026
NVIDIA Graphics Card RTX 4070  €1.499,00
2 x SanDisk MicroSD Card 128GB  €19,99  €39,98
Subtotal  €1.538,98
Discount  -€100,00
Total  €1.438,98
"""
    result = parse_invoice_text(text)
    assert result['fields']['vendor'] == 'Saturn Electronics'
    assert len(result['line_items']) == 2
    assert result['line_items'][0] == {
        'description': 'NVIDIA Graphics Card RTX 4070',
        'price': 1499.00,
        'currency': 'EUR',
    }
    assert result['line_items'][1] == {
        'description': 'SanDisk MicroSD Card 128GB',
        'price': 39.98,
        'currency': 'EUR',
    }

    # When no line items exist and a discount makes Total < Subtotal, Total wins over Subtotal
    discounted_only = 'Shop\nSubtotal  $200.00\nDiscount  $40.00\nTotal  $160.00\n'
    res_total = parse_invoice_text(discounted_only)
    assert res_total['fields']['purchase_price'] == 160.00
    assert res_total['fields']['currency'] == 'USD'


def test_invoice_layout_product_on_own_line_and_labelled_price():
    text = """\
CANADIAN TIRE
Halifax, Nova Scotia
Date: 2026-11-28
Invoice #: CT-884120
DeWalt 20V MAX Cordless Drill
Model: DCD771C2
Serial: DW88412077
Price: $179.99 CAD
HST (15%): $27.00
Total: $206.99 CAD
"""
    result = parse_invoice_text(text)
    assert result['line_items'] == []
    assert result['fields']['product_name'] == 'DeWalt 20V MAX Cordless Drill'
    assert result['confidence']['product_name'] == 'medium'
    # Labelled item price wins over the tax-inclusive grand total.
    assert result['fields']['purchase_price'] == 179.99
    assert result['fields']['currency'] == 'CAD'


def test_invoice_layout_subtotal_is_item_price_without_labelled_price():
    text = """\
BEST BUY
03/15/2026
Samsung 65in QLED TV
Model QN65Q80C
Serial 0A3B7KXW2214
Subtotal $1,499.00
Tax $120.00
TOTAL $1,619.00 USD
"""
    result = parse_invoice_text(text)
    assert result['fields']['product_name'] == 'Samsung 65in QLED TV'
    assert result['fields']['purchase_price'] == 1499.00
    assert result['fields']['currency'] == 'USD'


def test_explicit_total_currency_overrides_bare_dollar_items():
    text = """\
COSTCO WHOLESALE
2026-12-10
LG C4 55 OLED TV  $1,297.99
Kirkland AA Batteries  $19.99
Subtotal $1,317.98
HST $197.70
Total $1,515.68 CAD
"""
    result = parse_invoice_text(text)
    assert result['fields']['currency'] == 'CAD'
    assert [item['currency'] for item in result['line_items']] == ['CAD', 'CAD']


def test_cost_or_price_brand_prefixes_are_not_misread_as_labelled_prices():
    # Line items starting with "Costco" / "Costway" / "PriceSmart" must stay line items.
    receipt = """\
COSTCO WHOLESALE
2026-12-10
Costco Kirkland AA Batteries  $19.99
Subtotal $19.99
Total $22.59 CAD
"""
    res = parse_invoice_text(receipt)
    assert len(res['line_items']) == 1
    assert res['line_items'][0]['description'] == 'Costco Kirkland AA Batteries'
    assert res['fields']['product_name'] == 'Costco Kirkland AA Batteries'
    assert res['fields']['purchase_price'] == 19.99
    assert res['fields']['currency'] == 'CAD'

    # Standalone product line starting with "Costway" (and containing 8000 BTU)
    # or containing "ave" (Microwave) must not be rejected as price/address lines.
    invoice = """\
COSTWAY
2026-12-01
Costway 8000 BTU Portable AC
Price: $299.00 USD
Total: $325.00 USD
"""
    res_inv = parse_invoice_text(invoice)
    assert res_inv['fields']['product_name'] == 'Costway 8000 BTU Portable AC'
    assert res_inv['fields']['purchase_price'] == 299.00
    assert res_inv['fields']['currency'] == 'USD'

    microwave = """\
HOME DEPOT
123 Main Street
2026-12-01
Panasonic 1200W Microwave Oven
Price: $189.00 CAD
Total: $217.35 CAD
"""
    res_mw = parse_invoice_text(microwave)
    assert res_mw['fields']['vendor'] == 'HOME DEPOT'
    assert res_mw['fields']['product_name'] == 'Panasonic 1200W Microwave Oven'
    assert res_mw['fields']['purchase_price'] == 189.00
    assert res_mw['fields']['currency'] == 'CAD'


def test_footer_policy_metadata_and_amount_paid_edge_cases():
    # Long return policy / thank-you footer must not outscore the actual product line,
    # and "Amount Paid" (tax-inclusive grand total) must not override "Subtotal".
    text = """\
BEST BUY
Toronto, ON M5V 2T6
www.bestbuy.ca
03/15/2026
Purchase #: 884120
Samsung 65in QLED TV
Model QN65Q80C
Cost of delivery: $15.00
Subtotal: $1,499.00
Tax: $120.00
Amount Paid: $1,619.00 USD
Thank you for shopping at Best Buy! Returns accepted within 30 days with receipt.
"""
    res = parse_invoice_text(text)
    assert res['fields']['product_name'] == 'Samsung 65in QLED TV'
    assert res['fields']['purchase_price'] == 1499.00
    assert res['fields']['currency'] == 'USD'

    # Lowercase "try" on a total line must not be misread as Turkish Lira (TRY).
    try_text = """\
SHOP
2026-12-01
Widget Pro  $50.00
Total (try online pay): $50.00
"""
    res_try = parse_invoice_text(try_text)
    assert res_try['fields']['currency'] == 'USD'
    assert res_try['line_items'][0]['currency'] == 'USD'

    # Explicit currency on a labelled price wins when total has no currency code.
    eur_price = """\
TECH STORE
2026-12-01
Bosch Cordless Jigsaw
Price: €149,00
Total: 177,31
"""
    res_eur = parse_invoice_text(eur_price)
    assert res_eur['fields']['product_name'] == 'Bosch Cordless Jigsaw'
    assert res_eur['fields']['purchase_price'] == 149.00
    assert res_eur['fields']['currency'] == 'EUR'


def test_swiss_apostrophe_thousands_separator_in_amounts():
    swiss = """\
Interdiscount
Bahnhofstrasse 1
4500 Solothurn
Samsung TV 55 Zoll 1'299.00
Total CHF 1'299.00
Kaufdatum 24.10.2026
"""
    result = parse_invoice_text(swiss)
    assert result['fields']['product_name'] == 'Samsung TV 55 Zoll'
    assert result['fields']['purchase_price'] == 1299.00
    assert result['confidence']['purchase_price'] == 'high'
    assert result['fields']['purchase_date'] == '2026-10-24'

    typographic = swiss.replace("1'299.00", "1\u2019299.00")
    res_typo = parse_invoice_text(typographic)
    assert res_typo['fields']['purchase_price'] == 1299.00
    assert res_typo['line_items'][0]['price'] == 1299.00


def test_german_invoice_dates_and_summary_lines():
    text = """\
Digitec Galaxus AG
Pfingstweidstrasse 60b
8005 Zürich
Rechnung
Rechnungsdatum: 05.11.2026
Zahlbar bis 05.12.2026
1 Bosch Akkuschrauber GSR 18V 249.00
Zwischensumme 249.00
MwSt 8.1% 18.66
Gesamtbetrag CHF 249.00
"""
    result = parse_invoice_text(text)
    assert result['fields']['purchase_date'] == '2026-11-05'
    assert result['fields']['purchase_price'] == 249.00
    descriptions = [item['description'] for item in result['line_items']]
    assert descriptions == ['1 Bosch Akkuschrauber GSR 18V']
    assert all(
        word not in ' '.join(descriptions).lower()
        for word in ('zwischensumme', 'mwst', 'gesamtbetrag')
    )


def test_unreadable_text_reports_no_fields():
    result = parse_invoice_text('asdf qwer zxcv\n')
    assert 'no_fields_found' in result['warnings']
    assert result['fields']['product_name'] == ''


def test_ocr_api_status_validation_error_handling_and_non_ascii_pdf(
    client, admin_user, user_factory, monkeypatch
):
    user = user_factory()
    headers = user['headers']

    # Auth required
    assert client.get('/api/warranties/ocr/status').status_code == 401
    assert client.post('/api/warranties/ocr/invoice').status_code == 401

    # Status endpoint reflects tesseract/pdftoppm presence and bounded language config
    import pytesseract
    monkeypatch.delenv('OCR_LANGUAGES', raising=False)
    monkeypatch.setattr(pytesseract, 'get_languages', lambda config='': ['osd', 'deu', 'eng'])
    monkeypatch.setattr(warranties_routes.shutil, 'which', lambda name: '/usr/bin/' + name)
    status_ok = client.get('/api/warranties/ocr/status', headers=headers)
    assert status_ok.status_code == 200
    assert status_ok.get_json() == {
        'available': True,
        'pdf_supported': True,
        'languages': ['eng'],
        'installed_languages': ['deu', 'eng'],
        'max_pdf_pages': warranties_routes._OCR_MAX_PDF_PAGES,
    }

    # Missing file, empty file, disallowed archive (.zip), corrupt PNG -> 400 (never 500)
    assert client.post('/api/warranties/ocr/invoice', headers=headers).status_code == 400
    assert client.post(
        '/api/warranties/ocr/invoice',
        headers=headers,
        data={'invoice': (io.BytesIO(b''), 'empty.png')},
        content_type='multipart/form-data',
    ).status_code == 400
    assert client.post(
        '/api/warranties/ocr/invoice',
        headers=headers,
        data={'invoice': (io.BytesIO(b'PK\x03\x04fake'), 'archive.zip')},
        content_type='multipart/form-data',
    ).status_code == 400
    bad_img = client.post(
        '/api/warranties/ocr/invoice',
        headers=headers,
        data={'invoice': (io.BytesIO(b'not-a-real-png'), 'broken.png')},
        content_type='multipart/form-data',
    )
    assert bad_img.status_code == 400, bad_img.get_data(as_text=True)

    # Non-ASCII PDF filename (請求書.pdf) must still route through pdftoppm (not PIL!)
    captured_cmds = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        # Create expected page.png output next to source
        out_png = cmd[-1] + '.png'
        Image.new('RGB', (400, 200), color='white').save(out_png, format='PNG')
        return subprocess.CompletedProcess(cmd, 0, b'', b'')

    monkeypatch.setattr(warranties_routes.subprocess, 'run', fake_run)
    monkeypatch.setattr(warranties_routes, '_ocr_image_to_text', lambda path: RECEIPT)

    pdf_resp = client.post(
        '/api/warranties/ocr/invoice',
        headers=headers,
        data={'invoice': (io.BytesIO(b'%PDF-1.4\nfake'), '請求書.pdf')},
        content_type='multipart/form-data',
    )
    assert pdf_resp.status_code == 200, pdf_resp.get_data(as_text=True)
    assert len(captured_cmds) == 1
    assert captured_cmds[0][0] == 'pdftoppm'
    assert '-scale-to' in captured_cmds[0]
    assert '-l' in captured_cmds[0]
    assert captured_cmds[0][-2].endswith('input.pdf')
    assert pdf_resp.get_json()['fields']['vendor'] == 'Best Buy'

    # Missing tesseract -> 503 and status available=False
    monkeypatch.setattr(warranties_routes.shutil, 'which', lambda name: None)
    assert client.get('/api/warranties/ocr/status', headers=headers).get_json() == {
        'available': False,
        'pdf_supported': False,
        'languages': [],
        'installed_languages': [],
        'max_pdf_pages': warranties_routes._OCR_MAX_PDF_PAGES,
    }
    assert client.post(
        '/api/warranties/ocr/invoice',
        headers=headers,
        data={'invoice': (io.BytesIO(b'x'), 'scan.png')},
        content_type='multipart/form-data',
    ).status_code == 503


@pytest.mark.skipif(shutil.which('tesseract') is None, reason='tesseract binary not installed')
def test_ocr_api_end_to_end_with_real_tesseract_and_exif_rotation(client, admin_user, user_factory):
    user = user_factory()

    # Render a crisp synthetic receipt image, rotate it 90 degrees CCW, and mark EXIF Orientation=6
    # (90 deg CW) so exif_transpose restores it upright for Tesseract.
    img = Image.new('RGB', (900, 420), color='white')
    draw = ImageDraw.Draw(img)
    lines = [
        'ACME ELECTRONICS',
        'Date: 2026-02-14',
        'Sony WH1000XM5 Headphones   $349.99',
        'Total   $349.99',
    ]
    y = 30
    for line in lines:
        draw.text((30, y), line, fill='black')
        y += 60

    rotated = img.rotate(90, expand=True)
    exif = rotated.getexif()
    exif[274] = 6  # Rotate 90 CW to restore upright
    buf = io.BytesIO()
    rotated.save(buf, format='JPEG', quality=95, exif=exif)
    buf.seek(0)

    resp = client.post(
        '/api/warranties/ocr/invoice',
        headers=user['headers'],
        data={'invoice': (buf, 'camera_receipt.jpg')},
        content_type='multipart/form-data',
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert '349.99' in body['text'] or body['fields']['purchase_price'] == 349.99
    assert body['fields']['purchase_date'] == '2026-02-14'


def test_resolve_ocr_languages_precedence_and_sanitization(monkeypatch):
    import pytesseract
    from backend import warranties_routes

    monkeypatch.setattr(
        pytesseract,
        'get_languages',
        lambda config='': ['osd', 'eng', 'deu', 'fra', 'spa', 'ita', 'pol', 'chi_sim'],
    )
    monkeypatch.setenv('OCR_LANGUAGES', 'eng+deu')
    assert warranties_routes._resolve_ocr_languages('fra, spa') == 'fra+spa'
    assert warranties_routes._resolve_ocr_languages('chi_sim+eng') == 'chi_sim+eng'
    assert warranties_routes._resolve_ocr_languages('eng;rm -rf /') == 'eng+deu'
    assert warranties_routes._resolve_ocr_languages('--psm 3') == 'eng+deu'
    assert warranties_routes._resolve_ocr_languages('eng+deu+fra+spa+ita+pol') == 'eng+deu+fra+spa'
    assert warranties_routes._resolve_ocr_languages('eng+zzx') == 'eng'
    assert warranties_routes._resolve_ocr_languages('zzx') == 'eng+deu'
    assert warranties_routes._resolve_ocr_languages() == 'eng+deu'

    # Unset OCR_LANGUAGES must default to 'eng' rather than loading all installed packs at once
    monkeypatch.delenv('OCR_LANGUAGES', raising=False)
    assert warranties_routes._resolve_ocr_languages() == 'eng'

    # Fallback to first sorted installed pack if eng is absent
    monkeypatch.setattr(pytesseract, 'get_languages', lambda config='': ['osd', 'fra', 'deu'])
    assert warranties_routes._resolve_ocr_languages() == 'deu'

    # Fallback cleanly if get_languages fails
    def raise_err(config=''):
        raise RuntimeError('probe failed')

    monkeypatch.setattr(pytesseract, 'get_languages', raise_err)
    assert warranties_routes._resolve_ocr_languages() == 'eng'
    assert warranties_routes._resolve_ocr_languages('fra+spa') == 'fra+spa'


def test_ocr_invoice_multi_page_pdf_and_lang_param(monkeypatch):
    from pathlib import Path
    import pytesseract
    from flask import Flask
    from backend import warranties_routes

    app = Flask(__name__)
    captured_langs = []

    monkeypatch.setattr(warranties_routes.shutil, 'which', lambda cmd: f'/usr/bin/{cmd}')
    monkeypatch.setattr(pytesseract, 'get_languages', lambda config='': ['osd', 'eng', 'fra'])

    def fake_run(cmd, capture_output=True, timeout=60, check=False):
        out_prefix = cmd[-1]
        Path(f'{out_prefix}-1.png').write_bytes(b'png1')
        Path(f'{out_prefix}-2.png').write_bytes(b'png2')
        class Result:
            returncode = 0
        return Result()

    monkeypatch.setattr(warranties_routes.subprocess, 'run', fake_run)

    def fake_ocr(image_path, lang=None):
        captured_langs.append(lang)
        if image_path.endswith('-1.png'):
            return 'BEST BUY\n2026-03-15'
        return 'LG OLED TV  $1,299.00\nTotal $1,299.00 USD'

    monkeypatch.setattr(warranties_routes, '_ocr_image_to_text', fake_ocr)

    with app.test_request_context(
        '/api/warranties/ocr/invoice',
        method='POST',
        data={'invoice': (io.BytesIO(b'%PDF-1.4\nfake'), 'multi.pdf'), 'lang': 'eng+fra'},
        content_type='multipart/form-data',
    ):
        from flask import request
        request.user = {'id': 999999}
        resp, status = warranties_routes.ocr_invoice.__wrapped__()
        assert status == 200
        body = resp.get_json()
        assert body['pages_scanned'] == 2
        assert captured_langs == ['eng+fra', 'eng+fra']
        assert body['fields']['vendor'] == 'BEST BUY'
        assert body['fields']['purchase_price'] == 1299.0


def test_ocr_invoice_pdf_numeric_page_order_and_shared_deadline(monkeypatch):
    from pathlib import Path
    import pytesseract
    from flask import Flask
    from backend import warranties_routes

    ordered = sorted(
        ['/tmp/page-10.png', '/tmp/page-2.png', '/tmp/page-1.png'],
        key=warranties_routes._pdf_page_sort_key,
    )
    assert ordered == ['/tmp/page-1.png', '/tmp/page-2.png', '/tmp/page-10.png']

    app = Flask(__name__)
    monkeypatch.setattr(warranties_routes.shutil, 'which', lambda cmd: f'/usr/bin/{cmd}')
    monkeypatch.setattr(pytesseract, 'get_languages', lambda config='': ['osd', 'eng'])

    clock = {'now': 100.0}
    monkeypatch.setattr(warranties_routes.time, 'monotonic', lambda: clock['now'])

    def fake_run(cmd, capture_output=True, timeout=60, check=False):
        out_prefix = cmd[-1]
        Path(f'{out_prefix}-1.png').write_bytes(b'png1')
        Path(f'{out_prefix}-2.png').write_bytes(b'png2')
        clock['now'] += 50.0  # 50s elapsed -> 40s remaining for page 1
        class Result:
            returncode = 0
        return Result()

    monkeypatch.setattr(warranties_routes.subprocess, 'run', fake_run)

    seen = []

    def fake_ocr(image_path, lang=None, timeout=60):
        seen.append((Path(image_path).name, lang, timeout))
        clock['now'] += 45.0  # 95s elapsed -> past 90s shared deadline before page 2
        return 'PAGE 1'

    monkeypatch.setattr(warranties_routes, '_ocr_image_to_text', fake_ocr)

    with app.test_request_context(
        '/api/warranties/ocr/invoice',
        method='POST',
        data={'invoice': (io.BytesIO(b'%PDF-1.4\nfake'), 'slow.pdf')},
        content_type='multipart/form-data',
    ):
        from flask import request
        request.user = {'id': 999998}
        resp, status = warranties_routes.ocr_invoice.__wrapped__()
        assert status == 504
        assert resp.get_json() == {'error': 'ocr_timeout'}
        assert seen == [('page-1.png', 'eng', 40)]


def test_ocr_rejects_oversized_dimensions_from_header_before_decode(tmp_path, monkeypatch):
    import pytesseract

    monkeypatch.setattr(warranties_routes, '_resolve_ocr_languages', lambda lang=None: 'eng')
    monkeypatch.setattr(
        pytesseract, 'image_to_string',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('must not decode or OCR')),
    )

    # Solid-color PNGs compress to a few kB regardless of dimensions, which
    # is exactly the decompression-bomb shape from GHSA-cch8-fx37-qrr3.
    oversized = tmp_path / 'oversized.png'
    Image.new('L', (8000, 8000), color=255).save(oversized)
    assert oversized.stat().st_size < 200_000
    assert 8000 * 8000 > warranties_routes._OCR_MAX_PIXELS
    with pytest.raises(warranties_routes._OcrInvalidImageError):
        warranties_routes._ocr_image_to_text(str(oversized))

    # A single absurd side is rejected even under the total pixel cap.
    wide = tmp_path / 'wide.png'
    Image.new('L', (warranties_routes._OCR_MAX_SIDE_PIXELS + 1, 10), color=255).save(wide)
    with pytest.raises(warranties_routes._OcrInvalidImageError):
        warranties_routes._ocr_image_to_text(str(wide))


def test_ocr_accepts_image_at_pixel_cap_and_downscales_before_ocr(tmp_path, monkeypatch):
    import pytesseract

    monkeypatch.setattr(warranties_routes, '_resolve_ocr_languages', lambda lang=None: 'eng')
    monkeypatch.setattr(warranties_routes, '_OCR_MAX_PIXELS', 40_000)
    seen_sizes = []
    monkeypatch.setattr(
        pytesseract, 'image_to_string',
        lambda image, **kwargs: seen_sizes.append(image.size) or 'ACME Total $1.00',
    )

    at_cap = tmp_path / 'at_cap.png'
    Image.new('L', (200, 200), color=255).save(at_cap)  # exactly 40,000 pixels
    assert warranties_routes._ocr_image_to_text(str(at_cap)) == 'ACME Total $1.00'

    over_cap = tmp_path / 'over_cap.png'
    Image.new('L', (201, 200), color=255).save(over_cap)
    with pytest.raises(warranties_routes._OcrInvalidImageError):
        warranties_routes._ocr_image_to_text(str(over_cap))

    # Large but allowed images reach Tesseract already bounded to 3200 px.
    monkeypatch.setattr(warranties_routes, '_OCR_MAX_PIXELS', 50_000_000)
    large = tmp_path / 'large.png'
    Image.new('L', (6400, 3200), color=255).save(large)
    warranties_routes._ocr_image_to_text(str(large))
    assert max(seen_sizes[-1]) == warranties_routes._OCR_MAX_DIMENSION


def test_ocr_rejects_disguised_ico_oversized_webp_and_non_jpeg_cap(tmp_path, monkeypatch):
    import struct
    import pytesseract
    from PIL import IcoImagePlugin, WebPImagePlugin

    monkeypatch.setattr(warranties_routes, '_resolve_ocr_languages', lambda lang=None: 'eng')
    monkeypatch.setattr(
        pytesseract, 'image_to_string',
        lambda image, **kwargs: 'ACME Total $1.00',
    )

    # Disguised ICO file (e.g. ICO wrapping an oversized PNG with a .png extension)
    # must be rejected via formats= before IcoImageFile._open() can call self.load().
    png_buf = io.BytesIO()
    Image.new('L', (32, 32), color=255).save(png_buf, format='PNG')
    png_bytes = png_buf.getvalue()
    ico_path = tmp_path / 'disguised.png'
    ico_path.write_bytes(
        struct.pack('<HHH', 0, 1, 1)
        + struct.pack('<BBBBHHII', 32, 32, 0, 0, 1, 32, len(png_bytes), 22)
        + png_bytes
    )
    monkeypatch.setattr(
        IcoImagePlugin.IcoImageFile, '_open',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('ICO decoder must not run')),
    )
    with pytest.raises(warranties_routes._OcrInvalidImageError):
        warranties_routes._ocr_image_to_text(str(ico_path))

    # A 30-byte VP8X WebP header claiming 13000x13000 must fail Pillow's
    # decompression-bomb check before WebPAnimDecoder allocates canvas buffers.
    w_minus_1 = (13000 - 1).to_bytes(3, 'little')
    h_minus_1 = (13000 - 1).to_bytes(3, 'little')
    vp8x_header = b'RIFF' + struct.pack('<I', 22) + b'WEBPVP8X' + struct.pack('<I', 10) + b'\x00\x00\x00\x00' + w_minus_1 + h_minus_1
    webp_bomb = tmp_path / 'bomb.webp'
    webp_bomb.write_bytes(vp8x_header)
    monkeypatch.setattr(
        WebPImagePlugin._webp, 'WebPAnimDecoder',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('WebPAnimDecoder must not run')),
    )
    with pytest.raises(warranties_routes._OcrInvalidImageError):
        warranties_routes._ocr_image_to_text(str(webp_bomb))

    # Non-JPEG formats (PNG/WebP/GIF) use the tighter _OCR_MAX_NON_JPEG_PIXELS
    # cap while JPEG remains allowed up to _OCR_MAX_PIXELS via libjpeg draft().
    monkeypatch.setattr(warranties_routes, '_OCR_MAX_PIXELS', 40_000)
    monkeypatch.setattr(warranties_routes, '_OCR_MAX_NON_JPEG_PIXELS', 20_000)
    mid_jpg = tmp_path / 'mid.jpg'
    mid_png = tmp_path / 'mid.png'
    Image.new('RGB', (150, 150), color='white').save(mid_jpg, format='JPEG')
    Image.new('RGB', (150, 150), color='white').save(mid_png, format='PNG')
    assert warranties_routes._ocr_image_to_text(str(mid_jpg)) == 'ACME Total $1.00'
    with pytest.raises(warranties_routes._OcrInvalidImageError):
        warranties_routes._ocr_image_to_text(str(mid_png))


def test_ocr_downscales_before_exif_transpose_for_large_rotated_images(tmp_path, monkeypatch):
    import pytesseract

    monkeypatch.setattr(warranties_routes, '_resolve_ocr_languages', lambda lang=None: 'eng')
    captured = []

    def capture_image(image, **kwargs):
        captured.append((image.mode, image.size, image.getpixel((5, 5)), image.getpixel((image.width - 5, image.height - 5))))
        return 'OK'

    monkeypatch.setattr(pytesseract, 'image_to_string', capture_image)

    # Upright image is 4000x2000 (> _OCR_MAX_DIMENSION=3200) with a dark block
    # in the top-left corner, saved rotated 90 CCW with EXIF Orientation=6.
    upright = Image.new('RGB', (4000, 2000), color='white')
    for x in range(120):
        for y in range(120):
            upright.putpixel((x, y), (0, 0, 0))
    rotated = upright.rotate(90, expand=True)  # 2000x4000
    exif = rotated.getexif()
    exif[274] = 6

    for ext, fmt in (('jpg', 'JPEG'), ('png', 'PNG')):
        path = tmp_path / f'large_rotated.{ext}'
        rotated.save(path, format=fmt, exif=exif)
        assert warranties_routes._ocr_image_to_text(str(path)) == 'OK'
        mode, size, top_left, bottom_right = captured[-1]
        assert mode == 'L'
        assert size == (warranties_routes._OCR_MAX_DIMENSION, warranties_routes._OCR_MAX_DIMENSION // 2)
        assert top_left < 32
        assert bottom_right > 220


def test_ocr_invoice_endpoint_returns_400_for_oversized_and_disguised_uploads(monkeypatch):
    import struct
    from flask import Flask

    app = Flask(__name__)
    monkeypatch.setattr(warranties_routes.shutil, 'which', lambda cmd: f'/usr/bin/{cmd}')
    monkeypatch.setattr(warranties_routes, '_resolve_ocr_languages', lambda lang=None: 'eng')

    # Oversized PNG (> _OCR_MAX_NON_JPEG_PIXELS) returns HTTP 400 cleanly.
    big_buf = io.BytesIO()
    Image.new('L', (6000, 5000), color=255).save(big_buf, format='PNG')
    big_bytes = big_buf.getvalue()

    with app.test_request_context(
        '/api/warranties/ocr/invoice',
        method='POST',
        data={'invoice': (io.BytesIO(big_bytes), 'huge.png')},
        content_type='multipart/form-data',
    ):
        from flask import request
        request.user = {'id': 999997}
        resp, status = warranties_routes.ocr_invoice.__wrapped__()
        assert status == 400
        assert resp.get_json() == {'error': 'Invalid or unreadable image file'}

    # Disguised ICO uploaded with a .png extension also returns HTTP 400.
    ico_bytes = (
        struct.pack('<HHH', 0, 1, 1)
        + struct.pack('<BBBBHHII', 16, 16, 0, 0, 1, 32, len(big_bytes), 22)
        + big_bytes
    )
    with app.test_request_context(
        '/api/warranties/ocr/invoice',
        method='POST',
        data={'invoice': (io.BytesIO(ico_bytes), 'fake.png')},
        content_type='multipart/form-data',
    ):
        from flask import request
        request.user = {'id': 999996}
        resp, status = warranties_routes.ocr_invoice.__wrapped__()
        assert status == 400
        assert resp.get_json() == {'error': 'Invalid or unreadable image file'}

