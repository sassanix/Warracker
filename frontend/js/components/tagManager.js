import {
  getAllTags, setAllTags, getSelectedTags, setSelectedTags, getEditSelectedTags, setEditSelectedTags,
  getWarranties, setWarranties, areWarrantiesLoaded, wasLastLoadedArchived, didLastLoadIncludeArchived,
} from '../store.js';
import { getTags as fetchTags, createTagRequest, updateTagRequest, deleteTagRequest } from '../services/apiService.js';
import { el, showToast, showLoadingSpinner, hideLoadingSpinner } from './ui.js';
import { renderWarrantiesList } from './warrantyRenderer.js';
import { ensureSharedModals } from './sharedModals.js';

function escapeHtml(text) {
  if (text === null || text === undefined) return '';
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
  return String(text).replace(/[&<>"']/g, (m) => map[m]);
}

function t(key, options = {}) {
  return window.i18next?.t?.(key, options) || window.i18n?.t?.(key, options) || window.t?.(key, options) || options.defaultValue || key;
}

const $ = (id) => document.getElementById(id);
const state = { listenersBound: false };
let tagsLoadPromise = null;
let tagsLoaded = false;

function updateWarrantiesInStore(mapper) {
  const current = getWarranties();
  if (!Array.isArray(current) || !current.length) return;
  let changed = false;
  const updated = current.map((w) => {
    if (!Array.isArray(w.tags)) return w;
    const next = mapper(w.tags);
    if (next === w.tags) return w;
    changed = true;
    return { ...w, tags: next };
  });
  if (!changed) return;
  setWarranties(updated, {
    warrantiesLoaded: areWarrantiesLoaded(),
    lastLoadedArchived: wasLastLoadedArchived(),
    lastLoadedIncludesArchived: didLastLoadIncludeArchived(),
  });
  if (!window.warrantyListController) renderWarrantiesList(updated);
}

const dispatchTagsUpdatedEvent = () =>
  window.dispatchEvent(new CustomEvent('tags:updated', { detail: { tags: getAllTags() } }));

export async function loadTags(force = false) {
  if (!force && (tagsLoaded || getAllTags().length > 0)) return getAllTags();
  if (!force && tagsLoadPromise) return tagsLoadPromise;
  if (typeof localStorage === 'undefined' || !localStorage.getItem('auth_token')) return [];

  const loadPromise = (async () => {
    try {
      const tags = await fetchTags(force);
      const normalized = Array.isArray(tags) ? tags : [];
      setAllTags(normalized);
      tagsLoaded = true;
      dispatchTagsUpdatedEvent();
      return normalized;
    } catch (error) {
      console.error('[tagManager] Failed to load tags', error);
      setAllTags([]);
      return [];
    } finally {
      if (tagsLoadPromise === loadPromise) tagsLoadPromise = null;
    }
  })();
  tagsLoadPromise = loadPromise;
  return loadPromise;
}

const ensureTagsLoaded = () => { if (!tagsLoaded && !getAllTags().length) loadTags().catch(() => {}); };

function renderDropdownList(container, tags, selected, onSelect, searchTerm = '') {
  if (!container) return;
  container.innerHTML = '';
  const normalized = searchTerm.trim().toLowerCase();
  const filtered = tags.filter((tag) => !normalized || tag.name.toLowerCase().includes(normalized));

  if (normalized && !filtered.some((tag) => tag.name.toLowerCase() === normalized)) {
    const createOption = el('div', 'tag-option create-tag');
    const createText = window.i18next?.t('tags.create_with_name', { name: searchTerm, defaultValue: `Create "${searchTerm}"` }) || `Create "${searchTerm}"`;
    createOption.innerHTML = `<i class="fas fa-plus"></i> ${escapeHtml(createText)}`;
    createOption.addEventListener('click', async () => {
      try { onSelect(await createTag(searchTerm), false); }
      finally { container.classList.remove('show'); }
    });
    container.appendChild(createOption);
  }

  for (const tag of filtered) {
    const option = el('div', 'tag-option');
    const isSelected = selected.some((s) => s.id === tag.id);
    option.innerHTML = `<span class="tag-color" style="background-color: ${escapeHtml(tag.color)}"></span>${escapeHtml(tag.name)}<span class="tag-status">${isSelected ? '<i class="fas fa-check"></i>' : ''}</span>`;
    option.addEventListener('click', () => onSelect(tag, isSelected));
    container.appendChild(option);
  }
  container.classList.add('show');
}

function toggleTagSelection(isEdit, tag, isSelected, searchTerm) {
  const getter = isEdit ? getEditSelectedTags : getSelectedTags;
  const setter = isEdit ? setEditSelectedTags : setSelectedTags;
  setter(isSelected ? getter().filter((x) => x.id !== tag.id) : [...getter(), tag]);
  if (isEdit) { renderEditSelectedTags(); renderEditTagsList(searchTerm); }
  else { renderSelectedTags(); window.updateSummary?.(); renderTagsList(searchTerm); }
}

export function renderTagsList(searchTerm = '') {
  const input = $('tagSearch');
  const list = $('tagsList');
  if (!input || !list) return;
  ensureTagsLoaded();
  renderDropdownList(list, getAllTags(), getSelectedTags(), (tag, sel) => toggleTagSelection(false, tag, sel, searchTerm), searchTerm || input.value);
}

export function renderEditTagsList(searchTerm = '') {
  const list = $('editTagsList');
  if (!list) return;
  ensureTagsLoaded();
  renderDropdownList(list, getAllTags(), getEditSelectedTags(), (tag, sel) => toggleTagSelection(true, tag, sel, searchTerm), searchTerm);
}

function renderTagChips(containerId, getTagsFn, setTagsFn, onAfterRemove) {
  const container = $(containerId);
  if (!container) return;
  container.innerHTML = '';
  const tags = getTagsFn();
  if (!tags.length) {
    container.appendChild(el('span', 'no-tags-selected', t('tags.no_selected', { defaultValue: 'No tags selected' })));
    return;
  }
  for (const tag of tags) {
    const chip = el('span', 'tag');
    chip.style.backgroundColor = tag.color;
    chip.style.color = getContrastColor(tag.color);
    chip.innerHTML = `${escapeHtml(tag.name)} <span class="remove-tag" data-id="${tag.id}">&times;</span>`;
    chip.querySelector('.remove-tag').addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      setTagsFn(getTagsFn().filter((x) => x.id !== tag.id));
      onAfterRemove();
    });
    container.appendChild(chip);
  }
}

