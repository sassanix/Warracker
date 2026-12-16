import { getWarranties, getFilters, wasLastLoadedArchived } from '../store.js';
import { showToast, showLoadingSpinner, hideLoadingSpinner, tr } from './ui.js';
import { loadWarranties } from '../controllers/warrantyListController.js';
import { loadTags } from './tagManager.js';
import { formatDateYYYYMMDD } from '../lib/dates.js';

export function neutralizeCsvFormula(value) {
  const text = String(value);
  const firstNonSpace = text.replace(/^ +/, '')[0];
  const firstNonWhitespace = text.trimStart()[0];
  if (firstNonSpace === '\t' || firstNonSpace === '\r'
      || firstNonWhitespace === '=' || firstNonWhitespace === '+'
      || firstNonWhitespace === '-' || firstNonWhitespace === '@') {
    return '\t' + text;
  }
  return text;
}

export function filterWarrantiesForExport(warranties, filters = {}, options = {}) {
  const { status = 'all', tag = 'all', vendor = 'all', warranty_type = 'all', search = '' } = filters;
  const searchTerm = search.toLowerCase();
  const isArchivedView = Boolean(options.isArchivedView);

  return (Array.isArray(warranties) ? warranties : []).filter((w) => {
    const isArchived = Boolean(w.is_archived || w.__isArchived || isArchivedView);
    if (status === 'archived') { if (!isArchived) return false; }
    else if (status !== 'all' && (isArchived || w.status !== status)) return false;

    if (tag !== 'all' && !(Array.isArray(w.tags) && w.tags.some((t) => t.id === Number.parseInt(tag, 10)))) return false;
    if (vendor !== 'all' && (w.vendor || '').toLowerCase() !== String(vendor).toLowerCase()) return false;
    if (warranty_type !== 'all' && (w.warranty_type || '').toLowerCase() !== String(warranty_type).toLowerCase()) return false;
    if (searchTerm) {
      const hit = [w.product_name, w.vendor, w.notes, w.model_number].some((v) => (v || '').toLowerCase().includes(searchTerm))
        || (Array.isArray(w.tags) && w.tags.some((t) => (t.name || '').toLowerCase().includes(searchTerm)))
        || (Array.isArray(w.serial_numbers) && w.serial_numbers.some((sn) => sn && String(sn).toLowerCase().includes(searchTerm)));
      if (!hit) return false;
    }
    return true;
  });
}

const CSV_HEADERS = [
  'ProductName', 'PurchaseDate', 'IsLifetime', 'WarrantyDurationYears', 'WarrantyDurationMonths',
  'WarrantyDurationDays', 'ExpirationDate', 'Status', 'PurchasePrice', 'SerialNumber',
  'ProductURL', 'Tags', 'Vendor', 'Notes', 'Currency', 'ModelNumber', 'WarrantyType',
];

export async function exportWarranties() {
  const filtered = filterWarrantiesForExport(getWarranties(), getFilters(), { isArchivedView: wasLastLoadedArchived() });
  if (!filtered.length) return showToast(tr('messages.no_warranties_to_export', 'No warranties to export'), 'info');

  let csv = `${CSV_HEADERS.join(',')}\n`;
  filtered.forEach((w) => {
    const row = [
      w.product_name || '',
      w.purchase_date ? formatDateYYYYMMDD(new Date(w.purchase_date)) : '',
      w.is_lifetime ? 'TRUE' : 'FALSE',
      w.warranty_duration_years || 0,
      w.warranty_duration_months || 0,
      w.warranty_duration_days || 0,
      w.expiration_date ? formatDateYYYYMMDD(new Date(w.expiration_date)) : '',
      w.status || '',
      w.purchase_price || '',
      Array.isArray(w.serial_numbers) ? JSON.stringify(w.serial_numbers.filter(Boolean)) : '[]',
      w.product_url || '',
      Array.isArray(w.tags) ? JSON.stringify(w.tags.map((t) => t.name)) : '[]',
      w.vendor || '',
      w.notes || '',
      w.currency || '',
      w.model_number || '',
      w.warranty_type || '',
    ];
    csv += `${row.map((field) => `"${neutralizeCsvFormula(String(field)).replace(/"/g, '""')}"`).join(',')}\n`;
  });

  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }));
  const link = Object.assign(document.createElement('a'), { href: url, download: `warranties_export_${formatDateYYYYMMDD(new Date())}.csv` });
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  showToast(tr('messages.exported_warranties_successfully', `Exported ${filtered.length} warranties`, { count: filtered.length }), 'success');
}

