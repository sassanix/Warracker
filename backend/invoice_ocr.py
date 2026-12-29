"""Invoice/receipt text parsing for OCR scan-to-prefill.

Pure functions, no Flask/DB imports, so they can be unit tested without
the application stack. The OCR engine itself (Tesseract) is invoked by
the route in warranties_routes.py; this module turns raw OCR text into
warranty fields, line items, and review flags.
"""

from datetime import date, timedelta
import re

MONTHS = {
    'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
    'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6, 'jul': 7, 'july': 7,
    'aug': 8, 'august': 8, 'sep': 9, 'sept': 9, 'september': 9, 'oct': 10,
    'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12,
}

CURRENCY_SYMBOLS = {
    'US$': 'USD', 'CA$': 'CAD', 'AU$': 'AUD', 'NZ$': 'NZD', 'HK$': 'HKD', 'S$': 'SGD',
    'C$': 'CAD', 'A$': 'AUD', 'R$': 'BRL', 'CHF': 'CHF', 'zł': 'PLN',
    '$': 'USD', '€': 'EUR', '£': 'GBP', '¥': 'JPY', '₹': 'INR', '₩': 'KRW',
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

_CURRENCY_SYM_PAT = r'(?:US\$|CA\$|AU\$|NZ\$|HK\$|S\$|C\$|A\$|R\$|CHF|zł|\$|€|£|¥|₹|₩)'
_CURRENCY_CODE_PAT = r'(?:USD|EUR|GBP|JPY|CNY|INR|KRW|CHF|CAD|AUD|SEK|NOK|DKK|PLN|CZK|HUF|BGN|RON|RUB|BRL|MXN|ZAR|AED|SAR|ILS|TRY|SGD|HKD|TWD|NZD|UAH)'

_SUBTOTAL_RE = re.compile(r'\bsub[\s-]*total\b', re.I)
_TOTAL_LINE_RE = re.compile(
    r'\b(?:grand\s+total|total(?:\s+(?:due|payable|amount|paid|usd|eur|gbp|cad|aud))?|amount\s+(?:due|payable)|balance\s+due)\b',
    re.I,
)
_NON_ITEM_LINE_RE = re.compile(
    r'\b(?:sub[\s-]*total|sales\s+tax|tax|vat|gst|hst|pst|shipping|delivery|freight|handling|'
    r'discount|promo|coupon|savings|tip|gratuity|change\s+due|cash(?:\s+tendered)?|'
    r'payment|paid|tendered|credit\s+card|debit\s+card|card\s+ending|visa|mastercard|amex|discover|'
    r'zwischensumme|gesamtbetrag|gesamtsumme|mwst|ust|versand|rabatt)\b',
    re.I,
)
_ADDRESS_LIKE = re.compile(
    r'^\d{3,}\s+[A-Za-z]|'
    r'\b(?:street|avenue|road|boulevard|suite|lane|p\.o\.\s*box)\b|'
    r'\b(?:st|ave|rd|blvd|dr|ln)\.(?=\s|,|$)|'
    r'\b(?:ave|blvd)\b|'
    r'\bunit\s*#',
    re.I,
)
_PHONE_LIKE = re.compile(r'(\+\d[\d\s\-()]{7,})|(\(\d{3}\)\s*\d{3}[- ]\d{4})')
_TAX_LIKE = re.compile(r'(tax|vat|gst|hst|pst|invoice|receipt|order)\s*(no\.?|#|id)?\s*[:#]?\s*[A-Z0-9\-]{3,}', re.I)
_GENERIC_HEADER_RE = re.compile(
    r'^(?:(?:tax|commercial|sales)\s+)?(?:invoice|receipt|order(?:\s+(?:confirmation|summary|details))?|'
    r'billing\s+statement|packing\s+slip|purchase\s+order|statement|bill|page\s+\d+(?:\s+of\s+\d+)?|'
    r'(?:invoice|order|purchase)?\s*date\s*[:#]?.*)$',
    re.I,
)
_PURCHASE_DATE_LINE_RE = re.compile(
    r'\b(?:purchase|order|invoice|receipt|transaction|bill|sale)\s*date\b|'
    r'\b(?:rechnungsdatum|kaufdatum|bestelldatum|belegdatum)\b|'
    r'\bdatum\s*[:#]|\bdate\s*[:#]',
    re.I,
)
_DUE_OR_EXPIRY_DATE_LINE_RE = re.compile(
    r'\b(?:due\s+date|payment\s+due|valid\s+until|expir(?:es|ation|y)|'
    r'zahlbar\s+bis|fällig\s+am|fälligkeitsdatum)\b',
    re.I,
)

# Swiss-style thousands use straight or typographic apostrophe before grouped digits.
_THOUSANDS_SEP_EU = r".\s'\u2019"
_THOUSANDS_SEP_US = r",\s'\u2019"

_AMOUNT_RE = re.compile(
    rf'(?P<pre_sym>{_CURRENCY_SYM_PAT})?\s*'
    rf'(?:(?P<pre_code>\b{_CURRENCY_CODE_PAT})\s+)?'
    rf'(?<![\d.,])(?:'
    rf'(?P<eu_whole>\d{{1,3}}(?:[{_THOUSANDS_SEP_EU}]\d{{3}})+|\d+),(?P<eu_dec>\d{{2}})'
    rf'|'
    rf'(?P<us_whole>\d{{1,3}}(?:[{_THOUSANDS_SEP_US}]\d{{3}})+|\d+)\.(?P<us_dec>\d{{2}})'
    rf')(?![\d.,])'
    rf'(?:\s*(?P<post_code>{_CURRENCY_CODE_PAT})\b|\s*(?P<post_sym>{_CURRENCY_SYM_PAT}))?',
)

_DATE_PATTERNS = (
    re.compile(r'\b(\d{4})-(\d{1,2})-(\d{1,2})\b'),
    re.compile(r'\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})\b'),
    re.compile(r'\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b'),
    re.compile(r'\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b'),
)

_LEADING_QTY_RE = re.compile(r'^(?:\d+\s*[x×]\s+|qty\s*[:#]?\s*\d+\s+)', re.I)
_TRAILING_QTY_RE = re.compile(r'(?:\s+(?:qty\s*[:#]?\s*\d+|\d+\s*[x×@]|x\s*\d+|ea\.?))+$', re.I)
_LABELLED_STOPWORDS = frozenset({
    'name', 'number', 'no', 'description', 'desc', 'type', 'date', 'price',
    'total', 'qty', 'quantity', 'code', 'item', 'id', 'status', 'info', 'details',
})
_LABELLED_PRICE_RE = re.compile(
    r'^(?:unit\s+price|item\s+price|purchase\s+price|sale\s+price|price|cost)\b(?:\s*[:#]\s*|\s+)',
    re.I,
)
_METADATA_LINE_RE = re.compile(
    r'^(?:invoice|receipt|order|purchase|transaction|bill|sale)?\s*'
    r'(?:no\.(?=\s|[:#\d]|$)|no\b|number\b|#|id\b|date\b)|'
    r'^(?:model\b|part\b|mfg\.(?=\s|[:#\d]|$)|mfg\b|serial\b|s/n\b|sn\b)|'
    r'^(?:bill|ship|deliver|sold)\s+to\b|'
    r'^(?:customer|account|phone|email|address|qty|quantity|store|branch|cashier|register|clerk|terminal|sku|upc)\b|'
    r'^item\s*(?:no\.(?=\s|[:#\d]|$)|no\b|#|id\b|code\b)',
    re.I,
)
_GENERIC_DESCRIPTION_RE = re.compile(
    r'^(?:unit\s+price|item\s+price|purchase\s+price|sale\s+price|price|amount(?:\s+paid)?|cost|total|subtotal)$',
    re.I,
)
_URL_OR_EMAIL_RE = re.compile(r'(?:https?://|www\.|[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+)', re.I)
_POSTAL_CODE_RE = re.compile(
    r'(?:,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b|\b[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z]\s+\d[ABCEGHJ-NPRSTV-Z]\d\b)',
)
_FOOTER_OR_POLICY_RE = re.compile(
    r'\b(?:thank\s+you|thanks\s+for|please\s+(?:keep|retain|visit|contact|call)|'
    r'return\s+policy|returns?\s+(?:accepted|within|require|policy)|'
    r'exchange\s+within|refund|all\s+sales\s+final|keep\s+(?:this|your)\s+receipt|'
    r'customer\s+service|store\s+hours|have\s+a\s+(?:great|nice|good)\s+day|'
    r'manufacturer\s+warranty|limited\s+warranty|warranty\s+(?:included|period|terms|valid)|'
    r'questions\?\s*call|visit\s+us\s+at|follow\s+us)\b',
    re.I,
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
            if first > 12 and second <= 12:
                return date(year, second, first), False
            if second > 12 and first <= 12:
                return date(year, first, second), False
            # Both <= 12: default to day-first and flag ambiguity when day != month.
            return date(year, second, first), (first != second)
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
    min_date = date(today.year - 20, 1, 1)
    max_date = today + timedelta(days=1)  # Allow +1 day for users ahead of server UTC

    labelled = []
    unlabelled = []
    due_only = []
    all_parsed = set()

    for line in _clean_lines(text):
        is_due = bool(_DUE_OR_EXPIRY_DATE_LINE_RE.search(line))
        is_labelled = bool(_PURCHASE_DATE_LINE_RE.search(line)) and not is_due
        for index, pattern in enumerate(_DATE_PATTERNS):
            for match in pattern.finditer(line):
                parsed, ambiguous = _parse_date_match(match, index)
                if parsed and min_date <= parsed <= max_date:
                    all_parsed.add(parsed.isoformat())
                    if is_labelled:
                        labelled.append((parsed, ambiguous))
                    elif is_due:
                        due_only.append((parsed, ambiguous))
                    else:
                        unlabelled.append((parsed, ambiguous))

    pool = labelled or unlabelled or due_only
    if not pool:
        return None, False, []
    pool.sort(key=lambda item: item[0], reverse=True)
    best, ambiguous = pool[0]
    return best.isoformat(), ambiguous, sorted(all_parsed)


def _strip_thousands_separators(whole):
    for ch in (".", ",", " ", "'", "\u2019"):
        whole = whole.replace(ch, '')
    return whole


def _amount_value(match):
    if match.group('eu_whole') is not None:
        whole = _strip_thousands_separators(match.group('eu_whole'))
        dec = match.group('eu_dec')
    else:
        whole = _strip_thousands_separators(match.group('us_whole'))
        dec = match.group('us_dec')
    try:
        return float(f'{whole}.{dec}')
    except ValueError:
        return None


def _currency_for(match):
    for key in ('pre_code', 'post_code'):
        code = (match.group(key) or '').strip().upper()
        if code in CURRENCY_CODES:
            return code
    for key in ('pre_sym', 'post_sym'):
        symbol = (match.group(key) or '').strip()
        if symbol in CURRENCY_SYMBOLS:
            return CURRENCY_SYMBOLS[symbol]
    return ''


def _explicit_currency_for(match):
    """Currency stated by code or qualified symbol, ignoring a bare dollar sign."""
    for key in ('pre_code', 'post_code'):
        code = (match.group(key) or '').strip().upper()
        if code in CURRENCY_CODES:
            return code
    for key in ('pre_sym', 'post_sym'):
        symbol = (match.group(key) or '').strip()
        if symbol and symbol != '$' and symbol in CURRENCY_SYMBOLS:
            return CURRENCY_SYMBOLS[symbol]
    return ''


def find_document_currency(lines):
    """Explicit currency for the document, preferring total lines.

    A bare ``$`` is ambiguous across USD, CAD, AUD, and others. When the
    invoice states a code anywhere, especially on the total line, that code
    wins over the bare-symbol default for item lines.
    """
    total_currencies = []
    other_currencies = []
    for line in lines:
        is_total = bool(_TOTAL_LINE_RE.search(line)) and not _SUBTOTAL_RE.search(line)
        for match in _AMOUNT_RE.finditer(line):
            currency = _explicit_currency_for(match)
            if currency:
                (total_currencies if is_total else other_currencies).append(currency)
        # Codes can sit beside a total without touching the amount, as in
        # "Total CAD: $206.99" or "Total: 206.99 (CAD)". Match uppercase ISO
        # codes only so prose words such as "try" do not match TRY.
        if is_total:
            for code in re.findall(rf'\b{_CURRENCY_CODE_PAT}\b', line):
                if code in CURRENCY_CODES:
                    total_currencies.append(code)
    if total_currencies:
        return total_currencies[-1]
    if other_currencies:
        return other_currencies[0]
    return ''


def _is_labelled_price_line(line, matches):
    """True when a line is purely a price label followed directly by an amount."""
    label_match = _LABELLED_PRICE_RE.match(line)
    if not label_match or not matches:
        return False
    if _NON_ITEM_LINE_RE.search(line):
        return False
    return matches[0].start() == label_match.end()


def find_line_items(lines, document_currency=''):
    """Lines ending in a price are treated as receipt line items."""
    items = []
    for line in lines:
        if _SUBTOTAL_RE.search(line) or _TOTAL_LINE_RE.search(line) or _NON_ITEM_LINE_RE.search(line):
            continue
        matches = list(_AMOUNT_RE.finditer(line))
        if not matches:
            continue
        if _is_labelled_price_line(line, matches):
            continue
        # Use the last price on the line (line total) and take description before the first price.
        price_match = matches[-1]
        desc_end = matches[0].start()
        description = line[:desc_end].strip(' -:·•|')
        description = _LEADING_QTY_RE.sub('', description)
        description = _TRAILING_QTY_RE.sub('', description).strip(' -:·•|')
        if len(description) < 3 or len(description) > 120:
            continue
        if _GENERIC_DESCRIPTION_RE.match(description):
            continue
        value = _amount_value(price_match)
        if value is None or value <= 0:
            continue
        currency = (
            _explicit_currency_for(price_match)
            or _explicit_currency_for(matches[0])
            or document_currency
            or _currency_for(price_match)
            or _currency_for(matches[0])
        )
        items.append({
            'description': description,
            'price': round(value, 2),
            'currency': currency,
        })
    return items


def find_total(lines):
    """Best total amount: a non-subtotal total-keyword line first, else the largest amount."""
    total_lines = []
    all_amounts = []
    for line in lines:
        is_subtotal = bool(_SUBTOTAL_RE.search(line))
        is_total = bool(_TOTAL_LINE_RE.search(line)) and not is_subtotal
        for match in _AMOUNT_RE.finditer(line):
            value = _amount_value(match)
            if value is None or value <= 0:
                continue
            currency = _currency_for(match)
            all_amounts.append((value, currency))
            if is_total:
                total_lines.append((value, currency))
    if total_lines:
        value, currency = max(total_lines, key=lambda item: item[0])
        return round(value, 2), currency
    if all_amounts:
        value, currency = max(all_amounts, key=lambda item: item[0])
        return round(value, 2), currency
    return None, ''


def find_vendor(lines):
    """Store name: the first line that is not a generic header, address, phone, or tax id."""
    for line in lines[:8]:
        if _GENERIC_HEADER_RE.match(line):
            continue
        if _ADDRESS_LIKE.search(line) or _PHONE_LIKE.search(line):
            continue
        if _TAX_LIKE.search(line) and len(line) < 40:
            continue
        if _AMOUNT_RE.search(line) and len(line) < 30:
            continue
        if not any(ch.isalpha() for ch in line):
            continue
        return line[:120]
    return ''


def find_labelled_price(lines, document_currency='', *, include_subtotal=False):
    """Item price from a labelled line, else the subtotal, else nothing.

    Invoice-style layouts put the product on its own line and label the
    price separately. That labelled price, not the tax-inclusive grand
    total, is the purchase price to pre-fill.
    """
    subtotal = None
    for line in lines:
        matches = list(_AMOUNT_RE.finditer(line))
        if not matches:
            continue
        match = matches[-1]
        value = _amount_value(match)
        if value is None or value <= 0:
            continue
        currency = _explicit_currency_for(match) or document_currency or _currency_for(match)
        if _is_labelled_price_line(line, matches):
            return round(value, 2), currency
        if include_subtotal and _SUBTOTAL_RE.search(line) and subtotal is None:
            subtotal = (round(value, 2), currency)
    return subtotal if subtotal is not None else (None, '')


def find_product_name(lines, vendor=''):
    """Best product-like line for invoice layouts without priced item lines."""
    best = ''
    best_score = 0
    for index, line in enumerate(lines):
        if vendor and line.lower() == vendor.lower():
            continue
        words = line.split()
        if len(line) < 8 or len(line) > 120 or len(words) < 2:
            continue
        if not any(ch.isalpha() for ch in line):
            continue
        if _GENERIC_HEADER_RE.match(line) or _METADATA_LINE_RE.match(line):
            continue
        if _GENERIC_DESCRIPTION_RE.match(line.rstrip(' :#')):
            continue
        if _NON_ITEM_LINE_RE.search(line) or _TOTAL_LINE_RE.search(line) or _SUBTOTAL_RE.search(line):
            continue
        if _AMOUNT_RE.search(line):
            continue
        if (
            _ADDRESS_LIKE.search(line)
            or _POSTAL_CODE_RE.search(line)
            or _PHONE_LIKE.search(line)
            or _TAX_LIKE.search(line)
            or _URL_OR_EMAIL_RE.search(line)
            or _FOOTER_OR_POLICY_RE.search(line)
        ):
            continue
        if any(pattern.search(line) for pattern in _DATE_PATTERNS):
            continue
        score = min(len(words), 6) * 2
        if any(ch.isdigit() for ch in line):
            score += 4
        if index <= 10:
            score += 2
        # Store headers are usually short and fully capitalised; product
        # names usually are not.
        if line.upper() == line and len(words) <= 3:
            score -= 6
        # Long prose sentences / exclamations are usually footers or policies.
        if len(words) > 10 or '!' in line or '. ' in line:
            score -= 8
        if score > best_score:
            best = line
            best_score = score
    return best


def _find_labelled_all(text, labels, *, max_items=10):
    pattern = re.compile(
        r'(?:' + '|'.join(labels) + r')(?P<sep>\s*[:#]\s*|\s+)(?P<val>[A-Za-z0-9][A-Za-z0-9\-_/]{2,40})',
        re.I,
    )
    results = []
    seen = set()
    for match in pattern.finditer(text or ''):
        sep = match.group('sep')
        val = match.group('val').strip('-_/')
        if len(val) < 3 or val.lower() in _LABELLED_STOPWORDS:
            continue
        # Without an explicit ':' or '#' separator, require at least one digit so
        # prose like "Model Name" or "Part Description" is not misread as a code.
        if ':' not in sep and '#' not in sep and not any(ch.isdigit() for ch in val):
            continue
        key = val.lower()
        if key not in seen:
            seen.add(key)
            results.append(val)
            if len(results) >= max_items:
                break
    return results


def parse_invoice_text(text):
    """Parse OCR text into warranty fields, line items, and warnings."""
    lines = _clean_lines(text)
    warnings = []
    purchase_date, ambiguous_date, _all_dates = find_dates(text)
    if ambiguous_date:
        warnings.append('date_ambiguous')
    document_currency = find_document_currency(lines)
    line_items = find_line_items(lines, document_currency)
    total_price, total_currency = find_total(lines)
    if document_currency:
        total_currency = document_currency
    vendor = find_vendor(lines)
    models = _find_labelled_all(
        text,
        [r'\bmodel(?:\s+(?:no\.?|number|#))?', r'\bpart(?:\s+(?:no\.?|number|#))?', r'\bmfg\.?\s*(?:no\.?|#)'],
        max_items=1,
    )
    model_number = models[0] if models else ''
    serial_numbers = _find_labelled_all(
        text,
        [r'\bserial(?:\s+(?:no\.?|number|#))?', r'\bs/n\b', r'\bSN\b'],
        max_items=10,
    )
    product_from_line_item = bool(line_items)
    if line_items:
        picked = max(line_items, key=lambda item: item['price'])
        product_name = picked['description']
        purchase_price = picked['price']
        currency = picked['currency'] or total_currency
    else:
        product_name = find_product_name(lines, vendor)
        labelled_price, labelled_currency = find_labelled_price(
            lines, document_currency, include_subtotal=bool(product_name)
        )
        purchase_price = labelled_price if labelled_price is not None else total_price
        currency = labelled_currency or document_currency or total_currency
        warnings.append('no_line_items')
    fields = {
        'product_name': product_name,
        'vendor': vendor,
        'purchase_date': purchase_date or '',
        'purchase_price': purchase_price,
        'currency': currency,
        'model_number': model_number,
        'serial_numbers': serial_numbers,
    }
    confidence = {
        'product_name': 'high' if product_from_line_item else ('medium' if product_name else 'low'),
        'vendor': 'high' if vendor else 'low',
        'purchase_date': 'medium' if ambiguous_date else ('high' if purchase_date else 'low'),
        'purchase_price': 'high' if purchase_price is not None else 'low',
        'currency': 'high' if currency else 'low',
        'model_number': 'high' if model_number else 'low',
        'serial_numbers': 'high' if serial_numbers else 'low',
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
