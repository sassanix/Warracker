import authService from '../services/authService.js';
import { el, escapeHtml, showToast, tr } from './ui.js';
import { loadWarranties } from '../controllers/warrantyListController.js';
import { getIsGlobalView, getUserPreferencePrefix, setUserPreferencePrefix } from '../store.js';

let paperlessNgxEnabled = false;
let paperlessStatusPromise = null;
let paperlessStatusChecked = false;
let paperlessBrowserBound = false;

export function isPaperlessEnabled() {
  return Boolean(paperlessNgxEnabled || (typeof window !== 'undefined' && window.paperlessNgxEnabled));
}

const browserState = {
  isOpen: false,
  documentType: null,
  mode: 'add',
  currentPage: 1,
  totalPages: 1,
  searchQuery: '',
  documents: [],
  selectedDocument: null,
};

const DOC_FIELD_MAP = {
  productPhoto: 'paperless_photo_id',
  invoice: 'paperless_invoice_id',
  manual: 'paperless_manual_id',
  otherDocument: 'paperless_other_id',
};

const SAFE_INLINE_BLOB_MIME_TYPES = new Set([
  'application/pdf',
  'image/png',
  'image/jpeg',
  'image/webp',
  'image/gif',
  'text/plain',
]);

const cap = (s = '') => s.charAt(0).toUpperCase() + s.slice(1);
const getAuthToken = () => authService.getToken() || localStorage.getItem('auth_token');
const authHeaders = (token, json = true) =>
  json ? { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' } : { Authorization: `Bearer ${token}` };

function resolvePreferencePrefix() {
  let prefix = getUserPreferencePrefix();
  if (prefix) return prefix;
  prefix = authService.getCurrentUser?.()?.is_admin ? 'admin_' : 'user_';
  setUserPreferencePrefix(prefix);
  return prefix;
}

const getSelectionInputId = (docType) =>
  docType.startsWith('edit_') ? `selectedEditPaperless${cap(docType.slice(5))}` : `selectedPaperless${cap(docType)}`;

const getSelectionDisplayId = (docType) =>
  docType.startsWith('edit_') ? `selectedEdit${cap(docType.slice(5))}FromPaperless` : `selected${cap(docType)}FromPaperless`;

export function showPaperlessUploadLoading(documentType) {
  let overlay = document.getElementById('paperless-upload-overlay');
  if (overlay) {
    overlay.style.display = 'flex';
    return;
  }
  overlay = el('div');
  overlay.id = 'paperless-upload-overlay';
  const modal = el('div', 'paperless-upload-modal');
  const content = el('div', 'paperless-upload-content');
  const status = el('p', null, tr('paperless.uploading', `Uploading ${documentType}`, { documentType }));
  status.id = 'paperless-upload-status';
  const progress = el('div', 'paperless-upload-progress');
  const bar = el('div', 'paperless-upload-progress-bar');
  bar.id = 'paperless-progress-bar';
  progress.appendChild(bar);
  content.append(
    el('div', 'paperless-upload-spinner'),
    el('h3', null, tr('paperless.uploading_documents', 'Uploading documents...')),
    status,
    progress,
  );
  modal.appendChild(content);
  overlay.appendChild(modal);
  document.body.appendChild(overlay);
}

export function updatePaperlessUploadStatus(message, isProcessing = false) {
  const statusEl = document.getElementById('paperless-upload-status');
  const progressBar = document.getElementById('paperless-progress-bar');
  if (statusEl) statusEl.textContent = message;
  if (progressBar) progressBar.classList.toggle('processing', isProcessing);
}

export function hidePaperlessUploadLoading() {
  const overlay = document.getElementById('paperless-upload-overlay');
  if (!overlay) return;
  document.getElementById('paperless-progress-bar')?.classList.remove('processing');
  overlay.remove();
}

export async function checkPaperlessNgxStatus(force = false) {
  if (!force && paperlessStatusChecked) return paperlessNgxEnabled;
  if (!force && paperlessStatusPromise) return paperlessStatusPromise;
  const runCheck = (async () => {
    try {
      const token = getAuthToken();
      if (!token) return false;
      const headers = authHeaders(token);
      for (const endpoint of ['/api/paperless/status', '/api/admin/settings']) {
        const res = await fetch(endpoint, { headers });
        if (!res.ok) continue;
        const data = await res.json();
        paperlessNgxEnabled = data.paperless_enabled === 'true' || data.paperless_enabled === true;
        paperlessStatusChecked = true;
        window.paperlessNgxEnabled = paperlessNgxEnabled;
        return paperlessNgxEnabled;
      }
      return false;
    } catch (error) {
      console.error('[paperless] Failed to check status', error);
      return false;
    } finally {
      if (paperlessStatusPromise === runCheck) paperlessStatusPromise = null;
    }
  })();
  paperlessStatusPromise = runCheck;
  return runCheck;
}

export async function initPaperlessIntegration() {
  const isEnabled = await checkPaperlessNgxStatus();
  const display = isEnabled ? 'block' : 'none';
  for (const type of ['invoice', 'manual']) {
    for (const id of [`${type}StorageSelection`, `edit${cap(type)}StorageSelection`]) {
      const node = document.getElementById(id);
      if (node) node.style.display = display;
    }
  }
  const infoAlert = document.getElementById('paperlessInfoAlert');
  if (infoAlert) infoAlert.style.display = display;
  togglePaperlessBrowseSections();
}

export function getStorageOption(documentType, isEdit = false) {
  if (!['invoice', 'manual'].includes(documentType)) return 'local';
  const name = isEdit ? `edit${cap(documentType)}Storage` : `${documentType}Storage`;
  return document.querySelector(`input[name="${name}"]:checked`)?.value || 'local';
}

async function uploadToPaperlessNgx(file, documentType, productName) {
  try {
    const token = getAuthToken();
    if (!token) throw new Error('Authentication token not available');
    showPaperlessUploadLoading(documentType);

    const formData = new FormData();
    formData.append('file', file);
    formData.append('document_type', documentType);
    formData.append('title', productName ? `${productName} - ${cap(documentType)}` : `Warracker ${documentType} - ${file.name}`);
    formData.append('tags', `warracker,${documentType}`);

    updatePaperlessUploadStatus(tr('paperless.uploading_to_server', 'Uploading file to Paperless-ngx...'));
    const res = await fetch('/api/paperless/upload', { method: 'POST', headers: authHeaders(token, false), body: formData });
    if (!res.ok) {
      let msg = tr('paperless.upload_failed', 'Failed to upload to Paperless-ngx');
      try {
        msg = (await res.json()).error || msg;
      } catch {
        msg = `HTTP ${res.status}: ${res.statusText}`;
      }
      hidePaperlessUploadLoading();
      throw new Error(msg);
    }
    const result = await res.json();
    updatePaperlessUploadStatus(
      result.document_id
        ? tr('paperless.upload_complete', 'Document uploaded and ready!')
        : tr('paperless.upload_processing', 'Document uploaded, processing...'),
      !result.document_id,
    );
    return { success: true, document_id: result.document_id, message: result.message, error: result.error };
  } catch (error) {
    console.error('[paperless] Upload error', error);
    hidePaperlessUploadLoading();
    return { success: false, error: error.message };
  }
}

async function processUploads(formData, isEdit) {
  if (!paperlessNgxEnabled) return {};
  const uploads = {};
  for (const docType of ['invoice', 'manual']) {
    const storage = isEdit ? getStorageOption(docType, true) : (formData.get(`${docType}Storage`) || 'local');
    const file = document.getElementById(isEdit ? `edit${cap(docType)}` : docType)?.files?.[0];
    if (storage !== 'paperless' || !file) continue;

    const result = await uploadToPaperlessNgx(file, docType, formData.get('product_name'));
    const isDuplicate = result.error?.includes('duplicate');
    if (!result.success && !(isDuplicate && result.document_id)) {
      throw new Error(result.error || 'Failed to upload document to Paperless-ngx');
    }
    const dbField = DOC_FIELD_MAP[docType];
    if (dbField && result.document_id) {
      uploads[dbField] = result.document_id;
      hidePaperlessUploadLoading();
      if (isDuplicate) {
        showToast(tr('paperless.duplicate_linked', 'Duplicate document detected in Paperless-ngx. Linked to existing document.'), 'info');
      }
    } else if (dbField) {
      updatePaperlessUploadStatus(tr('paperless.processing_search', 'Document processing, searching for link...'), true);
    }
    formData.delete(docType);
  }
  return uploads;
}

export const processPaperlessUploads = (formData) => processUploads(formData, false);
export const processEditPaperlessUploads = (formData) => processUploads(formData, true);

async function debugPaperlessConfiguration() {
  try {
    const token = getAuthToken();
    if (!token) return null;
    const res = await fetch('/api/paperless/debug', { headers: authHeaders(token) });
    return res.ok ? res.json() : null;
  } catch (error) {
    console.error('[paperless] debug failed', error);
    return null;
  }
}

async function getUserPaperlessViewPreference(warrantyContext = null) {
  const local = localStorage.getItem(`${resolvePreferencePrefix()}paperlessViewInApp`);
  const currentUser = authService.getCurrentUser?.();
  if (warrantyContext && getIsGlobalView() && currentUser && warrantyContext.user_id && warrantyContext.user_id !== currentUser.id) {
    return true;
  }
  if (local !== null) return local === 'true';
  try {
    const token = getAuthToken();
    if (!token) return false;
    const res = await fetch('/api/auth/preferences', { headers: authHeaders(token, false) });
    return res.ok ? Boolean((await res.json()).paperless_view_in_app) : false;
  } catch {
    return false;
  }
}

function extractFilenameFromResponse(response, fallbackName) {
  const cd = response?.headers?.get?.('Content-Disposition') || '';
  const utf8 = cd.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
  if (utf8) {
    try { return decodeURIComponent(utf8[1].trim()); } catch {}
  }
  const plain = cd.match(/filename\s*=\s*"?([^";]+)"?/i);
  return plain?.[1] ? plain[1].trim() : fallbackName;
}

function isSafeHttpUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

function openExternalTab(url, blockedMsg, { external = false } = {}) {
  if (external) {
    window.open(url, '_blank', 'noopener,noreferrer');
    return;
  }
  const win = window.open(url, '_blank');
  if (win) {
    try { win.opener = null; } catch {}
  } else {
    showToast(blockedMsg, 'warning');
  }
}

export async function openPaperlessDocument(paperlessId, warrantyContext = null) {
  try {
    const debugInfo = await debugPaperlessConfiguration();
    if (debugInfo && (!debugInfo.paperless_enabled || debugInfo.paperless_enabled === 'false')) {
      showToast(tr('paperless.disabled', 'Paperless-ngx integration is not enabled'), 'error');
      return;
    }
    const token = getAuthToken();
    if (!token) {
      showToast(tr('messages.authentication_required', 'Authentication required'), 'error');
      return;
    }
    if (await getUserPaperlessViewPreference(warrantyContext)) {
      // Fetch with Authorization header and open a blob URL (never pass token in URL, AUTH-02).
      const res = await fetch(`/api/paperless-file/${paperlessId}`, { headers: authHeaders(token, false) });
      if (!res.ok) throw new Error('Failed to open document');
      const blob = await res.blob();
      const mimeType = (blob.type || '').split(';')[0].trim().toLowerCase();
      if (SAFE_INLINE_BLOB_MIME_TYPES.has(mimeType)) {
        const blobUrl = window.URL.createObjectURL(blob);
        openExternalTab(blobUrl, tr('paperless.popup_blocked', 'Please allow popups to view documents'));
        setTimeout(() => window.URL.revokeObjectURL(blobUrl), 10000);
      } else {
        // Force download for non-allowlisted MIME types so active content never executes in a same-origin tab.
        const blobUrl = window.URL.createObjectURL(new Blob([blob], { type: 'application/octet-stream' }));
        const link = el('a');
        link.style.display = 'none';
        link.href = blobUrl;
        link.download = extractFilenameFromResponse(res, `document-${paperlessId}`);
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => window.URL.revokeObjectURL(blobUrl), 10000);
      }
      return;
    }
    const res = await fetch('/api/paperless/url', { headers: authHeaders(token, false) });
    if (!res.ok) throw new Error('Failed to get Paperless-ngx URL');
    const result = await res.json();
    if (!result.success) throw new Error(result.message || 'Failed to get Paperless-ngx URL');
    const docUrl = `${result.url.replace(/\/$/, '')}/documents/${paperlessId}/details`;
    if (!isSafeHttpUrl(docUrl)) {
      throw new Error('Invalid Paperless-ngx URL');
    }
    openExternalTab(
      docUrl,
      tr('paperless.popup_blocked', 'Please allow popups to view documents in Paperless-ngx'),
      { external: true },
    );
  } catch (error) {
    console.error('[paperless] openPaperlessDocument failed', error);
    showToast(error.message || 'Error opening document', 'error');
  }
}