export const renderSelectedTags = () => renderTagChips('selectedTags', getSelectedTags, setSelectedTags, () => { renderSelectedTags(); window.updateSummary?.(); });
export const renderEditSelectedTags = () => renderTagChips('editSelectedTags', getEditSelectedTags, setEditSelectedTags, renderEditSelectedTags);

function getContrastColor(hex) {
  if (!hex || !hex.startsWith('#') || hex.length < 7) return '#000000';
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  return (r * 299 + g * 587 + b * 114) / 1000 >= 128 ? '#000000' : '#ffffff';
}

export async function createTag(name, color) {
  const trimmed = (name || '').trim();
  if (!trimmed) {
    showToast(t('messages.tag_name_required', { defaultValue: 'Tag name is required' }), 'error');
    throw new Error('Tag name required');
  }
  const chosenColor = color || `#${Math.floor(Math.random() * 16777215).toString(16).padStart(6, '0')}`;
  try {
    const tag = await createTagRequest({ name: trimmed, color: chosenColor });
    setAllTags([...getAllTags(), tag]);
    showToast(t('messages.tag_created_successfully', { defaultValue: 'Tag created' }), 'success');
    dispatchTagsUpdatedEvent();
    return tag;
  } catch (error) {
    showToast(error.message || t('messages.failed_to_create_tag', { defaultValue: 'Failed to create tag' }), 'error');
    throw error;
  }
}

export async function updateTag(id, name, color) {
  try {
    const resolvedColor = color || getAllTags().find((x) => x.id === id)?.color || '#808080';
    const updated = await updateTagRequest(id, { name, color: resolvedColor });
    await loadTags(true);
    const patch = (list) => list.map((x) => (x.id === updated.id ? { ...x, name: updated.name, color: updated.color } : x));
    setSelectedTags(patch(getSelectedTags()));
    setEditSelectedTags(patch(getEditSelectedTags()));
    updateWarrantiesInStore(patch);
    renderExistingTags();
    renderSelectedTags();
    renderEditSelectedTags();
    dispatchTagsUpdatedEvent();
    showToast(t('messages.tag_updated_successfully', { defaultValue: 'Tag updated' }), 'success');
  } catch (error) {
    showToast(error.message || t('messages.failed_to_update_tag', { defaultValue: 'Failed to update tag' }), 'error');
  }
}

