"""Single-warranty export builders for issue #152.

PDF, Excel, CSV, ZIP, and QR code output for one warranty. The builders
are deliberately free of Flask/DB imports so they can be unit tested
without the application stack.
"""

import csv
from decimal import Decimal
import io
import json
import math
import re
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape
import zipfile

import qrcode
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from PIL import Image as PilImage, ImageOps
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Image as PdfImage
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

CSV_HEADERS = [
    'ProductName', 'PurchaseDate', 'IsLifetime', 'WarrantyDurationYears',
    'WarrantyDurationMonths', 'WarrantyDurationDays', 'ExpirationDate',
    'Status', 'PurchasePrice', 'SerialNumber', 'ProductURL', 'Tags',
    'Vendor', 'Notes', 'Currency', 'ModelNumber', 'WarrantyType',
]

_XLSX_ILLEGAL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')

# Same decompression-bomb guard as the OCR endpoint (GHSA-cch8-fx37-qrr3):
# restrict Pillow decoders to the allowed photo formats, lower Pillow's
# built-in bomb cutoff before Image.open(), and reject oversized stored
# photos from the header before decoding. Oversized photos are skipped,
# matching unreadable-photo handling below.
_ALLOWED_PHOTO_FORMATS = ('PNG', 'JPEG', 'WEBP', 'GIF')
_MAX_PHOTO_PIXELS = 50_000_000
_MAX_NON_JPEG_PHOTO_PIXELS = 25_000_000
_MAX_PHOTO_SIDE_PIXELS = 20_000
_PILLOW_MAX_IMAGE_PIXELS = 25_000_000


def _ensure_pillow_pixel_limit():
    """Bound Pillow's global decompression-bomb cutoff before Image.open()."""
    if PilImage.MAX_IMAGE_PIXELS is None or PilImage.MAX_IMAGE_PIXELS > _PILLOW_MAX_IMAGE_PIXELS:
        PilImage.MAX_IMAGE_PIXELS = _PILLOW_MAX_IMAGE_PIXELS


_ensure_pillow_pixel_limit()


def warranty_deep_link(base_url, warranty_id):
    """Return the Warracker URL that opens one warranty.

    Only http/https bases are accepted. A missing or invalid base falls
    back to a same-host relative URL, so a QR code never encodes a
    javascript/data URL.
    """
    base = (base_url or '').strip().rstrip('/')
    parsed = urlparse(base)
    if parsed.scheme in ('http', 'https') and parsed.netloc:
        return f'{base}/index.html?warranty={int(warranty_id)}'
    return f'/index.html?warranty={int(warranty_id)}'


def build_qr_png(url):
    """Build a QR code PNG for a URL."""
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color='black', back_color='white')
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


def _format_export_price(value):
    if value is None or value == '':
        return ''
    if isinstance(value, Decimal):
        if not value.is_finite():
            return ''
        normalized = format(value.normalize(), 'f')
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            return ''
        normalized = format(Decimal(str(value)).normalize(), 'f')
    else:
        return str(value)
    if '.' in normalized:
        normalized = normalized.rstrip('0').rstrip('.')
    return '0' if normalized in ('', '-0') else normalized


def warranty_detail_rows(warranty, status=None):
    """Return the ordered (label, value) rows used by PDF and Excel."""
    tags = ', '.join(t.get('name') for t in (warranty.get('tags') or []) if t.get('name'))
    serials = ', '.join(str(sn) for sn in (warranty.get('serial_numbers') or []) if sn)
    resolved_status = status if status is not None else (warranty.get('status') or '')
    return [
        ('Product', warranty.get('product_name') or ''),
        ('Vendor', warranty.get('vendor') or ''),
        ('Model number', warranty.get('model_number') or ''),
        ('Purchase date', str(warranty.get('purchase_date') or '')[:10]),
        ('Expiration date', str(warranty.get('expiration_date') or '')[:10]),
        ('Lifetime warranty', 'Yes' if warranty.get('is_lifetime') else 'No'),
        ('Warranty duration', (
            f"{warranty.get('warranty_duration_years') or 0} years, "
            f"{warranty.get('warranty_duration_months') or 0} months, "
            f"{warranty.get('warranty_duration_days') or 0} days"
        )),
        ('Warranty type', warranty.get('warranty_type') or ''),
        ('Status', resolved_status),
        ('Purchase price', _format_export_price(warranty.get('purchase_price'))),
        ('Currency', warranty.get('currency') or ''),
        ('Serial numbers', serials),
        ('Tags', tags),
        ('Product URL', warranty.get('product_url') or ''),
        ('Notes', warranty.get('notes') or ''),
    ]