export async function autoLinkRecentDocuments(warrantyId, documentTypes = ['invoice', 'manual'], maxRetries = 10, retryDelay = 10000, fileInfo = {}) {
  const token = getAuthToken();
  if (!token) return;
  let attempt = 0;
  const retryOrHide = () => (attempt < maxRetries ? setTimeout(tryLinking, retryDelay) : hidePaperlessUploadLoading());
  const tryLinking = async () => {
    attempt += 1;
    try {
      const debugInfo = await debugPaperlessConfiguration();
      if (!debugInfo?.paperless_enabled) return;
      const headers = authHeaders(token);
      const linked = [];
      const oneDayAgo = Date.now() - 86400000;
      for (const [docType, filename] of Object.entries(fileInfo)) {
        if (!documentTypes.includes(docType)) continue;
        const baseName = filename.replace(/\.[^/.]+$/, '');
        for (const query of [filename, baseName, `"${filename}"`, `"${baseName}"`, `Warracker ${docType} - ${baseName}`]) {
          const res = await fetch(`/api/paperless/search?ordering=-created&query=${encodeURIComponent(query)}`, { headers });
          if (!res.ok) continue;
          const recent = ((await res.json()).results || []).filter((doc) => {
            const ts = Date.parse(doc.created);
            return Number.isNaN(ts) || ts > oneDayAgo;
          });
          if (recent.length) {
            linked.push(...recent.map((doc) => ({ docType, document_id: doc.id })));
            break;
          }
        }
      }
      if (!linked.length) return retryOrHide();
      const res = await fetch('/api/paperless/link-documents', {
        method: 'POST',
        headers,
        body: JSON.stringify({ warranty_id: warrantyId, documents: linked }),
      });
      if (!res.ok) throw new Error(await res.text());
      hidePaperlessUploadLoading();
      showToast(tr('paperless.documents_linked', 'Documents linked successfully'), 'success');
      await loadWarranties(true);
      setTimeout(() => loadSecureImages(), 200);
    } catch (error) {
      console.error('[paperless] autoLink failed', error);
      retryOrHide();
    }
  };
  tryLinking();
}

