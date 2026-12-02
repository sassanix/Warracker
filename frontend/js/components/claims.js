import authService from '../services/authService.js';
import { getWarranties } from '../store.js';
import { el, showToast, apiErrorMessage, tr } from './ui.js';
import { formatDate } from '../lib/dates.js';
import { isPaperlessEnabled } from './paperless.js';

const state = { currentWarrantyId: null, claims: [], canEdit: false, warrantyVoided: false };
const dom = {};
let pendingAttach = null;
let claimDocFileInput = null;

const SAFE_INLINE_CLAIM_BLOB_TYPES = new Set([
  'application/pdf', 'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'text/plain',
]);

const getToken = () => authService.getToken?.() || window.auth?.getToken?.() || localStorage.getItem('auth_token');

function formatDateSafe(value) {
  const date = value instanceof Date ? value : value ? new Date(value) : null;
  return !date || Number.isNaN(date.getTime()) ? 'N/A' : formatDate(date);
}

function queryDom() {
  for (const id of [
    'claimsModal', 'claimFormModal', 'claimsListBody', 'addClaimBtn',
    'claimForm', 'warrantyClaimInfo', 'editClaimId', 'claimFormTitle',
  ]) {
    dom[id] = document.getElementById(id);
  }
}

async function claimApiFetch(url, options = {}, fallbackError = 'Request failed') {
  const token = getToken();
  if (!token) throw new Error(tr('messages.authentication_required', 'Authentication required'));
  const headers = { Authorization: `Bearer ${token}`, ...(options.headers || {}) };
  const res = await fetch(url, { ...options, headers });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const err = new Error(data.error || fallbackError);
    if (data.code) err.code = data.code;
    if (data.valid_statuses) err.validStatuses = data.valid_statuses;
    throw err;
  }
  return res.json().catch(() => ({}));
}

function bindCloseButtons(modal, handler) {
  if (!modal || modal._claimsCloseBound) return;
  modal.querySelectorAll('[data-dismiss="modal"]').forEach((btn) => btn.addEventListener('click', handler));
  modal._claimsCloseBound = true;
}

function bindClaimsListBodyActions() {
  if (!dom.claimsListBody || dom.claimsListBody._claimsActionsBound) return;
  dom.claimsListBody.addEventListener('click', (event) => {
    const viewBtn = event.target.closest('.claim-doc-view');
    if (viewBtn) {
      const claim = state.claims.find((c) => c.id === parseInt(viewBtn.dataset.claimId, 10));
      const doc = claim?.documents?.find((d) => d.id === parseInt(viewBtn.dataset.docId, 10));
      if (doc) openClaimDocument(doc);
      return;
    }
    if (!state.canEdit) return;

    const editBtn = event.target.closest('.edit-claim-btn');
    if (editBtn) {
      const claim = state.claims.find((c) => c.id === parseInt(editBtn.dataset.claimId, 10));
      if (claim) openClaimFormModal(claim);
      return;
    }
    const deleteBtn = event.target.closest('.delete-claim-btn');
    if (deleteBtn) {
      if (window.confirm(tr('claims.confirm_delete_claim', 'Are you sure you want to delete this claim?'))) {
        deleteClaim(parseInt(deleteBtn.dataset.claimId, 10));
      }
      return;
    }
    const docDeleteBtn = event.target.closest('.claim-doc-delete');
    if (docDeleteBtn) {
      if (window.confirm(tr('claims.confirm_delete_document', 'Remove this document from the claim?'))) {
        deleteClaimDocument(parseInt(docDeleteBtn.dataset.claimId, 10), parseInt(docDeleteBtn.dataset.docId, 10));
      }
      return;
    }
    const attachBtn = event.target.closest('.claim-doc-attach');
    if (attachBtn) {
      const storage = isPaperlessEnabled() ? (attachBtn.closest('.claim-item')?.querySelector('.claim-doc-storage')?.value || 'local') : 'local';
      pendingAttach = { claimId: parseInt(attachBtn.dataset.claimId, 10), storage };
      getClaimDocFileInput().click();
    }
  });
  dom.claimsListBody._claimsActionsBound = true;
}

