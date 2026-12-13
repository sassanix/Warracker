import { getWarranties, setWarranties } from '../store.js';
import { el, showLoadingSpinner, hideLoadingSpinner, showToast } from './ui.js';

function tNotes(key, fallback) {
  try {
    if (window.i18next?.isInitialized && typeof window.i18next.t === 'function') {
      const val = window.i18next.t(key);
      if (val && val !== key) return val;
    }
    if (typeof window.i18n?.t === 'function') {
      const val = window.i18n.t(key);
      if (val && val !== key) return val;
    }
  } catch {}
  return fallback;
}

const NOTES_SORT_STORAGE_KEY = 'teamNotesSortOrder';
const normalizeSortOrder = (v) => (v === 'oldest' || v === 'asc' ? 'oldest' : 'newest');
const getPreferencePrefix = () => {
  try { return typeof window !== 'undefined' && typeof window.getPreferenceKeyPrefix === 'function' ? window.getPreferenceKeyPrefix() : 'user_'; }
  catch { return 'user_'; }
};
const loadSavedSortOrder = () => {
  try { return normalizeSortOrder(localStorage.getItem(`${getPreferencePrefix()}${NOTES_SORT_STORAGE_KEY}`)); }
  catch { return 'newest'; }
};
const saveSortOrder = (order) => {
  try { localStorage.setItem(`${getPreferencePrefix()}${NOTES_SORT_STORAGE_KEY}`, normalizeSortOrder(order)); } catch {}
};

function parseEntryTimestamp(entry) {
  const ts = entry?.created_at ? Date.parse(entry.created_at) : NaN;
  return Number.isFinite(ts) ? ts : null;
}

export function sortNoteEntries(entries, sortOrder = 'newest') {
  if (!Array.isArray(entries)) return [];
  const asc = normalizeSortOrder(sortOrder) === 'oldest';
  return [...entries].sort((a, b) => {
    const tsA = parseEntryTimestamp(a);
    const tsB = parseEntryTimestamp(b);
    if (tsA !== null && tsB !== null && tsA !== tsB) return asc ? tsA - tsB : tsB - tsA;
    if (tsA === null && tsB !== null) return 1;
    if (tsA !== null && tsB === null) return -1;
    const idA = Number(a?.id) || 0;
    const idB = Number(b?.id) || 0;
    return asc ? idA - idB : idB - idA;
  });
}

const buildThreadHeaderHtml = () => `
  <span id="notesThreadTitle" class="notes-thread-title" data-i18n="warranties.team_notes">${tNotes('warranties.team_notes', 'Team Notes')}</span>
  <div class="notes-sort-control">
    <label for="notesSortSelect" id="notesSortLabel" class="notes-sort-label" data-i18n="filters.sort_by">${tNotes('filters.sort_by', 'Sort By')}</label>
    <select id="notesSortSelect" class="notes-sort-select">
      <option value="newest" data-i18n="warranties.notes_sort_newest">${tNotes('warranties.notes_sort_newest', 'Newest first')}</option>
      <option value="oldest" data-i18n="warranties.notes_sort_oldest">${tNotes('warranties.notes_sort_oldest', 'Oldest first')}</option>
    </select>
  </div>`;

const buildDefaultModalHtml = () => `
  <div class="modal" style="max-width: 500px;">
    <div class="modal-header">
      <h3 class="modal-title" data-i18n="warranties.notes_title">${tNotes('warranties.notes_title', 'Warranty Notes')}</h3>
      <button class="close-btn" id="closeNotesModal">&times;</button>
    </div>
    <div class="modal-body">
      <div id="notesModalContent" style="white-space: pre-line;"></div>
      <textarea id="notesModalTextarea" style="display:none;width:100%;min-height:100px;"></textarea>
      <div id="notesThreadHeader" class="notes-thread-header" style="display:none;">${buildThreadHeaderHtml()}</div>
      <div id="notesThread" style="margin-top: 8px;"></div>
      <div id="notesAddBox" style="margin-top: 12px;">
        <textarea id="notesAddTextarea" data-i18n-placeholder="warranties.team_note_placeholder" placeholder="${tNotes('warranties.team_note_placeholder', 'Add a note for the team...')}" style="width:100%;min-height:60px;"></textarea>
        <button class="btn btn-primary" id="addNoteEntryBtn" data-i18n="actions.add_note" style="margin-top: 6px;">${tNotes('actions.add_note', 'Add Note')}</button>
      </div>
    </div>
    <div class="modal-footer" id="notesModalFooter">
      <button class="btn btn-secondary" id="editNotesBtn" data-i18n="actions.edit_notes">${tNotes('actions.edit_notes', 'Edit Notes')}</button>
      <button class="btn btn-info" id="editWarrantyBtn" data-i18n="actions.edit_warranty">${tNotes('actions.edit_warranty', 'Edit Warranty')}</button>
      <button class="btn btn-primary" id="saveNotesBtn" data-i18n="actions.save" style="display:none;">${tNotes('actions.save', 'Save')}</button>
      <button class="btn btn-danger" id="cancelEditNotesBtn" data-i18n="actions.cancel" style="display:none;">${tNotes('actions.cancel', 'Cancel')}</button>
    </div>
  </div>`;