function bindPaperlessBrowserListeners() {
  if (paperlessBrowserBound) return;
  const modal = document.getElementById('paperlessBrowserModal');
  if (!modal) return;
  paperlessBrowserBound = true;

  modal.addEventListener('click', (e) => { if (e.target === modal) closePaperlessBrowser(); });
  modal.querySelector('.close-btn')?.addEventListener('click', closePaperlessBrowser);
  modal.querySelector('.modal-footer .btn-secondary')?.addEventListener('click', closePaperlessBrowser);

  const searchInput = document.getElementById('paperlessSearchInput');
  const typeFilter = document.getElementById('paperlessTypeFilter');
  const tagFilter = document.getElementById('paperlessTagFilter');
  const runSearch = () => fetchPaperlessDocuments(1, (searchInput?.value || '').trim());

  if (searchInput) {
    let timer;
    searchInput.addEventListener('keypress', (e) => { if (e.key === 'Enter') runSearch(); });
    searchInput.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(runSearch, 500); });
  }
  typeFilter?.addEventListener('change', runSearch);
  tagFilter?.addEventListener('change', runSearch);
  document.getElementById('paperlessSearchBtn')?.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); runSearch(); });
  document.getElementById('paperlessShowAllBtn')?.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    [searchInput, typeFilter, tagFilter].forEach((node) => { if (node) node.value = ''; });
    browserState.searchQuery = '';
    fetchPaperlessDocuments(1, '');
  });
}