def _neutralize_csv_formula(value):
    text = str(value)
    first_non_space = text.lstrip(' ')[:1]
    first_non_whitespace = text.lstrip()[:1]
    if first_non_space in ('\t', '\r') or first_non_whitespace in ('=', '+', '-', '@'):
        return '\t' + text
    return text


def _safe_xlsx_cell(value):
    """Sanitize a spreadsheet cell against openpyxl illegal XML chars and formula injection."""
    if value is None or value == '':
        return ''
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value if math.isfinite(value) else ''
    cleaned = _XLSX_ILLEGAL_CHARS_RE.sub('', str(value))
    return _neutralize_csv_formula(cleaned)


def _pdf_markup(value):
    """Escape text for ReportLab Paragraph XML and preserve line breaks."""
    cleaned = _XLSX_ILLEGAL_CHARS_RE.sub('', str(value or ''))
    return xml_escape(cleaned).replace('\r\n', '\n').replace('\r', '\n').replace('\n', '<br/>')


def build_single_csv(warranty, status=''):
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator='\n')
    writer.writerow(CSV_HEADERS)
    row = [
        warranty.get('product_name') or '',
        str(warranty.get('purchase_date') or '')[:10],
        'TRUE' if warranty.get('is_lifetime') else 'FALSE',
        warranty.get('warranty_duration_years') or 0,
        warranty.get('warranty_duration_months') or 0,
        warranty.get('warranty_duration_days') or 0,
        str(warranty.get('expiration_date') or '')[:10],
        status,
        _format_export_price(warranty.get('purchase_price')),
        json.dumps([sn for sn in (warranty.get('serial_numbers') or []) if sn], separators=(',', ':')),
        warranty.get('product_url') or '',
        json.dumps([t.get('name') for t in (warranty.get('tags') or []) if t.get('name')], separators=(',', ':')),
        warranty.get('vendor') or '',
        warranty.get('notes') or '',
        warranty.get('currency') or '',
        warranty.get('model_number') or '',
        warranty.get('warranty_type') or '',
    ]
    writer.writerow([_neutralize_csv_formula(field) for field in row])
    return output.getvalue()