const state = { warrantyId: null, warranty: null, entries: [], sortOrder: 'newest' };
let dom = null;
let noteEntriesRequestToken = 0;

const getToken = () => window.auth?.getToken?.() || localStorage.getItem('auth_token');

function canEditWarranty(warranty) {
  if (typeof warranty?.permissions?.canEdit === 'boolean') return warranty.permissions.canEdit;
  if (!warranty || warranty.user_id === undefined || warranty.user_id === null) return true;
  const user = window.auth?.getCurrentUser?.() || null;
  return !user || Boolean(user.is_admin) || Number(warranty.user_id) === Number(user.id);
}

function ensureModal() {
  let modal = document.getElementById('notesModal');
  if (!modal) {
    modal = el('div', 'modal-backdrop');
    modal.id = 'notesModal';
    modal.innerHTML = buildDefaultModalHtml();
    document.body.appendChild(modal);
  } else if (!modal.querySelector('#notesThreadHeader')) {
    const threadEl = modal.querySelector('#notesThread');
    if (threadEl?.parentNode) {
      const header = el('div', 'notes-thread-header');
      header.id = 'notesThreadHeader';
      header.style.display = 'none';
      header.innerHTML = buildThreadHeaderHtml();
      threadEl.parentNode.insertBefore(header, threadEl);
    }
  }
  const $ = (id) => document.getElementById(id);
  dom = {
    modal: $('notesModal'), content: $('notesModalContent'), textarea: $('notesModalTextarea'),
    threadHeader: $('notesThreadHeader'), threadTitle: $('notesThreadTitle'), sortLabel: $('notesSortLabel'),
    sortSelect: $('notesSortSelect'), thread: $('notesThread'), addBox: $('notesAddBox'), addTextarea: $('notesAddTextarea'),
    addBtn: $('addNoteEntryBtn'), editBtn: $('editNotesBtn'), saveBtn: $('saveNotesBtn'),
    cancelBtn: $('cancelEditNotesBtn'), editWarrantyBtn: $('editWarrantyBtn'), closeBtn: $('closeNotesModal'),
  };
  if (dom.sortSelect && !dom.sortSelect._notesSortBound) {
    dom.sortSelect.addEventListener('change', () => {
      state.sortOrder = normalizeSortOrder(dom.sortSelect.value);
      saveSortOrder(state.sortOrder);
      renderNoteEntries(state.entries);
    });
    dom.sortSelect._notesSortBound = true;
  }
  if (dom.modal && !dom.modal._notesBound) {
    dom.closeBtn?.addEventListener('click', hideModal);
    dom.editBtn?.addEventListener('click', () => setEditMode(true));
    dom.saveBtn?.addEventListener('click', saveNotes);
    dom.cancelBtn?.addEventListener('click', () => setEditMode(false));
    dom.editWarrantyBtn?.addEventListener('click', handleEditWarranty);
    dom.addBtn?.addEventListener('click', addNoteEntry);
    dom.modal._notesBound = true;
  }
  return dom;
}

function handleEditWarranty() {
  if (!state.warrantyId) return;
  hideModal();
  const warranty = state.warranty || resolveWarranty(state.warrantyId);
  if (!warranty) {
    showToast(tNotes('messages.warranty_not_found_refresh', 'Warranty not found'), 'error');
    return;
  }
  window.openEditModal?.(warranty);
}