export async function exportBackupZip() {
  const filtered = filterWarrantiesForExport(getWarranties(), getFilters(), { isArchivedView: wasLastLoadedArchived() });
  if (!filtered.length) return showToast(tr('messages.no_warranties_to_export', 'No warranties to export'), 'info');

  showLoadingSpinner();
  try {
    const token = localStorage.getItem('auth_token');
    if (!token) throw new Error('Authentication required');
    const res = await fetch('/api/warranties/export/backup', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ warranty_ids: filtered.map((w) => w.id) }),
    });
    if (!res.ok) {
      const result = await res.json().catch(() => ({}));
      return showToast(result.error || tr('messages.export_failed', 'Export failed'), 'error');
    }
    const blob = await res.blob();
    const disposition = res.headers.get('Content-Disposition') || '';
    const filename = disposition.match(/filename="?([^";]+)"?/)?.[1] || `warracker_backup_${formatDateYYYYMMDD(new Date())}.zip`;
    const url = URL.createObjectURL(blob);
    const link = Object.assign(document.createElement('a'), { href: url, download: filename });
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    const count = Number.parseInt(res.headers.get('X-Warracker-Exported-Warranties') || '', 10) || filtered.length;
    showToast(tr('messages.exported_warranties_successfully', `Exported ${count} warranties`, { count }), 'success');
  } catch (error) {
    console.error('[importExport] Backup export error', error);
    showToast(tr('messages.export_failed', 'Export failed'), 'error');
  } finally {
    hideLoadingSpinner();
  }
}

export async function exportSingleWarranty(warrantyId, format = 'pdf') {
  const id = Number.parseInt(warrantyId, 10);
  if (!Number.isFinite(id)) return showToast(tr('messages.export_failed', 'Export failed'), 'error');
  const safeFormat = ['pdf', 'xlsx', 'csv', 'zip'].includes(format) ? format : 'pdf';
  showLoadingSpinner();
  try {
    const token = localStorage.getItem('auth_token');
    if (!token) throw new Error('Authentication required');
    const res = await fetch(`/api/warranties/${id}/export?format=${safeFormat}`, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) {
      const result = await res.json().catch(() => ({}));
      return showToast(result.error || tr('messages.export_failed', 'Export failed'), 'error');
    }
    const blob = await res.blob();
    const disposition = res.headers.get('Content-Disposition') || '';
    const filename = disposition.match(/filename="?([^";]+)"?/)?.[1] || `warranty-${id}.${safeFormat}`;
    const url = URL.createObjectURL(blob);
    const link = Object.assign(document.createElement('a'), { href: url, download: filename });
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    showToast(tr('messages.exported_warranties_successfully', 'Exported 1 warranty', { count: 1 }), 'success');
  } catch (error) {
    console.error('[importExport] Single warranty export error', error);
    showToast(tr('messages.export_failed', 'Export failed'), 'error');
  } finally {
    hideLoadingSpinner();
  }
}

let currentQrObjectUrl = null;
let currentQrWarrantyId = null;
let currentQrLink = '';
let qrRequestSeq = 0;
let qrScannerStream = null;
let qrScannerFrameId = null;
let qrScannerOnDetected = null;
let qrScannerEscapeHandler = null;
let qrScannerLastInvalid = '';
let qrScannerLastInvalidAt = 0;

function revokeCurrentQrUrl() {
  if (currentQrObjectUrl) {
    URL.revokeObjectURL(currentQrObjectUrl);
    currentQrObjectUrl = null;
  }
}

export function extractWarrantyIdFromQrValue(rawValue) {
  const text = String(rawValue || '').trim();
  if (!text) return null;
  // Reject non-HTTP(S) schemes such as javascript:, data:, or file:.
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(text) && !/^https?:/i.test(text)) {
    return null;
  }
  try {
    const base = typeof window !== 'undefined' ? window.location.origin : 'http://localhost';
    const parsed = new URL(text, base);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    const param = parsed.searchParams.get('warranty');
    if (param && /^\d+$/.test(param)) {
      const id = Number.parseInt(param, 10);
      return Number.isSafeInteger(id) && id > 0 ? id : null;
    }
  } catch {
    const match = text.match(/[?&]warranty=(\d+)/);
    if (match) {
      const id = Number.parseInt(match[1], 10);
      return Number.isSafeInteger(id) && id > 0 ? id : null;
    }
  }
  return null;
}

async function createQrBarcodeDetector() {
  if (typeof window === 'undefined' || typeof window.BarcodeDetector !== 'function') return null;
  try {
    if (typeof window.BarcodeDetector.getSupportedFormats === 'function') {
      const formats = await window.BarcodeDetector.getSupportedFormats();
      if (Array.isArray(formats) && !formats.includes('qr_code')) return null;
    }
    return new window.BarcodeDetector({ formats: ['qr_code'] });
  } catch {
    return null;
  }
}