export function openPaperlessBrowser(documentType) {
  bindPaperlessBrowserListeners();
  Object.assign(browserState, { documentType, mode: documentType.startsWith('edit_') ? 'edit' : 'add', currentPage: 1, searchQuery: '' });
  const modal = document.getElementById('paperlessBrowserModal');
  if (!modal) return;
  modal.classList.add('active');
  for (const id of ['paperlessSearchInput', 'paperlessTypeFilter', 'paperlessTagFilter']) {
    const node = document.getElementById(id);
    if (node) node.value = '';
  }
  const selectBtn = document.getElementById('selectPaperlessDocBtn');
  if (selectBtn) selectBtn.style.display = 'none';
  fetchPaperlessDocuments();
  loadPaperlessTags();
}

function closePaperlessBrowser() {
  document.getElementById('paperlessBrowserModal')?.classList.remove('active');
  browserState.selectedDocument = null;
  const selectBtn = document.getElementById('selectPaperlessDocBtn');
  if (selectBtn) selectBtn.style.display = 'none';
}

async function fetchPaperlessDocuments(page = 1, query = '') {
  const listEl = document.getElementById('paperlessDocumentsList');
  try {
    const token = getAuthToken();
    if (!token) throw new Error('Authentication required');
    renderLoading(listEl);
    const PAGE_SIZE = 25;
    const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
    browserState.searchQuery = query;
    if (query) params.append('query', query);
    const typeVal = document.getElementById('paperlessTypeFilter')?.value;
    const tagVal = document.getElementById('paperlessTagFilter')?.value;
    if (typeVal) params.append('document_type', typeVal);
    if (tagVal) params.append('tags__id__in', tagVal);

    const res = await fetch(`/api/paperless/search?${params.toString()}`, { headers: authHeaders(token) });
    if (!res.ok) throw new Error('Failed to fetch documents');
    const data = await res.json();
    browserState.currentPage = page;
    browserState.totalPages = Math.ceil((data.count || 0) / PAGE_SIZE) || 1;
    browserState.documents = data.results || [];
    renderDocumentsList(listEl, browserState.documents);
    updatePaperlessPagination();
  } catch (error) {
    console.error('[paperless] browse failed', error);
    renderError(listEl, error.message || 'Failed to load documents');
  }
}

async function loadPaperlessTags() {
  try {
    const token = getAuthToken();
    const tagFilter = document.getElementById('paperlessTagFilter');
    if (!token || !tagFilter) return;
    const res = await fetch('/api/paperless/tags', { headers: authHeaders(token) });
    if (!res.ok) return;
    const data = await res.json();
    tagFilter.innerHTML = `<option value="">${escapeHtml(tr('paperless.all_tags', 'All Tags'))}</option>`;
    for (const tag of data.results || []) {
      const opt = el('option', null, tag.name);
      opt.value = tag.id;
      tagFilter.appendChild(opt);
    }
  } catch (error) {
    console.error('[paperless] Failed to load tags', error);
  }
}

function selectPaperlessDocument(documentId) {
  document.querySelectorAll('.paperless-document-item').forEach((item) => item.classList.remove('selected'));
  const selectedItem = document.querySelector(`[data-id="${documentId}"]`);
  if (!selectedItem) return;
  selectedItem.classList.add('selected');
  const allDocs = browserState.documents.concat(window.currentPaperlessDocuments || []);
  const found = allDocs.find((d) => d.id === documentId);
  const titleEl = selectedItem.querySelector('.document-title');
  browserState.selectedDocument = found || { id: documentId, title: titleEl?.textContent || `Document #${documentId}` };
  const selectBtn = document.getElementById('selectPaperlessDocBtn');
  if (selectBtn) {
    selectBtn.style.display = 'inline-block';
    selectBtn.onclick = confirmPaperlessSelection;
  }
}