function hideModal() {
  dom?.modal?.classList.remove('active');
  setEditMode(false);
}

function setEditMode(editing) {
  if (!dom) return;
  dom.content.style.display = editing ? 'none' : '';
  dom.textarea.style.display = editing ? '' : 'none';
  dom.editBtn.style.display = editing ? 'none' : '';
  dom.saveBtn.style.display = editing ? '' : 'none';
  dom.cancelBtn.style.display = editing ? '' : 'none';
  if (editing) {
    dom.textarea.value = dom.content.textContent;
    dom.textarea.focus();
  }
}

function resolveWarranty(warrantyOrId) {
  if (warrantyOrId && typeof warrantyOrId === 'object') return warrantyOrId;
  const id = typeof warrantyOrId === 'number' ? warrantyOrId : parseInt(warrantyOrId, 10);
  if (!Number.isFinite(id)) return null;
  return getWarranties().find((w) => w.id === id)
    || (Array.isArray(window.warranties) ? window.warranties.find((w) => w.id === id) : null)
    || null;
}

function validateDuration(w) {
  if (!w) return false;
  if (w.is_lifetime) return true;
  return (parseInt(w.warranty_duration_years, 10) || 0) > 0
    || (parseInt(w.warranty_duration_months, 10) || 0) > 0
    || (parseInt(w.warranty_duration_days, 10) || 0) > 0
    || Boolean(w.expiration_date);
}

function buildFormData(warranty, noteValue) {
  const formData = new FormData();
  formData.append('product_name', warranty.product_name);
  formData.append('purchase_date', (warranty.purchase_date || '').split('T')[0]);
  formData.append('is_lifetime', warranty.is_lifetime ? 'true' : 'false');
  if (!warranty.is_lifetime) {
    const y = parseInt(warranty.warranty_duration_years, 10) || 0;
    const m = parseInt(warranty.warranty_duration_months, 10) || 0;
    const d = parseInt(warranty.warranty_duration_days, 10) || 0;
    formData.append('warranty_duration_years', warranty.warranty_duration_years || 0);
    formData.append('warranty_duration_months', warranty.warranty_duration_months || 0);
    formData.append('warranty_duration_days', warranty.warranty_duration_days || 0);
    if (y === 0 && m === 0 && d === 0 && warranty.expiration_date) {
      formData.append('exact_expiration_date', warranty.expiration_date.split('T')[0]);
    }
  }
  if (warranty.product_url) formData.append('product_url', warranty.product_url);
  if (warranty.purchase_price !== null && warranty.purchase_price !== undefined) formData.append('purchase_price', warranty.purchase_price);
  if (warranty.vendor !== null && warranty.vendor !== undefined && warranty.vendor !== '') formData.append('vendor', warranty.vendor);
  if (warranty.warranty_type) formData.append('warranty_type', warranty.warranty_type);
  if (typeof warranty.model_number !== 'undefined' && warranty.model_number !== null) formData.append('model_number', warranty.model_number);
  if (Array.isArray(warranty.serial_numbers)) {
    warranty.serial_numbers.forEach((sn) => { if (sn && String(sn).trim()) formData.append('serial_numbers[]', String(sn).trim()); });
  }
  formData.append('tag_ids', JSON.stringify(Array.isArray(warranty.tags) ? warranty.tags.map((t) => t.id) : []));
  formData.append('notes', noteValue);
  return formData;
}

async function refreshWarranties() {
  if (window.warrantyListController?.loadWarranties) {
    await window.warrantyListController.loadWarranties(true);
  } else if (typeof window.loadWarranties === 'function') {
    await window.loadWarranties(true);
    window.applyFilters?.();
  }
}

function patchStoreWarranty(key, value) {
  const list = getWarranties();
  const idx = list.findIndex((w) => w.id === state.warrantyId);
  if (idx === -1 || list[idx][key] === value) return;
  const updated = [...list];
  updated[idx] = { ...updated[idx], [key]: value };
  setWarranties(updated);
  state.warranty = updated[idx];
}