export async function showWarrantyQr(warrantyId) {
  const id = Number.parseInt(warrantyId, 10);
  if (!Number.isFinite(id) || id <= 0) return;
  const modal = document.getElementById('qrModal');
  const img = document.getElementById('qrCodeImage');
  const link = document.getElementById('qrCodeLink');
  const downloadBtn = document.getElementById('qrDownloadBtn');
  if (!modal || !img || !link) return;

  const mySeq = ++qrRequestSeq;
  revokeCurrentQrUrl();
  currentQrWarrantyId = id;
  if (downloadBtn) downloadBtn.disabled = true;
  img.removeAttribute('src');
  const fallbackLink = `${window.location.origin}/index.html?warranty=${id}`;
  currentQrLink = fallbackLink;
  link.textContent = fallbackLink;
  link.href = fallbackLink;
  modal.classList.add('active');
  try {
    const token = localStorage.getItem('auth_token');
    if (!token) throw new Error('Authentication required');
    const res = await fetch(`/api/warranties/${id}/qr`, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) throw new Error('QR code failed');
    const headerLink = (res.headers.get('X-Warracker-Deep-Link') || '').trim();
    const blob = await res.blob();
    if (mySeq !== qrRequestSeq || !modal.classList.contains('active')) return;
    if (headerLink && (/^https?:\/\//i.test(headerLink) || headerLink.startsWith('/index.html?warranty='))) {
      currentQrLink = headerLink;
      link.textContent = headerLink;
      link.href = headerLink;
    }
    currentQrObjectUrl = URL.createObjectURL(blob);
    img.src = currentQrObjectUrl;
    if (downloadBtn) downloadBtn.disabled = false;
  } catch (error) {
    if (mySeq !== qrRequestSeq) return;
    console.error('[importExport] QR code error', error);
    showToast(tr('messages.export_failed', 'Export failed'), 'error');
  }
}

export function downloadWarrantyQr() {
  if (!currentQrObjectUrl) return;
  const a = document.createElement('a');
  a.href = currentQrObjectUrl;
  a.download = `warranty-${currentQrWarrantyId || 'qr'}.png`;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

export async function copyWarrantyQrLink() {
  const linkEl = document.getElementById('qrCodeLink');
  const textToCopy = currentQrLink || linkEl?.href || linkEl?.textContent || '';
  if (!textToCopy) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(textToCopy);
    } else {
      const textarea = document.createElement('textarea');
      textarea.value = textToCopy;
      textarea.setAttribute('readonly', '');
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      const copied = document.execCommand('copy');
      textarea.remove();
      if (!copied) throw new Error('Clipboard copy failed');
    }
    showToast(tr('messages.qr_link_copied', 'Warranty link copied to clipboard'), 'success');
  } catch (error) {
    console.error('[importExport] Copy QR link error', error);
    showToast(tr('messages.qr_copy_failed', 'Failed to copy link'), 'error');
  }
}

export function closeQrModal() {
  qrRequestSeq += 1;
  currentQrWarrantyId = null;
  currentQrLink = '';
  revokeCurrentQrUrl();
  const downloadBtn = document.getElementById('qrDownloadBtn');
  if (downloadBtn) downloadBtn.disabled = false;
  document.getElementById('qrCodeImage')?.removeAttribute('src');
  document.getElementById('qrModal')?.classList.remove('active');
}

function stopQrScannerStream() {
  if (qrScannerFrameId != null) {
    cancelAnimationFrame(qrScannerFrameId);
    qrScannerFrameId = null;
  }
  if (qrScannerStream) {
    qrScannerStream.getTracks().forEach((track) => track.stop());
    qrScannerStream = null;
  }
  if (qrScannerEscapeHandler && typeof document !== 'undefined') {
    document.removeEventListener('keydown', qrScannerEscapeHandler);
    qrScannerEscapeHandler = null;
  }
  qrScannerLastInvalid = '';
  qrScannerLastInvalidAt = 0;
  const video = document.getElementById('qrScannerVideo');
  if (video) {
    video.srcObject = null;
    video.style.display = 'none';
  }
}

function handleDecodedQrText(rawValue, { live = false } = {}) {
  const warrantyId = extractWarrantyIdFromQrValue(rawValue);
  if (!warrantyId) {
    const msg = tr('messages.qr_scanner_invalid', 'QR code does not contain a valid Warracker warranty link.');
    if (live) {
      // Avoid flooding the toast container at ~60 fps while pointing at a non-Warracker QR code.
      const status = document.getElementById('qrScannerStatus');
      if (status) status.textContent = msg;
      const now = Date.now();
      const normalized = String(rawValue || '').trim();
      if (normalized !== qrScannerLastInvalid || (now - qrScannerLastInvalidAt) > 3000) {
        qrScannerLastInvalid = normalized;
        qrScannerLastInvalidAt = now;
        showToast(msg, 'warning');
      }
    } else {
      showToast(msg, 'warning');
    }
    return false;
  }
  const callback = qrScannerOnDetected;
  closeQrScannerModal();
  if (typeof callback === 'function') {
    callback(warrantyId);
  } else {
    window.location.assign(`${window.location.pathname}?warranty=${warrantyId}`);
  }
  return true;
}

