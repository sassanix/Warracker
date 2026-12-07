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
let qrRequestSeq = 0;

function revokeCurrentQrUrl() {
  if (currentQrObjectUrl) {
    URL.revokeObjectURL(currentQrObjectUrl);
    currentQrObjectUrl = null;
  }
}

export async function showWarrantyQr(warrantyId) {
  const id = Number.parseInt(warrantyId, 10);
  if (!Number.isFinite(id)) return;
  const modal = document.getElementById('qrModal');
  const img = document.getElementById('qrCodeImage');
  const link = document.getElementById('qrCodeLink');
  if (!modal || !img || !link) return;

  const mySeq = ++qrRequestSeq;
  revokeCurrentQrUrl();
  img.removeAttribute('src');
  const fallbackLink = `${window.location.origin}/index.html?warranty=${id}`;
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
      link.textContent = headerLink;
      link.href = headerLink;
    }
    currentQrObjectUrl = URL.createObjectURL(blob);
    img.src = currentQrObjectUrl;
  } catch (error) {
    if (mySeq !== qrRequestSeq) return;
    console.error('[importExport] QR code error', error);
    showToast(tr('messages.export_failed', 'Export failed'), 'error');
  }
}

export function closeQrModal() {
  qrRequestSeq += 1;
  revokeCurrentQrUrl();
  document.getElementById('qrCodeImage')?.removeAttribute('src');
  document.getElementById('qrModal')?.classList.remove('active');
}

export async function handleImport(file) {
  if (!file) return showToast(tr('messages.no_file_selected', 'No file selected'), 'warning');
  const isZip = file.name.toLowerCase().endsWith('.zip');
  if (!isZip && !file.name.toLowerCase().endsWith('.csv')) return showToast(tr('messages.invalid_file_type', 'Invalid file type'), 'error');
  showLoadingSpinner();
  const formData = new FormData();
  formData.append(isZip ? 'backup_file' : 'csv_file', file);
  try {
    const token = localStorage.getItem('auth_token');
    if (!token) throw new Error('Authentication required');
    const res = await fetch(isZip ? '/api/warranties/import/backup' : '/api/warranties/import', { method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: formData });
    const result = await res.json().catch(() => ({}));
    hideLoadingSpinner();
    if (!res.ok) {
      if (res.status === 413 && !result.error) {
        return showToast(tr('messages.file_too_large', 'File is too large'), 'error');
      }
      const errDetail = result.error || `HTTP ${res.status}`;
      return showToast(result.error || tr('messages.import_failed', `Import failed: ${errDetail}`, { error: errDetail }), 'error');
    }
    const baseMsg = tr('messages.import_success', `${result.success_count} warranties imported. ${result.failure_count} failed.`, { success: result.success_count, failure: result.failure_count });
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
    const input = document.getElementById('csvFileInput');
    if (input) input.value = '';
  }
}

if (typeof window !== 'undefined') {
  window.exportWarranties = exportWarranties;
  window.exportBackupZip = exportBackupZip;
  window.exportSingleWarranty = exportSingleWarranty;
  window.showWarrantyQr = showWarrantyQr;
  window.closeQrModal = closeQrModal;
  window.handleImport = handleImport;
}