export function renderWarrantyInfo(container, warranty, formatDateFn = formatDateSafe, { voided = false } = {}) {
  if (!container) return;
  container.textContent = '';
  if (!warranty) return;

  const card = el('div', 'warranty-info-card');
  const details = el('div', 'warranty-details');
  const makeMeta = (icon, text) => {
    const s = el('span');
    s.append(el('i', `fas ${icon}`), document.createTextNode(' ' + text));
    return s;
  };
  const expText = typeof formatDateFn === 'function'
    ? formatDateFn(warranty.expiration_date ? new Date(warranty.expiration_date) : null)
    : (warranty.expiration_date || '');
  details.append(
    makeMeta('fa-building', warranty.vendor || tr('claims.unknown_vendor', 'Unknown Vendor')),
    makeMeta('fa-calendar', `${tr('claims.expires_label', 'Expires')}: ${expText}`),
    el('span', `warranty-status status-${warranty.status || 'unknown'}`, warranty.statusText || tr('warranties.unknown_status', 'Unknown Status')),
  );
  card.append(el('h4', null, warranty.product_name || tr('warranties.unnamed_product', 'Unnamed Product')), details);
  container.appendChild(card);

  if (voided) {
    const note = el('p', 'claim-voided-note');
    note.append(el('i', 'fas fa-ban'), document.createTextNode(' ' + tr('claims.voided_note', 'This warranty is void. New claims cannot be added — un-void it first if you need to file one.')));
    container.appendChild(note);
  }
}

function createDocumentsSection(claim, canEdit) {
  const docs = Array.isArray(claim.documents) ? claim.documents : [];
  const section = el('div', 'claim-documents');
  const header = el('div', 'claim-documents-header');
  header.append(el('i', 'fas fa-paperclip'), document.createTextNode(` ${tr('claims.documents', 'Documents')} (${docs.length})`));
  section.appendChild(header);

  if (docs.length) {
    const list = el('div', 'claim-documents-list');
    for (const doc of docs) {
      const row = el('div', 'claim-document');
      const viewBtn = el('button', 'claim-doc-view');
      viewBtn.type = 'button';
      viewBtn.dataset.claimId = String(claim.id);
      viewBtn.dataset.docId = String(doc.id);
      viewBtn.append(el('i', doc.paperless_document_id ? 'fas fa-cloud' : 'fas fa-file-alt'), document.createTextNode(' ' + (doc.original_filename || 'Document')));
      row.appendChild(viewBtn);
      if (canEdit) {
        const delBtn = el('button', 'claim-doc-delete');
        delBtn.type = 'button';
        delBtn.title = tr('actions.delete', 'Delete');
        delBtn.dataset.claimId = String(claim.id);
        delBtn.dataset.docId = String(doc.id);
        delBtn.appendChild(el('i', 'fas fa-times'));
        row.appendChild(delBtn);
      }
      list.appendChild(row);
    }
    section.appendChild(list);
  }

  if (canEdit) {
    const addRow = el('div', 'claim-documents-add');
    if (isPaperlessEnabled()) {
      const select = el('select', 'claim-doc-storage');
      for (const [value, key, fallback] of [['local', 'claims.storage_local', 'Upload file'], ['paperless', 'claims.storage_paperless', 'Upload to Paperless']]) {
        const opt = el('option', null, tr(key, fallback));
        opt.value = value;
        select.appendChild(opt);
      }
      addRow.appendChild(select);
    }
    const attachBtn = el('button', 'btn btn-sm btn-secondary claim-doc-attach');
    attachBtn.type = 'button';
    attachBtn.dataset.claimId = String(claim.id);
    attachBtn.append(el('i', 'fas fa-paperclip'), document.createTextNode(' ' + tr('claims.attach_document', 'Attach document')));
    addRow.appendChild(attachBtn);
    section.appendChild(addRow);
  }
  return section;
}