async function saveNotes() {
  if (!dom || !state.warrantyId || !state.warranty) {
    showToast(tNotes('messages.warranty_not_found_refresh', 'Warranty not found'), 'error');
    return;
  }
  const noteValue = dom.textarea.value.trim();
  if (!validateDuration(state.warranty)) {
    showToast(tNotes('messages.invalid_warranty_duration_before_notes', 'Cannot save notes until warranty duration is valid.'), 'error', 7000);
    return;
  }
  const token = getToken();
  if (!token) {
    showToast(tNotes('messages.authentication_required', 'Authentication required'), 'error');
    return;
  }
  try {
    showLoadingSpinner();
    const res = await fetch(`/api/warranties/${state.warrantyId}`, {
      method: 'PUT',
      headers: { Authorization: `Bearer ${token}` },
      body: buildFormData(state.warranty, noteValue),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `Failed to update note (Status: ${res.status})`);
    hideLoadingSpinner();
    showToast(tNotes('messages.note_updated_successfully', 'Note updated'), 'success');
    patchStoreWarranty('notes', noteValue);
    if (!noteValue && !(dom.thread?.children.length > 0)) hideModal();
    else {
      dom.content.textContent = noteValue;
      setEditMode(false);
    }
    await refreshWarranties();
  } catch (error) {
    hideLoadingSpinner();
    console.error('[notes] Failed to update note', error);
    showToast(error.message || tNotes('messages.failed_to_update_note', 'Failed to update note'), 'error');
  }
}

function canDeleteNoteEntry(entry) {
  const user = window.auth?.getCurrentUser?.() || null;
  if (!user) return false;
  return Boolean(user.is_admin) || Number(entry.user_id) === Number(user.id) || (state.warranty && Number(state.warranty.user_id) === Number(user.id));
}

function renderNoteEntries(entries) {
  if (!dom?.thread) return;
  dom.thread.innerHTML = '';
  if (!Array.isArray(entries) || !entries.length) {
    if (dom.threadHeader) dom.threadHeader.style.display = 'none';
    return;
  }
  if (dom.threadHeader) dom.threadHeader.style.display = '';
  if (dom.sortSelect) dom.sortSelect.value = state.sortOrder;

  for (const entry of sortNoteEntries(entries, state.sortOrder)) {
    const row = el('div', 'note-entry');
    const content = el('div', 'note-entry-content');
    const meta = el('div', 'note-entry-meta');
    const when = entry.created_at ? new Date(entry.created_at).toLocaleString() : '';
    meta.textContent = entry.username + ' - ' + when;
    const text = el('div', 'note-entry-text');
    text.textContent = entry.text;
    content.appendChild(meta);
    content.appendChild(text);
    row.appendChild(content);

    if (canDeleteNoteEntry(entry)) {
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'note-entry-delete';
      const deleteLabel = entry.username ? `Delete note by ${entry.username}` : 'Delete note';
      del.setAttribute('aria-label', deleteLabel);
      del.title = 'Delete note';
      const icon = document.createElement('i');
      icon.className = 'fas fa-trash';
      icon.setAttribute('aria-hidden', 'true');
      del.appendChild(icon);
      del.addEventListener('click', () => deleteNoteEntry(entry.id));
      row.appendChild(del);
    }
    dom.thread.appendChild(row);
  }
}

async function loadNoteEntries() {
  const token = getToken();
  if (!dom || !state.warrantyId || !token) return;
  const reqToken = ++noteEntriesRequestToken;
  const reqId = state.warrantyId;
  try {
    const res = await fetch(`/api/warranties/${state.warrantyId}/notes`, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) return;
    const entries = await res.json();
    if (reqToken !== noteEntriesRequestToken || state.warrantyId !== reqId) return;
    state.entries = Array.isArray(entries) ? entries : [];
    renderNoteEntries(state.entries);
    patchStoreWarranty('note_entry_count', state.entries.length);
  } catch (error) {
    console.error('[notes] Failed to load note entries', error);
  }
}

async function addNoteEntry() {
  if (!dom || !state.warrantyId || !canEditWarranty(state.warranty)) return;
  const text = dom.addTextarea.value.trim();
  if (!text) return;
  const token = getToken();
  if (!token) {
    showToast(tNotes('messages.authentication_required', 'Authentication required'), 'error');
    return;
  }
  if (dom.addBtn?.disabled) return;
  if (dom.addBtn) dom.addBtn.disabled = true;
  try {
    const res = await fetch(`/api/warranties/${state.warrantyId}/notes`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `Failed to add note (Status: ${res.status})`);
    dom.addTextarea.value = '';
    await loadNoteEntries();
    await refreshWarranties();
  } catch (error) {
    console.error('[notes] Failed to add note entry', error);
    showToast(error.message || 'Failed to add note', 'error');
  } finally {
    if (dom?.addBtn) dom.addBtn.disabled = false;
  }
}

async function deleteNoteEntry(entryId) {
  const token = getToken();
  if (!dom || !state.warrantyId || !token) return;
  try {
    const res = await fetch(`/api/warranties/${state.warrantyId}/notes/${entryId}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `Failed to delete note (Status: ${res.status})`);
    await loadNoteEntries();
    await refreshWarranties();
  } catch (error) {
    console.error('[notes] Failed to delete note entry', error);
    showToast(error.message || 'Failed to delete note', 'error');
  }
}

export function showNotesModal(notes, warrantyOrId = null) {
  const refs = ensureModal();
  const warranty = warrantyOrId && typeof warrantyOrId === 'object' && warrantyOrId.id ? warrantyOrId : resolveWarranty(warrantyOrId);
  Object.assign(state, {
    warrantyId: warranty?.id || (typeof warrantyOrId === 'number' ? warrantyOrId : null),
    warranty: warranty || null,
    entries: [],
    sortOrder: loadSavedSortOrder(),
  });
  if (!refs.modal) return;

  const setText = (node, key, fallback) => { if (node) node.textContent = tNotes(key, fallback); };
  setText(refs.modal.querySelector('.modal-title'), 'warranties.notes_title', 'Warranty Notes');
  setText(refs.threadTitle, 'warranties.team_notes', 'Team Notes');
  setText(refs.sortLabel, 'filters.sort_by', 'Sort By');
  if (refs.sortSelect) {
    setText(refs.sortSelect.querySelector('option[value="newest"]'), 'warranties.notes_sort_newest', 'Newest first');
    setText(refs.sortSelect.querySelector('option[value="oldest"]'), 'warranties.notes_sort_oldest', 'Oldest first');
    refs.sortSelect.value = state.sortOrder;
  }
  if (refs.addTextarea) {
    refs.addTextarea.placeholder = tNotes('warranties.team_note_placeholder', 'Add a note for the team...');
    refs.addTextarea.value = '';
  }
  setText(refs.addBtn, 'actions.add_note', 'Add Note');
  setText(refs.editBtn, 'actions.edit_notes', 'Edit Notes');
  setText(refs.editWarrantyBtn, 'actions.edit_warranty', 'Edit Warranty');
  setText(refs.saveBtn, 'actions.save', 'Save');
  setText(refs.cancelBtn, 'actions.cancel', 'Cancel');

  const contentText = typeof notes === 'string' ? notes : warranty?.notes || '';
  refs.content.textContent = contentText || '';
  refs.textarea.value = contentText || '';
  if (refs.threadHeader) refs.threadHeader.style.display = 'none';
  if (refs.thread) refs.thread.innerHTML = '';

  const canEdit = canEditWarranty(warranty);
  if (refs.addBox) refs.addBox.style.display = canEdit ? '' : 'none';
  if (refs.editWarrantyBtn) {
    refs.editWarrantyBtn.disabled = !canEdit;
    if (canEdit) refs.editWarrantyBtn.removeAttribute('title');
    else refs.editWarrantyBtn.title = tNotes('warranties.view_only_not_your_warranty', 'View only - not your warranty');
  }
  if (refs.editBtn) {
    refs.editBtn.disabled = !canEdit;
    if (canEdit) refs.editBtn.removeAttribute('title');
    else refs.editBtn.title = tNotes('warranties.view_only_not_your_warranty', 'View only - not your warranty');
  }
  setEditMode(false);
  loadNoteEntries();
  refs.modal.classList.add('active');
}

export const init = () => ensureModal();

if (typeof window !== 'undefined') {
  window.components = window.components || {};
  window.components.notes = { init, showNotesModal, sortNoteEntries };
  window.showNotesModal = showNotesModal;
}