export async function openQrScannerModal(onDetected = null) {
  const modal = document.getElementById('qrScannerModal');
  const video = document.getElementById('qrScannerVideo');
  const status = document.getElementById('qrScannerStatus');
  const uploadWrap = document.getElementById('qrScannerUploadFallback');
  if (!modal || !status) return;

  stopQrScannerStream();
  qrScannerOnDetected = typeof onDetected === 'function' ? onDetected : null;
  modal.classList.add('active');
  qrScannerEscapeHandler = (e) => {
    if (e.key === 'Escape' && modal.classList.contains('active')) closeQrScannerModal();
  };
  document.addEventListener('keydown', qrScannerEscapeHandler);

  const detector = await createQrBarcodeDetector();
  if (!modal.classList.contains('active')) return;
  if (!detector) {
    if (video) video.style.display = 'none';
    if (uploadWrap) uploadWrap.style.display = 'none';
    status.textContent = tr(
      'messages.qr_scanner_unsupported',
      'In-app QR scanning is not supported in this browser. Use your device camera app to scan the QR code.',
    );
    return;
  }

  if (uploadWrap) uploadWrap.style.display = '';
  if (!navigator.mediaDevices?.getUserMedia || !video) {
    status.textContent = tr('messages.qr_scanner_camera_unavailable', 'Camera unavailable. You can still upload a QR code image below.');
    return;
  }

  status.textContent = tr('messages.qr_scanner_scanning', 'Point your camera at a Warracker QR code.');
  try {
    qrScannerStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
    if (!modal.classList.contains('active')) {
      stopQrScannerStream();
      return;
    }
    video.srcObject = qrScannerStream;
    video.style.display = 'block';
    await video.play().catch(() => {});

    let scanning = false;
    const tick = async () => {
      if (!modal.classList.contains('active') || !qrScannerStream) return;
      if (!scanning && video.readyState >= 2) {
        scanning = true;
        try {
          const codes = await detector.detect(video);
          if (codes?.length && codes[0]?.rawValue) {
            if (handleDecodedQrText(codes[0].rawValue, { live: true })) return;
          }
        } catch { /* ignore transient frame decode errors */ }
        scanning = false;
      }
      qrScannerFrameId = requestAnimationFrame(tick);
    };
    qrScannerFrameId = requestAnimationFrame(tick);
  } catch {
    stopQrScannerStream();
    if (modal.classList.contains('active')) {
      qrScannerEscapeHandler = (e) => {
        if (e.key === 'Escape' && modal.classList.contains('active')) closeQrScannerModal();
      };
      document.addEventListener('keydown', qrScannerEscapeHandler);
    }
    status.textContent = tr('messages.qr_scanner_camera_unavailable', 'Camera unavailable. You can still upload a QR code image below.');
  }
}

export async function scanQrFromFile(file) {
  if (!file) return;
  const input = document.getElementById('qrScannerFileInput');
  try {
    const detector = await createQrBarcodeDetector();
    if (!detector) {
      return showToast(
        tr('messages.qr_scanner_unsupported', 'In-app QR scanning is not supported in this browser. Use your device camera app to scan the QR code.'),
        'warning',
      );
    }
    const bitmap = await createImageBitmap(file);
    try {
      const codes = await detector.detect(bitmap);
      if (!codes?.length || !codes[0]?.rawValue) {
        return showToast(tr('messages.qr_scanner_no_code_found', 'No QR code found in the selected image.'), 'warning');
      }
      handleDecodedQrText(codes[0].rawValue, { live: false });
    } finally {
      bitmap.close?.();
    }
  } catch (error) {
    console.error('[importExport] QR image scan error', error);
    showToast(tr('messages.qr_scanner_no_code_found', 'No QR code found in the selected image.'), 'warning');
  } finally {
    if (input) input.value = '';
  }
}

export function closeQrScannerModal() {
  stopQrScannerStream();
  qrScannerOnDetected = null;
  const input = document.getElementById('qrScannerFileInput');
  if (input) input.value = '';
  document.getElementById('qrScannerModal')?.classList.remove('active');
}

const CSV_MERGE_FIELD_ORDER = [
  'product_name', 'warranty_coverage', 'purchase_price', 'currency',
  'vendor', 'warranty_type', 'model_number', 'serial_numbers',
  'tags', 'product_url', 'notes',
];

const BACKUP_MERGE_FIELD_ORDER = [...CSV_MERGE_FIELD_ORDER, 'status_flags', 'attachments'];

let pendingImportState = null;

function mergeFieldLabel(field) {
  const map = {
    product_name: ['warranties.product_name', 'Product Name'],
    warranty_coverage: ['messages.import_merge_field_coverage', 'Warranty coverage'],
    purchase_price: ['warranties.purchase_price', 'Purchase Price'],
    currency: ['warranties.currency', 'Currency'],
    vendor: ['warranties.vendor', 'Vendor'],
    warranty_type: ['warranties.warranty_type', 'Warranty Type'],
    model_number: ['warranties.model_number', 'Model Number'],
    serial_numbers: ['warranties.serial_numbers', 'Serial Numbers'],
    tags: ['warranties.tags', 'Tags'],
    product_url: ['warranties.product_url', 'Product URL'],
    notes: ['warranties.notes', 'Notes'],
    status_flags: ['messages.import_merge_field_status', 'Archive / void status'],
    attachments: ['messages.import_merge_field_attachments', 'Documents & claims'],
  };
  const entry = map[field];
  return entry ? tr(entry[0], entry[1]) : field;
}