function confirmPaperlessSelection() {
  const doc = browserState.selectedDocument;
  if (!doc) return;
  const inputId = getSelectionInputId(browserState.documentType);
  let input = document.getElementById(inputId);
  if (!input) {
    input = el('input');
    input.type = 'hidden';
    input.id = inputId;
    input.name = inputId;
    document.body.appendChild(input);
  }
  input.value = doc.id;
  const display = document.getElementById(getSelectionDisplayId(browserState.documentType));
  if (display) {
    display.style.display = 'flex';
    const nameEl = display.querySelector('.selected-doc-name');
    if (nameEl) nameEl.textContent = doc.title || `Document #${doc.id}`;
  }
  closePaperlessBrowser();
}

export function clearPaperlessSelection(documentType) {
  const input = document.getElementById(getSelectionInputId(documentType));
  if (input) input.value = '';
  const display = document.getElementById(getSelectionDisplayId(documentType));
  if (display) display.style.display = 'none';
}

function changePage(direction) {
  const targetPage = browserState.currentPage + direction;
  if (targetPage < 1 || targetPage > browserState.totalPages) return;
  browserState.currentPage = targetPage;
  fetchPaperlessDocuments(targetPage, document.getElementById('paperlessSearchInput')?.value?.trim() || '');
}

function updatePaperlessPagination() {
  const div = document.getElementById('paperlessPagination');
  if (!div) return;
  if (browserState.totalPages <= 1) { div.style.display = 'none'; return; }
  div.style.display = 'flex';
  const prev = document.getElementById('prevPageBtn');
  const next = document.getElementById('nextPageBtn');
  const info = document.getElementById('pageInfo');
  if (prev) prev.disabled = browserState.currentPage <= 1;
  if (next) next.disabled = browserState.currentPage >= browserState.totalPages;
  if (info) {
    info.textContent = tr(
      'paperless.page_of',
      `Page ${browserState.currentPage} of ${browserState.totalPages}`,
      { current: browserState.currentPage, total: browserState.totalPages },
    );
  }
}

export function renderLoading(container) {
  if (!container) return;
  container.textContent = '';
  const wrap = el('div', 'loading-message');
  wrap.style.cssText = 'text-align:center;padding:40px';
  wrap.append(el('i', 'fas fa-spinner fa-spin'), document.createTextNode(' ' + tr('paperless.loading_documents', 'Loading documents...')));
  container.appendChild(wrap);
}

export function renderError(container, message) {
  if (!container) return;
  container.textContent = '';
  const wrap = el('div', 'no-documents-message');
  wrap.append(
    el('i', 'fas fa-exclamation-triangle'),
    el('h4', null, tr('errors.error', 'Error')),
    el('p', null, message || tr('paperless.failed_to_load', 'Failed to load documents')),
  );
  container.appendChild(wrap);
}

export function renderDocumentsList(container, documents = []) {
  if (!container) return;
  container.textContent = '';
  if (!Array.isArray(documents) || !documents.length) {
    const wrap = el('div', 'no-documents-message');
    wrap.append(
      el('i', 'fas fa-file-alt'),
      el('h4', null, tr('paperless.no_documents_found', 'No documents found')),
      el('p', null, tr('paperless.try_adjusting_filters', 'Try adjusting your search terms or filters.')),
    );
    container.appendChild(wrap);
    return;
  }
  const metaSpan = (icon, text) => {
    const s = el('span');
    s.append(el('i', `fas ${icon}`), document.createTextNode(' ' + text));
    return s;
  };
  for (const doc of documents) {
    const item = el('div', 'paperless-document-item');
    item.dataset.id = String(doc.id);
    item.addEventListener('click', () => (window.selectPaperlessDocument || selectPaperlessDocument)(doc.id));
    const meta = el('div', 'document-meta');
    meta.append(
      metaSpan('fa-calendar', doc.created ? new Date(doc.created).toLocaleDateString() : ''),
      metaSpan('fa-file', doc.mime_type || 'Unknown'),
    );
    if (doc.correspondent) meta.appendChild(metaSpan('fa-user', doc.correspondent));
    item.append(el('div', 'document-title', doc.title || ''), meta);
    if (Array.isArray(doc.tags) && doc.tags.length) {
      const tagsWrap = el('div', 'document-tags');
      doc.tags.forEach((tag) => tagsWrap.appendChild(el('span', 'document-tag', String(tag))));
      item.appendChild(tagsWrap);
    }
    container.appendChild(item);
  }
}