export async function deleteTag(id) {
  if (!window.confirm(t('tags.confirm_delete', { defaultValue: 'Delete this tag?' }))) return;
  try {
    showLoadingSpinner();
    await deleteTagRequest(id);
    const drop = (list) => list.filter((x) => x.id !== id);
    setAllTags(drop(getAllTags()));
    setSelectedTags(drop(getSelectedTags()));
    setEditSelectedTags(drop(getEditSelectedTags()));
    updateWarrantiesInStore(drop);
    renderExistingTags();
    renderSelectedTags();
    renderEditSelectedTags();
    dispatchTagsUpdatedEvent();
    showToast(t('messages.tag_deleted_successfully', { defaultValue: 'Tag deleted' }), 'success');
  } catch (error) {
    showToast(error.message || t('messages.failed_to_delete_tag', { defaultValue: 'Failed to delete tag' }), 'error');
  } finally {
    hideLoadingSpinner();
  }
}

export function openTagManagementModal() {
  ensureSharedModals();
  const modal = $('tagManagementModal');
  if (!modal) return;
  ensureTagsLoaded();
  renderExistingTags();
  modal.style.display = '';
  modal.classList.add('active');
}

export function renderExistingTags() {
  const container = $('existingTags');
  if (!container) return;
  container.innerHTML = '';
  const tags = getAllTags();
  const wrapper = el('div', 'table-responsive');
  const table = el('table', 'tag-management-table');
  const thead = el('thead');
  thead.innerHTML = `<tr><th>${t('tags.color', { defaultValue: 'Color' })}</th><th>${t('tags.name', { defaultValue: 'Name' })}</th><th>${t('tags.actions', { defaultValue: 'Actions' })}</th></tr>`;
  const tbody = el('tbody');
  if (!tags.length) {
    const row = el('tr');
    row.innerHTML = `<td colspan="3"><div class="no-tags">${t('messages.no_tags_created_yet', { defaultValue: 'No tags created yet' })}</div></td>`;
    tbody.appendChild(row);
  } else {
    for (const tag of tags) {
      const row = el('tr', 'existing-tag-row');
      row.dataset.id = String(tag.id);
      row.innerHTML = `
        <td><div class="tag-color-swatch-container">
          <div class="tag-color-swatch" style="background-color: ${escapeHtml(tag.color)}" aria-label="${escapeHtml(tag.name)}"></div>
          <input type="color" class="tag-color-input-hidden" value="${escapeHtml(tag.color)}" aria-label="${t('tags.pick_color', { defaultValue: 'Pick color' })}" />
        </div></td>
        <td>
          <span class="tag-name-display">${escapeHtml(tag.name)}</span>
          <input type="text" class="form-control tag-name-input" value="${escapeHtml(tag.name)}" />
        </td>
        <td class="tag-actions">
          <div class="view-actions">
            <button class="btn btn-sm btn-secondary edit-tag"><i class="fas fa-edit"></i></button>
            <button class="btn btn-sm btn-danger delete-tag"><i class="fas fa-trash"></i></button>
          </div>
          <div class="edit-actions">
            <button class="btn btn-sm btn-primary save-tag"><i class="fas fa-check"></i></button>
            <button class="btn btn-sm btn-secondary cancel-edit"><i class="fas fa-times"></i></button>
          </div>
        </td>`;
      tbody.appendChild(row);
    }
  }
  table.append(thead, tbody);
  wrapper.appendChild(table);
  container.appendChild(wrapper);
  bindTagManagementDelegates();
}

function setRowEditing(row, editing) {
  const disp = row.querySelector('.tag-name-display');
  const inp = row.querySelector('.tag-name-input');
  const view = row.querySelector('.view-actions');
  const edit = row.querySelector('.edit-actions');
  if (disp) disp.style.display = editing ? 'none' : '';
  if (inp) inp.style.display = editing ? 'block' : 'none';
  if (view) view.style.display = editing ? 'none' : '';
  if (edit) edit.style.display = editing ? 'flex' : 'none';
  row.classList.toggle('editing', editing);
}