export function formatImportFieldValue(field, snapshot) {
  if (!snapshot) return '—';
  if (field === 'warranty_coverage') {
    const cov = snapshot.warranty_coverage || {};
    if (cov.is_lifetime) return tr('warranties.lifetime', 'Lifetime');
    const parts = [];
    if (cov.warranty_duration_years) parts.push(`${cov.warranty_duration_years}y`);
    if (cov.warranty_duration_months) parts.push(`${cov.warranty_duration_months}m`);
    if (cov.warranty_duration_days) parts.push(`${cov.warranty_duration_days}d`);
    const exp = cov.expiration_date || '';
    if (parts.length && exp) return `${parts.join(' ')} (${exp})`;
    if (exp) return exp;
    return parts.length ? parts.join(' ') : '—';
  }
  if (field === 'purchase_price') {
    return snapshot.purchase_price == null || snapshot.purchase_price === '' ? '—' : String(snapshot.purchase_price);
  }
  if (field === 'serial_numbers' || field === 'tags') {
    const list = Array.isArray(snapshot[field]) ? snapshot[field] : [];
    return list.length ? list.join(', ') : '—';
  }
  if (field === 'status_flags') {
    const flags = snapshot.status_flags || {};
    const labels = [];
    if (flags.is_archived) labels.push(tr('warranties.archived', 'Archived'));
    if (flags.is_voided) labels.push(tr('warranties.void', 'Void'));
    return labels.length ? labels.join(', ') : tr('warranties.active', 'Active');
  }
  if (field === 'attachments') {
    const att = snapshot.attachments || {};
    const parts = [];
    if (att.documents) parts.push(`${att.documents} doc(s)`);
    if (att.claims) parts.push(`${att.claims} claim(s)`);
    if (att.document_urls) parts.push(`${att.document_urls} URL(s)`);
    if (att.paperless_links) parts.push(`${att.paperless_links} Paperless`);
    return parts.length ? parts.join(', ') : '—';
  }
  const value = snapshot[field];
  return value == null || value === '' ? '—' : String(value);
}

export function buildResolutionsPayload(decisions) {
  const payload = {};
  if (!decisions) return payload;
  const entries = decisions instanceof Map ? Array.from(decisions.entries()) : Object.entries(decisions);
  for (const [rowKey, dec] of entries) {
    if (!dec) continue;
    const key = String(rowKey);
    if (dec.action === 'keep_existing' || dec.action === 'keep_both') {
      payload[key] = { action: dec.action };
    } else if (dec.action === 'overwrite') {
      payload[key] = { action: 'overwrite', target_id: dec.targetId };
    } else if (dec.action === 'merge') {
      const fields = Array.from(dec.fields || []);
      if (!fields.length) {
        payload[key] = { action: 'keep_existing' };
      } else {
        payload[key] = { action: 'merge', target_id: dec.targetId, fields };
      }
    }
  }
  return payload;
}

function resetCsvFileInput() {
  const input = document.getElementById('csvFileInput');
  if (input) input.value = '';
}

export function closeImportMergeModal() {
  pendingImportState = null;
  document.getElementById('importMergeModal')?.classList.remove('active');
  resetCsvFileInput();
}

function updateImportMergeFooter() {
  const footerEl = document.getElementById('importMergeFooterSummary');
  if (!footerEl || !pendingImportState) return;
  const { preview, decisions } = pendingImportState;
  let add = Number(preview.new_count) || 0;
  let update = 0;
  let skip = 0;
  for (const dec of decisions.values()) {
    if (dec.action === 'keep_both') add += 1;
    else if (dec.action === 'overwrite') update += 1;
    else if (dec.action === 'merge') {
      if (dec.fields && dec.fields.size > 0) update += 1;
      else skip += 1;
    } else {
      skip += 1;
    }
  }
  footerEl.textContent = tr(
    'messages.import_merge_footer_summary',
    `Will add ${add}, update ${update}, skip ${skip}`,
    { add, update, skip },
  );
}