export function togglePaperlessBrowseSections() {
  document.querySelectorAll('.paperless-browse-section').forEach((s) => {
    s.style.display = paperlessNgxEnabled ? 'block' : 'none';
  });
}

// Bounded LRU blob-URL cache with deduplicated, concurrency-limited image fetching.
const imageCache = new Map();
const cachedBlobUrls = new Set();
const inFlightImageLoads = new Map();
const MAX_CACHED_IMAGES = 250;
const MAX_CONCURRENT_IMAGE_FETCHES = 4;
let activeImageFetches = 0;
let imageFetchQueue = [];
let imageFetchQueueHead = 0;
let secureImageObserver = null;

function runWithImageConcurrencyLimit(task) {
  return new Promise((resolve, reject) => {
    const start = () => {
      activeImageFetches += 1;
      Promise.resolve().then(task).then(resolve, reject).finally(() => {
        activeImageFetches -= 1;
        if (imageFetchQueueHead < imageFetchQueue.length) {
          const next = imageFetchQueue[imageFetchQueueHead++];
          if (imageFetchQueueHead > 64 && imageFetchQueueHead * 2 >= imageFetchQueue.length) {
            imageFetchQueue = imageFetchQueue.slice(imageFetchQueueHead);
            imageFetchQueueHead = 0;
          }
          next?.();
        } else if (imageFetchQueue.length) {
          imageFetchQueue = [];
          imageFetchQueueHead = 0;
        }
      });
    };
    if (activeImageFetches < MAX_CONCURRENT_IMAGE_FETCHES) start();
    else imageFetchQueue.push(start);
  });
}

function cacheImageBlobUrl(secureUrl, blobUrl) {
  imageCache.delete(secureUrl);
  imageCache.set(secureUrl, blobUrl);
  cachedBlobUrls.add(blobUrl);
  while (imageCache.size > MAX_CACHED_IMAGES) {
    const oldestKey = imageCache.keys().next().value;
    const oldestUrl = imageCache.get(oldestKey);
    imageCache.delete(oldestKey);
    if (oldestUrl) {
      cachedBlobUrls.delete(oldestUrl);
      try { URL.revokeObjectURL(oldestUrl); } catch {}
    }
  }
}

function fetchSecureImageBlobUrl(secureUrl, token) {
  if (imageCache.has(secureUrl)) {
    const existing = imageCache.get(secureUrl);
    imageCache.delete(secureUrl);
    imageCache.set(secureUrl, existing);
    return Promise.resolve(existing);
  }
  if (inFlightImageLoads.has(secureUrl)) return inFlightImageLoads.get(secureUrl);
  const promise = runWithImageConcurrencyLimit(async () => {
    const res = await fetch(secureUrl, { headers: authHeaders(token, false) });
    if (!res.ok) return null;
    const blobUrl = URL.createObjectURL(await res.blob());
    cacheImageBlobUrl(secureUrl, blobUrl);
    return blobUrl;
  }).catch(() => null).finally(() => inFlightImageLoads.delete(secureUrl));
  inFlightImageLoads.set(secureUrl, promise);
  return promise;
}