function bindTagManagementDelegates() {
  if (state.listenersBound) return;
  const container = $('existingTags');
  if (!container || container.dataset.tmListenersAttached === 'true') return;
  state.listenersBound = true;
  container.dataset.tmListenersAttached = 'true';

  container.addEventListener('click', (e) => {
    const row = e.target.closest('tr.existing-tag-row');
    const id = row ? parseInt(row.dataset.id, 10) : NaN;
    if (!row || Number.isNaN(id)) return;
    if (e.target.closest('.edit-tag')) return setRowEditing(row, true);
    if (e.target.closest('.cancel-edit')) return setRowEditing(row, false);
    if (e.target.closest('.delete-tag')) return deleteTag(id);
    if (e.target.closest('.save-tag')) {
      const name = row.querySelector('.tag-name-input')?.value.trim() || '';
      if (!name) return showToast(t('messages.tag_name_required', { defaultValue: 'Tag name is required' }), 'error');
      updateTag(id, name, row.querySelector('.tag-color-input-hidden')?.value);
      setRowEditing(row, false);
    }
  });

  container.addEventListener('input', (e) => {
    if (!e.target.matches('.tag-color-input-hidden')) return;
    const swatch = e.target.closest('tr.existing-tag-row')?.querySelector('.tag-color-swatch');
    if (swatch) swatch.style.backgroundColor = e.target.value;
  });

  container.addEventListener('change', (e) => {
    if (!e.target.matches('.tag-color-input-hidden')) return;
    const row = e.target.closest('tr.existing-tag-row');
    const id = row ? parseInt(row.dataset.id, 10) : NaN;
    if (!row || Number.isNaN(id)) return;
    const inp = row.querySelector('.tag-name-input');
    const name = inp && inp.style.display !== 'none' ? inp.value.trim() : (row.querySelector('.tag-name-display')?.textContent.trim() || '');
    if (!name) return showToast(t('messages.tag_name_required', { defaultValue: 'Tag name is required' }), 'error');
    updateTag(id, name, e.target.value);
  });
}

export function addTagManagementEventListeners() {
  const modal = $('tagManagementModal');
  if (!modal || modal.dataset.listenersBound === 'true') return;
  modal.dataset.listenersBound = 'true';
  const form = $('newTagForm');
  if (form && form.dataset.tagFormBound !== 'true') {
    form.dataset.tagFormBound = 'true';
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const nameInput = $('newTagName');
      const colorInput = $('newTagColor');
      const name = nameInput?.value.trim() || '';
      if (!name) return showToast(t('messages.tag_name_required', { defaultValue: 'Tag name is required' }), 'error');
      try {
        await createTag(name, colorInput?.value || '#808080');
        renderExistingTags();
        renderSelectedTags();
        renderEditSelectedTags();
        if (nameInput) nameInput.value = '';
        if (colorInput) colorInput.value = '#808080';
      } catch (error) {
        showToast(error.message || t('messages.failed_to_create_tag', { defaultValue: 'Failed to create tag' }), 'error');
      }
    });
  }
}

export function init() {
  ensureTagsLoaded();
  const searchInput = $('tagSearch');
  const list = $('tagsList');
  const manageBtn = $('manageTagsBtn');
  if (searchInput && list && manageBtn) {
    searchInput.addEventListener('focus', () => renderTagsList(searchInput.value));
    searchInput.addEventListener('input', () => renderTagsList(searchInput.value));
    document.addEventListener('click', (e) => { if (!searchInput.contains(e.target) && !list.contains(e.target)) list.classList.remove('show'); });
    manageBtn.addEventListener('click', (e) => { e.preventDefault(); openTagManagementModal(); });
  }
  renderSelectedTags();
  addTagManagementEventListeners();
  const globalBtn = $('globalManageTagsBtn');
  if (globalBtn && !globalBtn._tagBound && !globalBtn._wlcBound) {
    globalBtn.addEventListener('click', async (e) => { e.preventDefault(); await loadTags(true); openTagManagementModal(); });
    globalBtn._tagBound = true;
  }
}

if (typeof window !== 'undefined') {
  window.components = window.components || {};
  window.components.tagManager = {
    init, loadTags, renderTagsList, renderEditTagsList, renderSelectedTags, renderEditSelectedTags,
    createTag, updateTag, deleteTag, openTagManagementModal, renderExistingTags, addTagManagementEventListeners,
  };
  window.tagManager = window.components.tagManager;
}
