"""Invoice/receipt text parsing for OCR scan-to-prefill.

Pure functions, no Flask/DB imports, so they can be unit tested without
the application stack. The OCR engine itself (Tesseract) is invoked by
the route in warranties_routes.py; this module turns raw OCR text into
warranty fields, line items, and review flags.
"""

import re
from datetime import date

MONTHS = {
    'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
    'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6, 'jul': 7, 'july': 7,
    'aug': 8, 'august': 8, 'sep': 9, 'sept': 9, 'september': 9, 'oct': 10,
    'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12,
}

CURRENCY_SYMBOLS = {
    '$': 'USD', '€': 'EUR', '£': 'GBP', '¥': 'JPY', '₹': 'INR',
    'C$': 'CAD', 'A$': 'AUD', 'R$': 'BRL', '₩': 'KRW', 'CHF': 'CHF',
}

CURRENCY_CODES = frozenset((
    'USD', 'EUR', 'GBP', 'JPY', 'CNY', 'INR', 'KRW', 'CHF', 'CAD', 'AUD',
    'SEK', 'NOK', 'DKK', 'PLN', 'CZK', 'HUF', 'BGN', 'RON', 'HRK', 'RUB',
    'BRL', 'MXN', 'ARS', 'CLP', 'COP', 'PEN', 'VES', 'ZAR', 'EGP', 'NGN',
    'KES', 'GHS', 'MAD', 'TND', 'AED', 'SAR', 'QAR', 'KWD', 'BHD', 'OMR',
    'JOD', 'LBP', 'ILS', 'TRY', 'IRR', 'PKR', 'BDT', 'LKR', 'NPR', 'BTN',
    'MMK', 'THB', 'VND', 'LAK', 'KHR', 'MYR', 'SGD', 'IDR', 'PHP', 'TWD',
    'HKD', 'MOP', 'KPW', 'MNT', 'KZT', 'UZS', 'KGS', 'TMT', 'AFN', 'AMD',
    'AZN', 'GEL', 'MDL', 'UAH', 'BYN', 'RSD', 'MKD', 'ALL', 'BAM', 'ISK',
    'FJD', 'PGK', 'SBD', 'TOP', 'VUV', 'WST', 'XPF', 'NZD',
))

_TOTAL_KEYWORDS = ('total', 'amount due', 'amount payable', 'balance due', 'grand total', 'amount')
_ADDRESS_LIKE = re.compile(r'\d{3,}\s+\w|street|st\.|ave|avenue|road|rd\.|blvd|suite|unit\s+#|p\.o\. box', re.I)
_PHONE_LIKE = re.compile(r'(\+\d[\d\s\-()]{7,})|(\(\d{3}\)\s*\d{3}[- ]\d{4})')
_TAX_LIKE = re.compile(r'(tax|vat|gst|hst|pst|invoice|receipt|order)\s*(no\.?|#|id)?\s*[:#]?\s*[A-Z0-9\-]{3,}', re.I)
_AMOUNT_RE = re.compile(
    r'(C\$|A\$|R\$|CHF|\$|€|£|¥|₹|₩)?\s*(\d{1,3}(?:[,\s]\d{3})*|\d+)\.(\d{2})\s*(USD|EUR|GBP|JPY|CAD|AUD|BRL|CHF|INR|KRW)?',
)
_DATE_PATTERNS = (
    re.compile(r'\b(\d{4})-(\d{1,2})-(\d{1,2})\b'),
    re.compile(r'\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})\b'),
    re.compile(r'\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b'),
    re.compile(r'\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b'),
)


def _clean_lines(text):
    lines = []
    for raw in (text or '').splitlines():
        line = re.sub(r'\s+', ' ', raw).strip()
        if line:
            lines.append(line)
    return lines


def _parse_date_match(match, pattern_index):
    try:
        if pattern_index == 0:
            year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
            return date(year, month, day), False
        if pattern_index == 1:
            first, second, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
            ambiguous = first <= 12 and second <= 12
            # Default to day-first; the caller flags ambiguity for review.
            return date(year, second, first), ambiguous
        if pattern_index == 2:
            day, month_name, year = int(match.group(1)), match.group(2).lower(), int(match.group(3))
            return date(year, MONTHS[month_name], day), False
        month_name, day, year = match.group(1).lower(), int(match.group(2)), int(match.group(3))
        return date(year, MONTHS[month_name], day), False
    except (ValueError, KeyError):
        return None, False


def find_dates(text):
    """Return (best_iso_date, ambiguous_flag, all_iso_dates)."""
    today = date.today()
    candidates = []
    for index, pattern in enumerate(_DATE_PATTERNS):
        for match in pattern.finditer(text or ''):
            parsed, ambiguous = _parse_date_match(match, index)
            if parsed and date(today.year - 20, 1, 1) <= parsed <= today:
                candidates.append((parsed, ambiguous))
    if not candidates:
        return None, False, []
    candidates.sort(key=lambda item: item[0], reverse=True)
    best, ambiguous = candidates[0]
    return best.isoformat(), ambiguous, sorted({item[0].isoformat() for item in candidates})