def build_single_xlsx(warranty, claims, documents, status=''):
    workbook = Workbook()
    wrap_top = Alignment(vertical='top', wrap_text=True)

    details = workbook.active
    details.title = 'Warranty'
    details.append(['Field', 'Value'])
    details['A1'].font = Font(bold=True)
    details['B1'].font = Font(bold=True)
    for label, value in warranty_detail_rows(warranty, status=status):
        details.append([label, _safe_xlsx_cell(value)])
    for row in details.iter_rows(min_row=2, max_col=2):
        for cell in row:
            cell.alignment = wrap_top
    details.column_dimensions['A'].width = 22
    details.column_dimensions['B'].width = 90

    claims_sheet = workbook.create_sheet('Claims')
    claims_sheet.append(['Claim date', 'Status', 'Claim number', 'Description', 'Resolution', 'Resolution date'])
    for row in claims_sheet.iter_rows(min_row=1, max_row=1):
        for cell in row:
            cell.font = Font(bold=True)
    for claim in claims or []:
        claims_sheet.append([
            _safe_xlsx_cell(str(claim.get('claim_date') or '')[:10]),
            _safe_xlsx_cell(claim.get('status') or ''),
            _safe_xlsx_cell(claim.get('claim_number') or ''),
            _safe_xlsx_cell(claim.get('description') or ''),
            _safe_xlsx_cell(claim.get('resolution') or ''),
            _safe_xlsx_cell(str(claim.get('resolution_date') or '')[:10]),
        ])
    for row in claims_sheet.iter_rows(min_row=2, max_col=6):
        for cell in row:
            cell.alignment = wrap_top
    for col, width in (('A', 14), ('B', 14), ('C', 22), ('D', 45), ('E', 45), ('F', 16)):
        claims_sheet.column_dimensions[col].width = width

    docs_sheet = workbook.create_sheet('Documents')
    docs_sheet.append(['Type', 'File', 'Paperless document ID', 'URL'])
    for row in docs_sheet.iter_rows(min_row=1, max_row=1):
        for cell in row:
            cell.font = Font(bold=True)
    for doc in documents or []:
        docs_sheet.append([
            _safe_xlsx_cell(doc.get('document_type') or ''),
            _safe_xlsx_cell(doc.get('original_filename') or doc.get('name') or ''),
            _safe_xlsx_cell(doc.get('paperless_document_id') if doc.get('paperless_document_id') is not None else ''),
            _safe_xlsx_cell(doc.get('url') or ''),
        ])
    for row in docs_sheet.iter_rows(min_row=2, max_col=4):
        for cell in row:
            cell.alignment = wrap_top
    for col, width in (('A', 14), ('B', 40), ('C', 22), ('D', 50)):
        docs_sheet.column_dimensions[col].width = width

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _prepare_pdf_photo(photo_path):
    """Validate header dimensions, downscale, EXIF-transpose, and JPEG-encode a PDF photo."""
    _ensure_pillow_pixel_limit()
    with PilImage.open(photo_path, formats=_ALLOWED_PHOTO_FORMATS) as raw_image:
        photo_width, photo_height = raw_image.size
        if photo_width <= 0 or photo_height <= 0:
            raise ValueError('Empty photo dimensions')
        is_jpeg = raw_image.format in ('JPEG', 'MPO')
        max_pixels = (
            _MAX_PHOTO_PIXELS
            if is_jpeg
            else min(_MAX_PHOTO_PIXELS, _MAX_NON_JPEG_PHOTO_PIXELS)
        )
        if (
            photo_width * photo_height > max_pixels
            or max(photo_width, photo_height) > _MAX_PHOTO_SIDE_PIXELS
        ):
            raise ValueError('Photo dimensions are too large to export')
        if is_jpeg:
            raw_image.draft('RGB', (1200, 1200))
        # Square target box, so downscaling before the EXIF transpose
        # stays orientation-safe and avoids full-size transforms.
        if max(raw_image.size) > 1200:
            raw_image.thumbnail((1200, 1200))
        image = ImageOps.exif_transpose(raw_image)
        photo_buffer = io.BytesIO()
        image.convert('RGB').save(photo_buffer, format='JPEG', quality=80)
        photo_buffer.seek(0)
        width, height = image.size
        return photo_buffer, width, height