function renderImportMergeModal() {
  const modal = document.getElementById('importMergeModal');
  const summaryEl = document.getElementById('importMergeSummary');
  const errorsSection = document.getElementById('importMergeErrorsSection');
  const errorsSummary = document.getElementById('importMergeErrorsSummary');
  const errorsList = document.getElementById('importMergeErrorsList');
  const listEl = document.getElementById('importMergeList');
  if (!modal || !listEl || !pendingImportState) return;

  const { preview, decisions, isZip } = pendingImportState;
  const allFieldOrder = isZip ? BACKUP_MERGE_FIELD_ORDER : CSV_MERGE_FIELD_ORDER;

  const bulkOverwriteBtn = document.getElementById('importBulkOverwriteBtn');
  if (bulkOverwriteBtn) {
    bulkOverwriteBtn.hidden = !preview.existing_duplicate_count;
  }

  if (summaryEl) {
    summaryEl.textContent = tr(
      'messages.import_merge_summary',
      `${preview.new_count} new, ${preview.conflict_count} duplicate(s), ${preview.error_count} error(s)`,
      { newCount: preview.new_count, conflicts: preview.conflict_count, errors: preview.error_count },
    );
  }

  if (errorsSection && errorsSummary && errorsList) {
    const errs = Array.isArray(preview.errors) ? preview.errors : [];
    errorsList.textContent = '';
    if (errs.length) {
      errorsSection.hidden = false;
      errorsSummary.textContent = tr(
        'messages.import_merge_errors_heading',
        `${preview.error_count} row(s) have validation errors and will be skipped`,
        { count: preview.error_count },
      );
      errs.forEach((errItem) => {
        const li = document.createElement('li');
        const msg = Array.isArray(errItem.errors) ? errItem.errors.join(' ') : String(errItem.errors || '');
        li.textContent = `Row ${errItem.row}: ${msg}`;
        errorsList.appendChild(li);
      });
    } else {
      errorsSection.hidden = true;
    }
  }

  listEl.textContent = '';
  (preview.conflicts || []).forEach((conflict) => {
    const dec = decisions.get(conflict.row);
    const isExisting = conflict.conflict_type === 'existing';
    const diffFields = Array.isArray(conflict.differing_fields) ? conflict.differing_fields : [];

    const card = document.createElement('div');
    card.className = 'import-merge-card';
    card.dataset.row = String(conflict.row);

    const header = document.createElement('div');
    header.className = 'import-merge-card-header';
    const titleWrap = document.createElement('div');
    titleWrap.className = 'import-merge-card-title';
    const titleEl = document.createElement('strong');
    titleEl.textContent = conflict.product_name || '—';
    const dateEl = document.createElement('span');
    dateEl.className = 'import-merge-date';
    dateEl.textContent = conflict.purchase_date ? `(${conflict.purchase_date} · #${conflict.row})` : `(#${conflict.row})`;
    titleWrap.append(titleEl, dateEl);

    const badge = document.createElement('span');
    if (!isExisting) {
      badge.className = 'import-merge-badge import-merge-badge-intra';
      badge.textContent = tr(
        'messages.import_merge_intra_file',
        `Duplicate of row ${conflict.earlier_row} in file`,
        { row: conflict.earlier_row },
      );
    } else if (conflict.identical) {
      badge.className = 'import-merge-badge import-merge-badge-identical';
      badge.textContent = tr('messages.import_merge_identical', 'Identical to existing');
    } else {
      badge.className = 'import-merge-badge';
      badge.textContent = tr('messages.import_merge_matches_existing', 'Matches existing warranty');
    }
    header.append(titleWrap, badge);
    card.appendChild(header);

    const actionsBar = document.createElement('div');
    actionsBar.className = 'import-merge-actions';
    const actionOptions = isExisting
      ? [
          { value: 'keep_existing', label: tr('actions.keep_existing', 'Keep existing') },
          { value: 'overwrite', label: tr('actions.overwrite_existing', 'Overwrite existing') },
          ...(diffFields.length ? [{ value: 'merge', label: tr('actions.choose_fields', 'Choose fields') }] : []),
          { value: 'keep_both', label: tr('actions.keep_both', 'Keep both') },
        ]
      : [
          { value: 'keep_existing', label: tr('actions.skip_duplicate', 'Skip duplicate') },
          { value: 'keep_both', label: tr('actions.keep_both', 'Keep both') },
        ];

    actionOptions.forEach((opt) => {
      const pill = document.createElement('label');
      pill.className = `import-merge-action-pill${dec.action === opt.value ? ' active' : ''}`;
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = `importConflictAction_${conflict.row}`;
      radio.value = opt.value;
      radio.checked = dec.action === opt.value;
      radio.addEventListener('change', () => {
        dec.action = opt.value;
        if (opt.value === 'keep_existing') dec.fields = new Set();
        else if (opt.value === 'overwrite') dec.fields = new Set(diffFields);
        else if (opt.value === 'merge' && dec.fields.size === 0 && diffFields.length) {
          dec.fields = new Set(diffFields);
        }
        renderImportMergeModal();
      });
      const text = document.createElement('span');
      text.textContent = opt.label;
      pill.append(radio, text);
      actionsBar.appendChild(pill);
    });
    card.appendChild(actionsBar);

    const fieldsToShow = dec.showAll ? allFieldOrder : diffFields;
    if (fieldsToShow.length > 0) {
      const wrap = document.createElement('div');
      wrap.className = 'import-merge-table-wrap';
      const table = document.createElement('table');
      table.className = 'import-merge-table';

      const thead = document.createElement('thead');
      const headRow = document.createElement('tr');
      const thField = document.createElement('th');
      thField.className = 'import-merge-col-field';
      thField.textContent = tr('messages.import_merge_field_col', 'Field');
      const thLeft = document.createElement('th');
      thLeft.className = 'import-merge-col-side';
      thLeft.textContent = isExisting
        ? tr('messages.import_merge_existing_col', 'Existing (current)')
        : `Row #${conflict.earlier_row}`;
      const thRight = document.createElement('th');
      thRight.className = 'import-merge-col-side';
      thRight.textContent = isExisting
        ? tr('messages.import_merge_incoming_col', 'Incoming (import)')
        : `Row #${conflict.row}`;
      headRow.append(thField, thLeft, thRight);
      thead.appendChild(headRow);
      table.appendChild(thead);

      const tbody = document.createElement('tbody');
      fieldsToShow.forEach((field) => {
        const trEl = document.createElement('tr');
        const tdField = document.createElement('td');
        tdField.className = 'import-merge-col-field';
        tdField.textContent = mergeFieldLabel(field);

        const isDiff = diffFields.includes(field);
        const takeIncoming = isExisting && (
          dec.action === 'overwrite' || (dec.action === 'merge' && dec.fields.has(field))
        );
        const takeExisting = isExisting && (
          dec.action === 'keep_existing' || (dec.action === 'merge' && !dec.fields.has(field))
        );

        const makeSideCell = (side) => {
          const td = document.createElement('td');
          td.className = 'import-merge-col-side';
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'import-merge-choice';
          const isSelected = side === 'left' ? takeExisting : takeIncoming;
          const isMuted = isExisting && dec.action !== 'keep_both' && !isSelected;
          if (isSelected) btn.classList.add('selected');
          if (isMuted) btn.classList.add('muted');
          btn.disabled = !isExisting || !isDiff;
          const marker = document.createElement('span');
          marker.className = 'import-merge-choice-marker';
          marker.textContent = isSelected ? '✓' : '';
          const valSpan = document.createElement('span');
          valSpan.className = 'import-merge-choice-text';
          valSpan.textContent = formatImportFieldValue(field, side === 'left' ? conflict.existing : conflict.incoming);
          btn.append(marker, valSpan);

          if (isExisting && isDiff) {
            btn.addEventListener('click', () => {
              if (dec.action === 'overwrite') {
                dec.fields = new Set(diffFields);
              } else if (dec.action !== 'merge') {
                dec.fields = new Set();
              }
              dec.action = 'merge';
              if (side === 'right') dec.fields.add(field);
              else dec.fields.delete(field);
              renderImportMergeModal();
            });
          }
          td.appendChild(btn);
          return td;
        };

        trEl.append(tdField, makeSideCell('left'), makeSideCell('right'));
        tbody.appendChild(trEl);
      });
      table.appendChild(tbody);
      wrap.appendChild(table);
      card.appendChild(wrap);
    }

    const noteBar = document.createElement('div');
    noteBar.className = 'import-merge-card-note';
    const noteText = document.createElement('span');
    if (conflict.identical) {
      noteText.textContent = tr('messages.import_merge_identical', 'Identical to existing');
    } else {
      noteText.textContent = '';
    }
    const toggleBtn = document.createElement('button');
    toggleBtn.type = 'button';
    toggleBtn.className = 'import-merge-toggle-fields';
    toggleBtn.textContent = dec.showAll
      ? tr('actions.show_differences_only', 'Show differences only')
      : tr('actions.show_all_fields', 'Show all fields');
    toggleBtn.addEventListener('click', () => {
      dec.showAll = !dec.showAll;
      renderImportMergeModal();
    });
    noteBar.append(noteText, toggleBtn);
    card.appendChild(noteBar);

    listEl.appendChild(card);
  });

  updateImportMergeFooter();
  bindImportMergeModalButtons();
}

