"""Single-warranty export builders for issue #152.

PDF, Excel, CSV, ZIP, and QR code output for one warranty. The builders
are deliberately free of Flask/DB imports so they can be unit tested
without the application stack.
"""

import csv
import io
import json
import zipfile
from urllib.parse import urlparse

import qrcode
from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image as PilImage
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


def warranty_detail_rows(warranty):
    """Return the ordered (label, value) rows used by PDF and Excel."""
    tags = ', '.join(t.get('name') for t in warranty.get('tags', []) if t.get('name'))
    serials = ', '.join(warranty.get('serial_numbers', []) or [])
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
        ('Status', warranty.get('status') or ''),
        ('Purchase price', '' if warranty.get('purchase_price') in (None, '') else str(warranty.get('purchase_price'))),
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


def build_single_csv(warranty, status=''):
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator='\n')
    writer.writerow(CSV_HEADERS)
    price = warranty.get('purchase_price')
    price_text = '' if price in (None, '') else str(price)
    row = [
        warranty.get('product_name') or '',
        str(warranty.get('purchase_date') or '')[:10],
        'TRUE' if warranty.get('is_lifetime') else 'FALSE',
        warranty.get('warranty_duration_years') or 0,
        warranty.get('warranty_duration_months') or 0,
        warranty.get('warranty_duration_days') or 0,
        str(warranty.get('expiration_date') or '')[:10],
        status,
        price_text,
        json.dumps([sn for sn in warranty.get('serial_numbers', []) if sn], separators=(',', ':')),
        warranty.get('product_url') or '',
        json.dumps([t.get('name') for t in warranty.get('tags', []) if t.get('name')], separators=(',', ':')),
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
    details = workbook.active
    details.title = 'Warranty'
    details.append(['Field', 'Value'])
    details['A1'].font = Font(bold=True)
    details['B1'].font = Font(bold=True)
    for label, value in warranty_detail_rows(warranty):
        details.append([label, value])
    details.append(['Status', status])
    details.column_dimensions['A'].width = 22
    details.column_dimensions['B'].width = 90

    claims_sheet = workbook.create_sheet('Claims')
    claims_sheet.append(['Claim date', 'Status', 'Claim number', 'Description', 'Resolution', 'Resolution date'])
    for row in claims_sheet.iter_rows(min_row=1, max_row=1):
        for cell in row:
            cell.font = Font(bold=True)
    for claim in claims or []:
        claims_sheet.append([
            str(claim.get('claim_date') or '')[:10],
            claim.get('status') or '',
            claim.get('claim_number') or '',
            claim.get('description') or '',
            claim.get('resolution') or '',
            str(claim.get('resolution_date') or '')[:10],
        ])

    docs_sheet = workbook.create_sheet('Documents')
    docs_sheet.append(['Type', 'File', 'Paperless document ID', 'URL'])
    for row in docs_sheet.iter_rows(min_row=1, max_row=1):
        for cell in row:
            cell.font = Font(bold=True)
    for doc in documents or []:
        docs_sheet.append([
            doc.get('document_type') or '',
            doc.get('original_filename') or doc.get('name') or '',
            doc.get('paperless_document_id') or '',
            doc.get('url') or '',
        ])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_single_pdf(warranty, claims, documents, qr_png, status='', photo_path=None):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=LETTER, title=f"Warranty: {warranty.get('product_name') or ''}")
    styles = getSampleStyleSheet()
    story = [Paragraph(f"Warranty: {warranty.get('product_name') or ''}", styles['Title']), Spacer(1, 0.15 * inch)]
    if qr_png:
        story.append(PdfImage(io.BytesIO(qr_png), width=1.25 * inch, height=1.25 * inch))
        story.append(Spacer(1, 0.1 * inch))
    if photo_path:
        try:
            with PilImage.open(photo_path) as image:
                image.thumbnail((1200, 1200))
                photo_buffer = io.BytesIO()
                image.convert('RGB').save(photo_buffer, format='JPEG', quality=80)
                photo_buffer.seek(0)
                width, height = image.size
            display_width = 3.0 * inch
            display_height = display_width * height / max(width, 1)
            story.append(PdfImage(photo_buffer, width=display_width, height=min(display_height, 3.0 * inch)))
            story.append(Spacer(1, 0.15 * inch))
        except Exception:
            pass
    rows = [[label, value] for label, value in warranty_detail_rows(warranty)]
    rows.append(['Status', status])
    table = Table(rows, colWidths=[1.6 * inch, 5.4 * inch])
    table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('GRID', (0, 0), (-1, -1), 0.25, '#cccccc'),
        ('BACKGROUND', (0, 0), (0, -1), '#f2f2f2'),
    ]))
    story.append(table)
    if claims:
        story.append(Spacer(1, 0.2 * inch))
        story.append(Paragraph('Claims', styles['Heading2']))
        for claim in claims:
            story.append(Paragraph(
                f"{str(claim.get('claim_date') or '')[:10]} - {claim.get('status') or ''}"
                f"{' - ' + str(claim.get('claim_number') or '') if claim.get('claim_number') else ''}",
                styles['Normal'],
            ))
    if documents:
        story.append(Spacer(1, 0.2 * inch))
        story.append(Paragraph('Documents', styles['Heading2']))
        for document in documents:
            story.append(Paragraph(
                f"{document.get('document_type') or ''}: "
                f"{document.get('original_filename') or document.get('name') or ''}",
                styles['Normal'],
            ))
    doc.build(story)
    return buffer.getvalue()


def build_single_zip(*, csv_text, manifest, local_files, qr_png=None, pdf_bytes=None, xlsx_bytes=None):
    """Build a one-warranty ZIP.

    local_files is a list of (zip_member, disk_path). Missing local
    files are skipped by the caller and recorded in the manifest.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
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
    return buffer.getvalue()