def _amount_value(match):
    whole = match.group(2).replace(',', '').replace(' ', '')
    try:
        return float(f'{whole}.{match.group(3)}')
    except ValueError:
        return None


def _currency_for(match):
    symbol = (match.group(1) or '').strip()
    code = (match.group(4) or '').strip().upper()
    if code in CURRENCY_CODES:
        return code
    return CURRENCY_SYMBOLS.get(symbol, '')


_NON_ITEM_KEYWORDS = ('tax', 'shipping', 'delivery', 'discount', 'tip', 'gratuity', 'change', 'cash', 'card', 'payment')

def find_line_items(lines):
    """Lines ending in a price are treated as receipt line items."""
    items = []
    for line in lines:
        lower = line.lower()
        if any(keyword in lower for keyword in _TOTAL_KEYWORDS):
            continue
        if any(keyword in lower for keyword in _NON_ITEM_KEYWORDS):
            continue
        match = _AMOUNT_RE.search(line)
        if not match:
            continue
        description = line[:match.start()].strip(' -:·•')
        if len(description) < 3 or len(description) > 120:
            continue
        value = _amount_value(match)
        if value is None or value <= 0:
            continue
        items.append({
            'description': description,
            'price': round(value, 2),
            'currency': _currency_for(match),
        })
    return items


def find_total(lines):
    """Best total amount: a total-keyword line first, else the largest amount."""
    total_lines = []
    all_amounts = []
    for line in lines:
        for match in _AMOUNT_RE.finditer(line):
            value = _amount_value(match)
            if value is None or value <= 0:
                continue
            currency = _currency_for(match)
            all_amounts.append((value, currency))
            if any(keyword in line.lower() for keyword in _TOTAL_KEYWORDS):
                total_lines.append((value, currency))
    if total_lines:
        value, currency = max(total_lines, key=lambda item: item[0])
        return round(value, 2), currency
    if all_amounts:
        value, currency = max(all_amounts, key=lambda item: item[0])
        return round(value, 2), currency
    return None, ''


def find_vendor(lines):
    """Store name: the first line that is not an address, phone, or tax id."""
    for line in lines[:6]:
        if _ADDRESS_LIKE.search(line) or _PHONE_LIKE.search(line):
            continue
        if _TAX_LIKE.search(line) and len(line) < 40:
            continue
        if _AMOUNT_RE.search(line) and len(line) < 30:
            continue
        return line
    return ''


def _find_labelled(text, labels):
    pattern = re.compile(
        r'(?:' + '|'.join(labels) + r')\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9\-_/]{3,40})',
        re.I,
    )
    match = pattern.search(text or '')
    return match.group(1) if match else ''


def parse_invoice_text(text):
    """Parse OCR text into warranty fields, line items, and warnings."""
    lines = _clean_lines(text)
    warnings = []
    purchase_date, ambiguous_date, _all_dates = find_dates(text)
    if ambiguous_date:
        warnings.append('date_ambiguous')
    line_items = find_line_items(lines)
    total_price, total_currency = find_total(lines)
    vendor = find_vendor(lines)
    model_number = _find_labelled(text, [r'model(?:\s+no\.?|\s+number|\s+#)?', r'part(?:\s+no\.?|\s+number)?'])
    serial_number = _find_labelled(text, [r'serial(?:\s+no\.?|\s+number)?', r's\/n', r'\bSN\b'])
    if line_items:
        picked = max(line_items, key=lambda item: item['price'])
        product_name = picked['description']
        purchase_price = picked['price']
        currency = picked['currency'] or total_currency
    else:
        product_name = ''
        purchase_price = total_price
        currency = total_currency
        if not line_items:
            warnings.append('no_line_items')
    fields = {
        'product_name': product_name,
        'vendor': vendor,
        'purchase_date': purchase_date or '',
        'purchase_price': purchase_price,
        'currency': currency,
        'model_number': model_number,
        'serial_numbers': [serial_number] if serial_number else [],
    }
    confidence = {
        'product_name': 'high' if line_items else 'low',
        'vendor': 'high' if vendor else 'low',
        'purchase_date': 'medium' if ambiguous_date else ('high' if purchase_date else 'low'),
        'purchase_price': 'high' if purchase_price is not None else 'low',
        'currency': 'high' if currency else 'low',
        'model_number': 'high' if model_number else 'low',
        'serial_numbers': 'high' if serial_number else 'low',
    }
    if not any((product_name, purchase_date, purchase_price is not None)):
        warnings.append('no_fields_found')
    return {
        'fields': fields,
        'line_items': line_items,
        'confidence': confidence,
        'warnings': warnings,
        'text': text or '',
    }