function applyBulkImportAction(action) {
  if (!pendingImportState) return;
  const { preview, decisions } = pendingImportState;
  (preview.conflicts || []).forEach((conflict) => {
    const dec = decisions.get(conflict.row);
    if (!dec) return;
    if (conflict.conflict_type === 'existing') {
      dec.action = action;
      dec.fields = action === 'overwrite' ? new Set(conflict.differing_fields || []) : new Set();
    } else {
      dec.action = action === 'keep_both' ? 'keep_both' : 'keep_existing';
      dec.fields = new Set();
    }
  });
  renderImportMergeModal();
}

function bindImportMergeModalButtons() {
  const bindOnce = (id, fn) => {
    const node = document.getElementById(id);
    if (!node || node._importMergeBound) return;
    node._importMergeBound = true;
    node.addEventListener('click', fn);
  };
  bindOnce('importBulkKeepExistingBtn', () => applyBulkImportAction('keep_existing'));
  bindOnce('importBulkOverwriteBtn', () => applyBulkImportAction('overwrite'));
  bindOnce('importBulkKeepBothBtn', () => applyBulkImportAction('keep_both'));
  bindOnce('importMergeConfirmBtn', async () => {
    if (!pendingImportState) return;
    const { blob, filename, isZip, decisions } = pendingImportState;
    const resolutions = buildResolutionsPayload(decisions);
    closeImportMergeModal();
    await executeImportUpload(blob, filename, isZip, resolutions);
  });
}

