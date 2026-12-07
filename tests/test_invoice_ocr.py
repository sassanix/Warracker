"""Tests for invoice OCR text parsing (scan-to-prefill)."""

from backend.invoice_ocr import parse_invoice_text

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


def test_iso_date_and_model_and_serial():
    text = """\
Amazon
Order date: 2026-01-20
Bosch Dishwasher SMS6ZCI00E  $899.00
Model: SMS6ZCI00E
Serial: BSH-SMS62Z-004210
Total: $899.00
"""
    result = parse_invoice_text(text)
    assert result['fields']['purchase_date'] == '2026-01-20'
    assert result['fields']['model_number'] == 'SMS6ZCI00E'
    assert result['fields']['serial_numbers'] == ['BSH-SMS62Z-004210']


def test_ambiguous_numeric_date_is_flagged():
    result = parse_invoice_text('Shop\n03/04/2026\nWidget $10.00\nTotal $10.00\n')
    assert result['fields']['purchase_date'] == '2026-04-03'
    assert 'date_ambiguous' in result['warnings']


def test_unreadable_text_reports_no_fields():
    result = parse_invoice_text('asdf qwer zxcv\n')
    assert 'no_fields_found' in result['warnings']
    assert result['fields']['product_name'] == ''