def build_single_pdf(warranty, claims, documents, qr_png, status='', photo_path=None):
    buffer = io.BytesIO()
    product_name = str(warranty.get('product_name') or '')
    doc = SimpleDocTemplate(buffer, pagesize=LETTER, title=f"Warranty: {_XLSX_ILLEGAL_CHARS_RE.sub('', product_name)}")
    styles = getSampleStyleSheet()
    label_style = styles['Normal'].clone('TableLabel')
    label_style.fontName = 'Helvetica-Bold'
    body_style = styles['Normal']

    story = [Paragraph(f"Warranty: {_pdf_markup(product_name)}", styles['Title']), Spacer(1, 0.15 * inch)]
    if qr_png:
        story.append(PdfImage(io.BytesIO(qr_png), width=1.25 * inch, height=1.25 * inch))
        story.append(Spacer(1, 0.1 * inch))
    if photo_path:
        try:
            photo_buffer, width, height = _prepare_pdf_photo(photo_path)
            max_box = 3.0 * inch
            scale = min(max_box / max(width, 1), max_box / max(height, 1))
            story.append(PdfImage(photo_buffer, width=width * scale, height=height * scale))
            story.append(Spacer(1, 0.15 * inch))
        except Exception:
            pass

    rows = [
        [Paragraph(_pdf_markup(label), label_style), Paragraph(_pdf_markup(value), body_style)]
        for label, value in warranty_detail_rows(warranty, status=status)
    ]
    table = Table(rows, colWidths=[1.6 * inch, 5.4 * inch], repeatRows=0)
    table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('GRID', (0, 0), (-1, -1), 0.25, '#cccccc'),
        ('BACKGROUND', (0, 0), (0, -1), '#f2f2f2'),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))
    story.append(table)

    if claims:
        story.append(Spacer(1, 0.2 * inch))
        story.append(Paragraph('Claims', styles['Heading2']))
        for claim in claims:
            parts = [str(claim.get('claim_date') or '')[:10], str(claim.get('status') or '')]
            if claim.get('claim_number'):
                parts.append(str(claim.get('claim_number')))
            header = ' - '.join(p for p in parts if p)
            details_lines = [f"<b>{_pdf_markup(header)}</b>"]
            if claim.get('description'):
                details_lines.append(f"Description: {_pdf_markup(claim.get('description'))}")
            if claim.get('resolution'):
                res_date = str(claim.get('resolution_date') or '')[:10]
                suffix = f" ({_pdf_markup(res_date)})" if res_date else ''
                details_lines.append(f"Resolution{suffix}: {_pdf_markup(claim.get('resolution'))}")
            story.append(Paragraph('<br/>'.join(details_lines), body_style))
            story.append(Spacer(1, 0.08 * inch))

    if documents:
        story.append(Spacer(1, 0.15 * inch))
        story.append(Paragraph('Documents', styles['Heading2']))
        for document in documents:
            doc_type = _pdf_markup(document.get('document_type') or '')
            label_parts = []
            name = document.get('original_filename') or document.get('name')
            if name:
                label_parts.append(_pdf_markup(name))
            if document.get('paperless_document_id'):
                label_parts.append(_pdf_markup(f"Paperless #{document['paperless_document_id']}"))
            if document.get('url'):
                label_parts.append(_pdf_markup(document['url']))
            story.append(Paragraph(f"<b>{doc_type}:</b> {' | '.join(label_parts)}", body_style))

    doc.build(story)
    return buffer.getvalue()


def write_single_zip(fileobj, *, csv_text, manifest, local_files, qr_png=None, pdf_bytes=None, xlsx_bytes=None):
    """Write a one-warranty ZIP archive to fileobj.

    local_files is a list of (zip_member, disk_path). Missing local
    files are skipped by the caller and recorded in the manifest.
    """
    with zipfile.ZipFile(fileobj, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('warranties.csv', csv_text)
        if pdf_bytes:
            archive.writestr('warranty.pdf', pdf_bytes)
        if xlsx_bytes:
            archive.writestr('warranty.xlsx', xlsx_bytes)
        if qr_png:
            archive.writestr('qr.png', qr_png)
        for member, disk_path in local_files:
            archive.write(disk_path, member)
        archive.writestr('manifest.json', json.dumps(manifest, indent=2, sort_keys=True) + '\n')
        archive.writestr(
            'README.txt',
            'Warracker single-warranty export\n\n'
            'This ZIP contains one warranty, its local documents and product photo, '
            'and a QR code that links back to the warranty in Warracker.\n',
        )


def build_single_zip(*, csv_text, manifest, local_files, qr_png=None, pdf_bytes=None, xlsx_bytes=None):
    """Build a one-warranty ZIP in memory and return its bytes."""
    buffer = io.BytesIO()
    write_single_zip(
        buffer,
        csv_text=csv_text,
        manifest=manifest,
        local_files=local_files,
        qr_png=qr_png,
        pdf_bytes=pdf_bytes,
        xlsx_bytes=xlsx_bytes,
    )
    return buffer.getvalue()