async function executeImportUpload(blob, filename, isZip, resolutions = null) {
  showLoadingSpinner();
  const formData = new FormData();
  formData.append(isZip ? 'backup_file' : 'csv_file', blob, filename);
  if (resolutions && Object.keys(resolutions).length > 0) {
    formData.append('resolutions', JSON.stringify(resolutions));
  }
  try {
    const token = localStorage.getItem('auth_token');
    if (!token) throw new Error('Authentication required');
    const res = await fetch(isZip ? '/api/warranties/import/backup' : '/api/warranties/import', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: formData,
    });
    const result = await res.json().catch(() => ({}));
    hideLoadingSpinner();
    if (!res.ok) {
      if (res.status === 413 && !result.error) {
        return showToast(tr('messages.file_too_large', 'File is too large'), 'error');
      }
      const errDetail = result.error || `HTTP ${res.status}`;
      return showToast(result.error || tr('messages.import_failed', `Import failed: ${errDetail}`, { error: errDetail }), 'error');
    }
    const imported = Number(result.imported_count ?? result.success_count) || 0;
    const updated = Number(result.updated_count) || 0;
    const skipped = Number(result.skipped_count) || 0;
    const failure = Number(result.failure_count) || 0;
    const baseMsg = (updated > 0 || skipped > 0)
      ? tr(
          'messages.import_merge_result',
          `${imported} imported, ${updated} updated, ${skipped} skipped, ${failure} failed.`,
          { imported, updated, skipped, failure },
        )
      : tr(
          'messages.import_success',
          `${result.success_count} warranties imported. ${result.failure_count} failed.`,
          { success: result.success_count, failure: result.failure_count },
        );
    const skippedCount = Number(result.skipped_documents) || 0;
    if (isZip && skippedCount > 0) {
      const skippedMsg = tr('messages.backup_documents_skipped', `${skippedCount} documents or links skipped.`, { count: skippedCount });
      showToast(`${baseMsg} ${skippedMsg}`, 'warning');
    } else {
      showToast(baseMsg, 'success');
    }
    await loadTags(true);
    await loadWarranties(true);
  } catch (error) {
    hideLoadingSpinner();
    console.error('[importExport] Import error', error);
    const errDetail = error?.message || tr('messages.import_error_details', 'An error occurred during import.');
    showToast(tr('messages.import_failed', `Import failed: ${errDetail}`, { error: errDetail }), 'error');
  } finally {
    resetCsvFileInput();
  }
}

export async function handleImport(file) {
  if (!file) return showToast(tr('messages.no_file_selected', 'No file selected'), 'warning');
  const isZip = file.name.toLowerCase().endsWith('.zip');
  if (!isZip && !file.name.toLowerCase().endsWith('.csv')) return showToast(tr('messages.invalid_file_type', 'Invalid file type'), 'error');

  showLoadingSpinner();
  try {
    const token = localStorage.getItem('auth_token');
    if (!token) throw new Error('Authentication required');
    const blob = new Blob([await file.arrayBuffer()], { type: file.type || (isZip ? 'application/zip' : 'text/csv') });
    const previewForm = new FormData();
    previewForm.append(isZip ? 'backup_file' : 'csv_file', blob, file.name);
    const previewRes = await fetch('/api/warranties/import/preview', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: previewForm,
    });
    const preview = await previewRes.json().catch(() => ({}));
    hideLoadingSpinner();

    if (!previewRes.ok) {
      resetCsvFileInput();
      if (previewRes.status === 413 && !preview.error) {
        return showToast(tr('messages.file_too_large', 'File is too large'), 'error');
      }
      const errDetail = preview.error || `HTTP ${previewRes.status}`;
      return showToast(preview.error || tr('messages.import_failed', `Import failed: ${errDetail}`, { error: errDetail }), 'error');
    }

    const modal = document.getElementById('importMergeModal');
    if (!preview.conflict_count || !modal) {
      await executeImportUpload(blob, file.name, isZip, null);
      return;
    }

    const decisions = new Map();
    (preview.conflicts || []).forEach((conflict) => {
      decisions.set(conflict.row, {
        action: 'keep_existing',
        targetId: conflict.existing_warranty_id || null,
        fields: new Set(),
        showAll: false,
      });
    });

    pendingImportState = { blob, filename: file.name, isZip, preview, decisions };
    renderImportMergeModal();
    modal.classList.add('active');
  } catch (error) {
    hideLoadingSpinner();
    resetCsvFileInput();
    console.error('[importExport] Import preview error', error);
    const errDetail = error?.message || tr('messages.import_error_details', 'An error occurred during import.');
    showToast(tr('messages.import_failed', `Import failed: ${errDetail}`, { error: errDetail }), 'error');
  }
}

if (typeof window !== 'undefined') {
  window.exportWarranties = exportWarranties;
  window.exportBackupZip = exportBackupZip;
  window.exportSingleWarranty = exportSingleWarranty;
  window.showWarrantyQr = showWarrantyQr;
  window.downloadWarrantyQr = downloadWarrantyQr;
  window.copyWarrantyQrLink = copyWarrantyQrLink;
  window.closeQrModal = closeQrModal;
  window.openQrScannerModal = openQrScannerModal;
  window.closeQrScannerModal = closeQrScannerModal;
  window.closeImportMergeModal = closeImportMergeModal;
  window.handleImport = handleImport;
}