function createClaimItem(claim, canEdit, formatDateFn = formatDateSafe) {
  const fmt = (v) => (typeof formatDateFn === 'function' ? formatDateFn(v ? new Date(v) : null) : (v || ''));
  const item = el('div', 'claim-item');
  item.dataset.claimId = String(claim.id);

  const title = el('div', 'claim-title');
  const statusClass = `claim-status-${String(claim.status || 'unknown').toLowerCase().replace(/\s+/g, '-')}`;
  title.append(
    el('strong', null, claim.claim_number ? String(claim.claim_number) : `${tr('claims.claim_number_label', 'Claim #')}${claim.id}`),
    document.createTextNode(' '),
    el('span', `claim-status-badge ${statusClass}`, claim.status || tr('claims.status_unknown', 'Unknown')),
  );

  const dateRow = el('div', 'claim-date');
  dateRow.append(el('i', 'fas fa-calendar'), document.createTextNode(' ' + fmt(claim.claim_date)));
  if (claim.resolution_date && String(claim.resolution_date).trim()) {
    const resSpan = el('span');
    resSpan.style.marginLeft = '10px';
    resSpan.append(el('i', 'fas fa-check-circle'), document.createTextNode(` ${tr('claims.resolved_label', 'Resolved')}: ${fmt(claim.resolution_date)}`));
    dateRow.appendChild(resSpan);
  }

  const info = el('div', 'claim-info');
  info.append(title, dateRow);

  const actions = el('div', 'claim-actions');
  if (canEdit) {
    const makeBtn = (cls, icon, key, fallback) => {
      const btn = el('button', cls);
      btn.dataset.claimId = String(claim.id);
      btn.append(el('i', `fas ${icon}`), document.createTextNode(' ' + tr(key, fallback)));
      return btn;
    };
    actions.append(
      makeBtn('btn btn-sm btn-secondary edit-claim-btn', 'fa-edit', 'actions.edit', 'Edit'),
      makeBtn('btn btn-sm btn-danger delete-claim-btn', 'fa-trash', 'actions.delete', 'Delete'),
    );
  } else {
    const ro = el('span', 'claim-readonly-indicator');
    ro.style.cssText = 'color:var(--medium-gray);font-size:0.9em';
    ro.append(el('i', 'fas fa-eye'), document.createTextNode(' ' + tr('claims.view_only', 'View Only')));
    actions.appendChild(ro);
  }

  const header = el('div', 'claim-header');
  header.append(info, actions);
  item.appendChild(header);

  if (claim.description) item.appendChild(el('div', 'claim-description', claim.description));
  if (claim.resolution) {
    const res = el('div', 'claim-resolution');
    res.append(el('strong', null, `${tr('claims.resolution_label', 'Resolution')}: `), document.createTextNode(claim.resolution));
    item.appendChild(res);
  }
  item.appendChild(createDocumentsSection(claim, canEdit));
  return item;
}

export function renderClaimsList(container, claims = [], canEdit = false, formatDateFn = formatDateSafe) {
  if (!container) return;
  container.textContent = '';
  if (!Array.isArray(claims) || !claims.length) {
    const wrap = el('div', 'no-claims-message');
    wrap.style.cssText = 'text-align:center;padding:40px';
    const icon = el('i', 'fas fa-clipboard-list');
    icon.style.cssText = 'font-size:3rem;color:var(--medium-gray);margin-bottom:1rem';
    const msg = canEdit
      ? tr('claims.no_claims_message', 'Click "Add New Claim" to get started')
      : tr('claims.no_claims_view_only', 'No claims have been filed for this warranty');
    wrap.append(icon, el('h4', null, tr('claims.no_claims_yet', 'No Claims Yet')), el('p', null, msg));
    container.appendChild(wrap);
    return;
  }
  claims.forEach((claim) => container.appendChild(createClaimItem(claim, canEdit, formatDateFn)));
}