export async function preloadWarrantyImages(warranties) {
  const token = getAuthToken();
  if (!token || !Array.isArray(warranties)) return;
  const uniquePaths = [];
  const seen = new Set();
  for (let i = 0; i < warranties.length && uniquePaths.length < 24; i += 1) {
    const p = warranties[i]?.product_photo_path;
    if (!p || p === 'null') continue;
    const path = `/api/secure-file/${p.replace('uploads/', '')}`;
    if (!seen.has(path) && !imageCache.has(path)) {
      seen.add(path);
      uniquePaths.push(path);
    }
  }
  if (uniquePaths.length) await Promise.all(uniquePaths.map((u) => fetchSecureImageBlobUrl(u, token)));
}

async function applySecureImage(img, token) {
  try {
    const secureUrl = img.getAttribute('data-secure-src');
    if (!secureUrl) return;
    const existingBlobUrl = img.getAttribute('data-blob-url');
    if (img.classList.contains('loaded') && existingBlobUrl && img.src.startsWith('blob:')) return;
    if (existingBlobUrl) {
      if (!cachedBlobUrls.has(existingBlobUrl)) URL.revokeObjectURL(existingBlobUrl);
      img.removeAttribute('data-blob-url');
      img.classList.remove('loaded');
    }
    const blobUrl = await fetchSecureImageBlobUrl(secureUrl, token);
    if (!blobUrl) { img.style.display = 'none'; return; }
    img.src = blobUrl;
    img.setAttribute('data-blob-url', blobUrl);
    img.classList.add('loaded');
  } catch (error) {
    console.error('[paperless] loadSecureImages failed for', img.getAttribute('data-secure-src'), error);
    img.style.display = 'none';
  }
}

function getSecureImageObserver() {
  if (typeof IntersectionObserver === 'undefined') return null;
  if (!secureImageObserver) {
    secureImageObserver = new IntersectionObserver((entries) => {
      const token = getAuthToken();
      if (!token) return;
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        secureImageObserver.unobserve(entry.target);
        applySecureImage(entry.target, token);
      }
    }, { rootMargin: '400px 0px' });
  }
  return secureImageObserver;
}

export async function loadSecureImages(root = null) {
  const token = getAuthToken();
  if (!token) return;
  const scope = root && typeof root.querySelectorAll === 'function' ? root : document;
  const imgs = scope.querySelectorAll('img.secure-image[data-secure-src]');
  if (!imgs.length) return;
  const observer = getSecureImageObserver();
  const immediate = [];
  for (const img of imgs) {
    const secureUrl = img.getAttribute('data-secure-src');
    if (!secureUrl) continue;
    const existing = img.getAttribute('data-blob-url');
    if (img.classList.contains('loaded') && existing && img.src.startsWith('blob:')) continue;
    if (!observer || imageCache.has(secureUrl)) immediate.push(applySecureImage(img, token));
    else observer.observe(img);
  }
  if (immediate.length) await Promise.all(immediate);
}

export function clearImageCache() {
  imageCache.forEach((blobUrl) => URL.revokeObjectURL(blobUrl));
  imageCache.clear();
  cachedBlobUrls.clear();
  inFlightImageLoads.clear();
  secureImageObserver?.disconnect();
}

if (typeof window !== 'undefined') {
  Object.assign(window, {
    openPaperlessDocument,
    openPaperlessBrowser,
    selectPaperlessDocument,
    confirmPaperlessSelection,
    clearPaperlessSelection,
    autoLinkRecentDocuments,
    loadSecureImages,
    preloadWarrantyImages,
    clearImageCache,
    changePage,
  });
  window.components = window.components || {};
  window.components.paperless = Object.assign(window.components.paperless || {}, {
    checkPaperlessNgxStatus,
    initPaperlessIntegration,
    loadSecureImages,
    preloadWarrantyImages,
    clearImageCache,
    renderLoading,
    renderError,
    renderDocumentsList,
  });
}

export default {
  initPaperlessIntegration,
  processPaperlessUploads,
  processEditPaperlessUploads,
  openPaperlessDocument,
  autoLinkRecentDocuments,
  openPaperlessBrowser,
  clearPaperlessSelection,
  togglePaperlessBrowseSections,
  showPaperlessUploadLoading,
  updatePaperlessUploadStatus,
  hidePaperlessUploadLoading,
  loadSecureImages,
  preloadWarrantyImages,
  clearImageCache,
};