export function renderClaimsLoading(container) {
  if (!container) return;
  container.textContent = '';
  const wrap = el('div', 'loading-message');
  wrap.style.cssText = 'text-align:center;padding:20px';
  wrap.append(el('i', 'fas fa-spinner fa-spin'), document.createTextNode(' ' + tr('claims.loading', 'Loading claims...')));
  container.appendChild(wrap);
}

export function renderClaimsError(container, text) {
  if (!container) return;
  container.textContent = '';
  const wrap = el('div', 'error-message');
  wrap.style.cssText = 'text-align:center;padding:20px;color:var(--danger-color)';
  wrap.append(el('i', 'fas fa-exclamation-triangle'), document.createTextNode(' ' + (text || tr('claims.failed_to_load', 'Failed to load claims'))));
  container.appendChild(wrap);
}

async function loadClaims(warrantyId) {
  if (!dom.claimsListBody) return;
  renderClaimsLoading(dom.claimsListBody);
  try {
    state.claims = await claimApiFetch(
      `/api/warranties/${warrantyId}/claims`,
      { headers: { 'Content-Type': 'application/json' } },
      tr('claims.failed_to_load', 'Failed to load claims'),
    );
    renderClaimsList(dom.claimsListBody, state.claims, state.canEdit, formatDateSafe);
  } catch (error) {
    console.error('[claims] loadClaims failed', error);
    renderClaimsError(dom.claimsListBody, tr('claims.failed_to_load', 'Failed to load claims'));
  }
}

function openClaimFormModal(claim = null) {
  if (!dom.claimFormModal) return;
  if (!claim && state.warrantyVoided) {
    showToast(tr('claims.voided_note', 'This warranty is void. New claims cannot be added — un-void it first if you need to file one.'), 'error');
    return;
  }
  if (dom.claimFormTitle) dom.claimFormTitle.textContent = claim ? tr('claims.edit_claim', 'Edit Claim') : tr('claims.add_new_claim', 'Add New Claim');
  dom.claimForm?.reset();
  if (dom.editClaimId) dom.editClaimId.value = claim ? claim.id : '';
  const fields = {
    claimDate: claim?.claim_date || new Date().toISOString().split('T')[0],
    claimStatus: claim?.status || 'Submitted',
    claimNumber: claim?.claim_number || '',
    claimDescription: claim?.description || '',
    claimResolution: claim?.resolution || '',
    resolutionDate: claim?.resolution_date || '',
  };
  for (const [id, val] of Object.entries(fields)) {
    const input = document.getElementById(id);
    if (input) input.value = val || '';
  }
  dom.claimFormModal.classList.add('active');
}

async function handleClaimFormSubmit(event) {
  event?.preventDefault();
  if (!dom.claimForm || !state.currentWarrantyId) return;
  try {
    const fd = new FormData(dom.claimForm);
    const claimId = dom.editClaimId?.value;
    const isEdit = Boolean(claimId);
    const payload = {
      claim_date: fd.get('claim_date') || null,
      status: fd.get('status') || null,
      claim_number: fd.get('claim_number') || null,
      description: fd.get('description') || null,
      resolution: fd.get('resolution') || null,
      resolution_date: fd.get('resolution_date') || null,
    };
    const url = isEdit ? `/api/warranties/${state.currentWarrantyId}/claims/${claimId}` : `/api/warranties/${state.currentWarrantyId}/claims`;
    await claimApiFetch(
      url,
      { method: isEdit ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) },
      tr('claims.failed_to_save', 'Failed to save claim'),
    );
    showToast(isEdit ? tr('claims.claim_updated_successfully', 'Claim updated successfully') : tr('claims.claim_created_successfully', 'Claim created successfully'), 'success');
    closeClaimFormModal();
    await loadClaims(state.currentWarrantyId);
  } catch (error) {
    console.error('[claims] save failed', error);
    showToast(apiErrorMessage(error, tr('claims.failed_to_save', 'Failed to save claim')), 'error');
  }
}

async function deleteClaim(claimId) {
  if (!state.currentWarrantyId) return;
  try {
    await claimApiFetch(
      `/api/warranties/${state.currentWarrantyId}/claims/${claimId}`,
      { method: 'DELETE', headers: { 'Content-Type': 'application/json' } },
      tr('claims.failed_to_delete', 'Failed to delete claim'),
    );
    showToast(tr('claims.claim_deleted_successfully', 'Claim deleted successfully'), 'success');
    await loadClaims(state.currentWarrantyId);
  } catch (error) {
    console.error('[claims] delete failed', error);
    showToast(error.message || tr('claims.failed_to_delete', 'Failed to delete claim'), 'error');
  }
}

function getClaimDocFileInput() {
  if (!claimDocFileInput) {
    claimDocFileInput = el('input');
    claimDocFileInput.type = 'file';
    claimDocFileInput.accept = '.pdf,.png,.jpg,.jpeg,.zip,.rar,.webp,.gif';
    claimDocFileInput.style.display = 'none';
    claimDocFileInput.addEventListener('change', () => {
      const file = claimDocFileInput.files?.[0];
      const pending = pendingAttach;
      pendingAttach = null;
      claimDocFileInput.value = '';
      if (file && pending) uploadClaimDocument(pending.claimId, file, pending.storage);
    });
    document.body.appendChild(claimDocFileInput);
  }
  return claimDocFileInput;
}

async function openClaimDocument(doc) {
  if (doc.paperless_document_id) {
    const token = getToken();
    if (!token) return showToast(tr('messages.authentication_required', 'Authentication required'), 'error');
    try {
      const res = await fetch(`/api/paperless-file/${doc.paperless_document_id}`, { headers: { Authorization: `Bearer ${token}` } });
      if (!res.ok) throw new Error('download failed');
      const blob = await res.blob();
      const mimeType = (blob.type || '').split(';')[0].trim().toLowerCase();
      if (SAFE_INLINE_CLAIM_BLOB_TYPES.has(mimeType)) {
        const blobUrl = window.URL.createObjectURL(blob);
        const win = window.open(blobUrl, '_blank');
        if (win) { try { win.opener = null; } catch {} }
        setTimeout(() => window.URL.revokeObjectURL(blobUrl), 10000);
      } else {
        const blobUrl = window.URL.createObjectURL(new Blob([blob], { type: 'application/octet-stream' }));
        const link = el('a');
        link.style.display = 'none';
        link.href = blobUrl;
        link.download = doc.file_name || `claim-document-${doc.paperless_document_id}`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => window.URL.revokeObjectURL(blobUrl), 10000);
      }
    } catch (error) {
      console.error('[claims] paperless document open failed', error);
      showToast(tr('claims.document_open_failed', 'Failed to open document'), 'error');
    }
    return;
  }
  if (doc.file_path) window.openSecureFile?.(doc.file_path);
}

async function uploadClaimDocument(claimId, file, storage) {
  if (!state.currentWarrantyId) return;
  try {
    const formData = new FormData();
    if (storage === 'paperless') {
      const pForm = new FormData();
      const warranty = (getWarranties() || []).find((w) => w.id === state.currentWarrantyId);
      pForm.append('file', file);
      pForm.append('document_type', 'claim_document');
      pForm.append('title', warranty?.product_name ? `${warranty.product_name} - Claim document` : `Warracker claim document - ${file.name}`);
      pForm.append('tags', 'warracker,claim');
      const uploadRes = await claimApiFetch('/api/paperless/upload', { method: 'POST', body: pForm }, tr('claims.document_add_failed', 'Failed to attach document'));
      if (!uploadRes.document_id) throw new Error(uploadRes.error || tr('claims.document_add_failed', 'Failed to attach document'));
      formData.append('paperless_document_id', String(uploadRes.document_id));
      formData.append('original_filename', file.name);
    } else {
      formData.append('file', file);
    }
    await claimApiFetch(
      `/api/warranties/${state.currentWarrantyId}/claims/${claimId}/documents`,
      { method: 'POST', body: formData },
      tr('claims.document_add_failed', 'Failed to attach document'),
    );
    showToast(tr('claims.document_added', 'Document attached'), 'success');
    await loadClaims(state.currentWarrantyId);
  } catch (error) {
    console.error('[claims] document upload failed', error);
    showToast(error.message || tr('claims.document_add_failed', 'Failed to attach document'), 'error');
  }
}

async function deleteClaimDocument(claimId, docId) {
  if (!state.currentWarrantyId) return;
  try {
    await claimApiFetch(
      `/api/warranties/${state.currentWarrantyId}/claims/${claimId}/documents/${docId}`,
      { method: 'DELETE' },
      tr('claims.document_delete_failed', 'Failed to remove document'),
    );
    showToast(tr('claims.document_deleted', 'Document removed'), 'success');
    await loadClaims(state.currentWarrantyId);
  } catch (error) {
    console.error('[claims] document delete failed', error);
    showToast(error.message || tr('claims.document_delete_failed', 'Failed to remove document'), 'error');
  }
}

export function closeClaimsModal() {
  dom.claimsModal?.classList.remove('active');
  Object.assign(state, { currentWarrantyId: null, claims: [], canEdit: false });
  if (dom.claimsListBody) dom.claimsListBody.textContent = '';
}

export function closeClaimFormModal() {
  dom.claimFormModal?.classList.remove('active');
  dom.claimForm?.reset();
  if (dom.editClaimId) dom.editClaimId.value = '';
}

export async function openClaimsModal(warrantyId) {
  queryDom();
  if (!dom.claimsModal) return;
  const warranty = getWarranties().find((w) => w.id === warrantyId);
  if (!warranty) return showToast(tr('claims.warranty_not_found', 'Warranty not found'), 'error');

  state.currentWarrantyId = warrantyId;
  state.warrantyVoided = Boolean(warranty.voided_at);
  const user = authService.getCurrentUser?.() || null;
  state.canEdit = typeof warranty.permissions?.canEdit === 'boolean'
    ? warranty.permissions.canEdit
    : Boolean(user?.is_admin) || (warranty.user_id != null && user?.id != null && Number(warranty.user_id) === Number(user.id));

  if (dom.addClaimBtn) dom.addClaimBtn.style.display = state.canEdit && !state.warrantyVoided ? 'inline-block' : 'none';
  renderWarrantyInfo(dom.warrantyClaimInfo, warranty, formatDateSafe, { voided: state.warrantyVoided });
  dom.claimsModal.classList.add('active');
  await loadClaims(warrantyId);
}

export function init() {
  queryDom();
  if (dom.addClaimBtn && !dom.addClaimBtn._claimsAddBound) {
    dom.addClaimBtn.addEventListener('click', () => openClaimFormModal());
    dom.addClaimBtn._claimsAddBound = true;
  }
  if (dom.claimForm && !dom.claimForm._claimsSubmitBound) {
    dom.claimForm.addEventListener('submit', handleClaimFormSubmit);
    dom.claimForm._claimsSubmitBound = true;
  }
  bindCloseButtons(dom.claimsModal, closeClaimsModal);
  bindCloseButtons(dom.claimFormModal, closeClaimFormModal);
  const list = document.getElementById('warrantiesList');
  if (list && !list._claimsLinkDelegated && !list._wlcDelegated) {
    list.addEventListener('click', (e) => {
      const link = e.target.closest('.claims-link');
      const id = link ? parseInt(link.dataset.id, 10) : NaN;
      if (link && Number.isFinite(id)) { e.preventDefault(); openClaimsModal(id); }
    });
    list._claimsLinkDelegated = true;
  }
  bindClaimsListBodyActions();
}

if (typeof window !== 'undefined') {
  window.components = window.components || {};
  window.components.claims = {
    init, openClaimsModal, closeClaimsModal, closeClaimFormModal,
    renderWarrantyInfo, renderClaimsList, renderClaimsLoading, renderClaimsError,
  };
  Object.assign(window, { openClaimsModal, closeClaimsModal, closeClaimFormModal });
}
