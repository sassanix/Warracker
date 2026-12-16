import authService from '../services/authService.js';
import { listWarranties, saveUserPreferences, getGlobalViewStatus } from '../services/apiService.js';
import {
  getFilters, updateFilter, setFilters, getWarranties as storeGetWarranties, getWarrantyById, getWarrantiesRef,
  setWarranties, areWarrantiesLoaded, getIsGlobalView, setIsGlobalView, getCurrentView, setCurrentView,
  getUserPreferencePrefix, setUserPreferencePrefix, getAllTags, wasLastLoadedArchived, didLastLoadIncludeArchived, StoreEvents,
} from '../store.js';
import { showLoading, hideLoading, showLoadingSpinner, hideLoadingSpinner, showToast, renderEmptyState, tr } from '../components/ui.js';
import { loadTags as loadTagsModule, openTagManagementModal } from '../components/tagManager.js';
import { renderWarrantiesList } from '../components/warrantyRenderer.js';
import { processWarrantyData } from '../lib/warrantyProcessing.js';
import { exportBackupZip, exportSingleWarranty, exportWarranties, handleImport as importCsv, showWarrantyQr, downloadWarrantyQr, copyWarrantyQrLink, closeQrModal, openQrScannerModal, scanQrFromFile, closeQrScannerModal, closeImportMergeModal } from '../components/importExport.js';
import { deleteWarranty as deleteWarrantyAction, toggleArchiveStatus as toggleArchive, toggleVoidStatus as toggleVoid, confirmArchive as confirmArchiveAction } from '../components/warrantyActions.js';
import { openEditModal } from '../components/editModal.js';

const DEFAULT_SCOPE = 'personal';
const VIEW_SCOPE_KEY = 'viewScope';
const $ = (id) => document.getElementById(id);

let inFlightLoad = null;
let loadRequestSeq = 0;
let scopeRequestToken = 0;
let isUpdatingWarrantiesFromLoad = false;
let viewControlsInitPromise = null;

export const waitForInFlightLoad = () => (inFlightLoad ? inFlightLoad.promise : Promise.resolve());

function getPreferenceKeyPrefix() {
  const user = authService.getCurrentUser();
  if (user && typeof user.is_admin === 'boolean') {
    const resolved = user.is_admin ? 'admin_' : 'user_';
    if (getUserPreferencePrefix() !== resolved) setUserPreferencePrefix(resolved);
    return resolved;
  }
  return getUserPreferencePrefix() || 'user_';
}

const saveViewScopePreference = (scope) => localStorage.setItem(`${getPreferenceKeyPrefix()}${VIEW_SCOPE_KEY}`, scope);
const loadViewScopePreference = () => localStorage.getItem(`${getPreferenceKeyPrefix()}${VIEW_SCOPE_KEY}`) || DEFAULT_SCOPE;

function updateViewIcon(viewType, icon) {
  if (!icon) return;
  const map = { list: ['fa-list', 'List'], table: ['fa-table', 'Table'] };
  const [cls, label] = map[viewType] || ['fa-th-large', 'Grid'];
  icon.className = `fas ${cls}`;
  icon.setAttribute('aria-label', label);
}

function updateWarrantiesPanelTitle(isGlobal = false) {
  const title = $('warrantiesPanelTitle');
  if (!title) return;
  title.textContent = isGlobal
    ? tr('warranties.title_global', "All Users' Warranties")
    : tr('warranties.title', 'Your Warranties');
}

function updateScopeUI(scope) {
  const isGlobal = scope === 'global';
  const icon = $('currentScopeIcon');
  if (icon) {
    icon.className = `fas ${isGlobal ? 'fa-globe' : 'fa-user'}`;
    icon.setAttribute('aria-label', isGlobal ? 'Global' : 'Personal');
  }
  for (const [id, active] of [
    ['personalViewBtn', !isGlobal], ['globalViewBtn', isGlobal],
    ['scopePersonalOption', !isGlobal], ['scopeGlobalOption', isGlobal],
  ]) {
    $(id)?.classList.toggle('active', active);
  }
  updateWarrantiesPanelTitle(isGlobal);
}

function commitLoadedWarranties(isGlobal, list, meta) {
  isUpdatingWarrantiesFromLoad = true;
  try {
    setIsGlobalView(isGlobal);
    setWarranties(list, meta);
  } finally {
    isUpdatingWarrantiesFromLoad = false;
  }
}

let deepLinkHandled = false;

async function openDeepLinkedWarranty() {
  if (deepLinkHandled) return;
  const params = new URLSearchParams(window.location.search);
  const raw = params.get('warranty');
  if (!raw || !/^\d+$/.test(raw)) return;
  const id = Number.parseInt(raw, 10);
  if (!Number.isFinite(id)) return;
  deepLinkHandled = true;
  try {
    params.delete('warranty');
    const qs = params.toString();
    window.history.replaceState({}, document.title, qs ? `${window.location.pathname}?${qs}` : window.location.pathname);
  } catch {}

  let warranty = getWarrantyById(id);
  if (!warranty) {
    try {
      const token = authService.getToken?.() || localStorage.getItem('auth_token');
      if (token) {
        const res = await fetch(`/api/warranties/${id}`, { headers: { Authorization: `Bearer ${token}` } });
        if (res.ok) {
          const fetched = await res.json();
          if (fetched && fetched.id) warranty = processWarrantyData(fetched.is_archived ? { ...fetched, __isArchived: true } : fetched);
        }
      }
    } catch (err) {
      console.error('[controller.openDeepLinkedWarranty] Fetch fallback error:', err);
    }
  }
  if (!warranty) {
    showToast(tr('messages.warranty_not_found', 'Warranty not found'), 'error');
    return;
  }
  const user = authService.getCurrentUser();
  const canEdit = Boolean(user?.is_admin) || (warranty.user_id != null && user?.id != null && Number(warranty.user_id) === Number(user.id));
  if (canEdit) openEditModal(warranty);
  else window.showNotesModal?.(warranty.notes, warranty);
}

export async function loadWarranties(isAuthenticatedOverride, options = {}) {
  const isAuthenticated = typeof isAuthenticatedOverride === 'boolean' ? isAuthenticatedOverride : authService.isAuthenticated();
  const filters = getFilters();
  const scope = isAuthenticated
    ? (options?.scopeOverride === 'global' || options?.scopeOverride === 'personal' ? options.scopeOverride : loadViewScopePreference())
    : DEFAULT_SCOPE;
  const loadKey = `${isAuthenticated}:${scope}:${filters.status}`;

  if (inFlightLoad?.key === loadKey) return inFlightLoad.promise;
  try { inFlightLoad?.controller?.abort(); } catch {}

  const myLoadSeq = ++loadRequestSeq;
  const abortController = typeof AbortController !== 'undefined' ? new AbortController() : null;

  const runLoad = (async () => {
    showLoading();
    try {
      loadViewPreference();
      if (!isAuthenticated) {
        if (myLoadSeq !== loadRequestSeq) return;
        renderEmptyState($('warrantiesList'), tr('messages.login_to_view_warranties', 'Please log in to view warranties.'));
        commitLoadedWarranties(false, [], { warrantiesLoaded: false, lastLoadedArchived: false, lastLoadedIncludesArchived: false });
        return;
      }

      updateScopeUI(scope);
      const lastLoadedArchived = filters.status === 'archived';
      const lastLoadedIncludesArchived = filters.status === 'all';

      const primary = await listWarranties({
        scope,
        archived: lastLoadedArchived,
        includeArchived: lastLoadedIncludesArchived,
        signal: abortController?.signal,
      });

      if (myLoadSeq !== loadRequestSeq || abortController?.signal?.aborted) return;
      if (!authService.isAuthenticated()) return;

      const today = new Date();
      today.setHours(0, 0, 0, 0);
      const processed = Array.isArray(primary)
        ? primary.map((w) => processWarrantyData(lastLoadedArchived || w.is_archived ? { ...w, __isArchived: true } : w, today))
        : [];
      isUpdatingWarrantiesFromLoad = true;
      try {
        setIsGlobalView(scope === 'global');
        setWarranties(processed, {
          warrantiesLoaded: true, lastLoadedArchived, lastLoadedIncludesArchived,
        });
      } finally {
        isUpdatingWarrantiesFromLoad = false;
      }

      if (!processed.length) {
        renderEmptyState($('warrantiesList'), tr('messages.no_warranties_found_add_first', 'No warranties yet. Add your first warranty to get started.'));
        openDeepLinkedWarranty();
        return;
      }
      populateAllFilters();
      applyFilters();
      openDeepLinkedWarranty();
    } catch (error) {
      if (error?.name === 'AbortError' || myLoadSeq !== loadRequestSeq) return;
      console.error('[controller.loadWarranties] Error:', error);
      commitLoadedWarranties(scope === 'global', [], { warrantiesLoaded: false, lastLoadedArchived: false, lastLoadedIncludesArchived: false });
      renderEmptyState($('warrantiesList'), tr('messages.error_loading_warranties_try_again', 'Error loading warranties. Please try again.'));
      showToast(error?.message || tr('messages.error_loading_warranties_try_again', 'Failed to load warranties'), 'error');
    } finally {
      if (myLoadSeq === loadRequestSeq) hideLoading();
    }
  })();

  const entry = { key: loadKey, promise: runLoad, controller: abortController };
  inFlightLoad = entry;
  try { return await runLoad; }
  finally { if (inFlightLoad === entry) inFlightLoad = null; }
}

export function applyFilters() {
  if (!areWarrantiesLoaded()) return;
  const filters = getFilters();
  const warranties = getWarrantiesRef();
  const wasArchived = wasLastLoadedArchived();
  const includesArchived = didLastLoadIncludeArchived();

  if (
    (filters.status === 'archived' && !wasArchived) ||
    (filters.status !== 'archived' && wasArchived) ||
    (filters.status === 'all' && !includesArchived)
  ) {
    loadWarranties();
    return;
  }

  const filterStatus = filters.status !== 'all' && filters.status !== 'archived';
  const tagId = filters.tag !== 'all' ? parseInt(filters.tag, 10) : null;
  const vendorLower = filters.vendor !== 'all' ? (filters.vendor || '').toLowerCase() : '';
  const typeLower = filters.warranty_type !== 'all' ? (filters.warranty_type || '').toLowerCase() : '';
  const search = (filters.search || '').toLowerCase();

  const filtered = !filterStatus && tagId === null && !vendorLower && !typeLower && !search
    ? warranties
    : warranties.filter((w) => {
      if (filterStatus && (w.is_archived || w.status !== filters.status)) return false;
      if (tagId !== null) {
        const hasTag = w._tagIdSet !== undefined ? Boolean(w._tagIdSet?.has(tagId)) : Array.isArray(w.tags) && w.tags.some((t) => t.id === tagId);
        if (!hasTag) return false;
      }
      if (vendorLower && (w._vendorLower ?? (w.vendor || '').toLowerCase()) !== vendorLower) return false;
      if (typeLower && (w._warrantyTypeLower ?? (w.warranty_type || '').toLowerCase()) !== typeLower) return false;
      if (search) {
        if (w._searchText !== undefined) return w._searchText.includes(search);
        return (w.product_name || '').toLowerCase().includes(search)
          || (Array.isArray(w.tags) && w.tags.some((t) => (t.name || '').toLowerCase().includes(search)))
          || (w.notes || '').toLowerCase().includes(search)
          || (w.vendor || '').toLowerCase().includes(search)
          || (w.model_number || '').toLowerCase().includes(search)
          || (Array.isArray(w.serial_numbers) && w.serial_numbers.some((sn) => sn && String(sn).toLowerCase().includes(search)));
      }
      return true;
    });

  renderWarrantiesList(filtered);
}

export const renderWarranties = () => window.renderWarranties?.();
export const filterWarranties = () => window.filterWarranties?.();

function replaceSelectOptions(selectEl, items, getVal, getLabel) {
  if (!selectEl) return;
  const prev = selectEl.value;
  while (selectEl.options.length > 1) selectEl.remove(1);
  if (!items.length) return;
  const frag = document.createDocumentFragment();
  for (const item of items) {
    const opt = document.createElement('option');
    opt.value = getVal(item);
    opt.textContent = getLabel(item);
    frag.appendChild(opt);
  }
  selectEl.appendChild(frag);
  if (prev && Array.from(selectEl.options).some((o) => o.value === prev)) selectEl.value = prev;
}

const capFirst = (s) => s.charAt(0).toUpperCase() + s.slice(1);

export function populateAllFilters({ tags = true, vendors = true, types = true } = {}) {
  const tagEl = tags ? $('tagFilter') : null;
  const vendorEl = vendors ? $('vendorFilter') : null;
  const typeEl = types ? $('warrantyTypeFilter') : null;
  if (!tagEl && !vendorEl && !typeEl) return;

  const uniqueTags = new Map();
  const uniqueVendors = new Set();
  const uniqueTypes = new Set();
  for (const w of getWarrantiesRef()) {
    if (tagEl && Array.isArray(w.tags)) {
      for (const tag of w.tags) if (tag && !uniqueTags.has(tag.id)) uniqueTags.set(tag.id, tag);
    }
    if (vendorEl && w.vendor) {
      const v = w._vendorLower ?? w.vendor.trim().toLowerCase();
      if (v) uniqueVendors.add(v);
    }
    if (typeEl && w.warranty_type) {
      const wt = w._warrantyTypeLower ?? w.warranty_type.trim().toLowerCase();
      if (wt) uniqueTypes.add(wt);
    }
  }
  if (tagEl) replaceSelectOptions(tagEl, [...uniqueTags.values()].sort((a, b) => a.name.localeCompare(b.name)), (t) => t.id, (t) => t.name);
  if (vendorEl) replaceSelectOptions(vendorEl, [...uniqueVendors].sort((a, b) => a.localeCompare(b)), (v) => v, capFirst);
  if (typeEl) replaceSelectOptions(typeEl, [...uniqueTypes].sort((a, b) => a.localeCompare(b)), (t) => t, capFirst);
}

export const populateTagFilter = () => populateAllFilters({ tags: true, vendors: false, types: false });
export const populateVendorFilter = () => populateAllFilters({ tags: false, vendors: true, types: false });
export const populateWarrantyTypeFilter = () => populateAllFilters({ tags: false, vendors: false, types: true });

export function applyFilterBatch(nextFilters = {}) {
  setFilters(nextFilters);
  saveFilterPreferences();
}

export function clearAllFilters() {
  setFilters({ status: 'all', tag: 'all', vendor: 'all', warranty_type: 'all', search: '' });
  saveFilterPreferences();
}

export async function saveFilterPreferences(saveToApi = true) {
  try {
    const f = getFilters();
    const saved = {
      status: f.status || 'all', tag: f.tag || 'all', vendor: f.vendor || 'all',
      warranty_type: f.warranty_type || 'all', search: f.search || '', sortBy: f.sortBy || 'expiration',
    };
    localStorage.setItem(`${getPreferenceKeyPrefix()}warrantyFilters`, JSON.stringify(saved));
    if (saveToApi && authService.isAuthenticated()) {
      await saveUserPreferences({ saved_filters: saved }).catch((e) => console.error('[Filters] API save error:', e));
    }
  } catch (e) {
    console.warn('Failed to save filter preferences', e);
  }
}

export async function switchView(viewType, saveToApi = true, reapplyFilters = true) {
  const next = viewType || getCurrentView() || 'grid';
  setCurrentView(next);
  const prefix = getPreferenceKeyPrefix();
  if (localStorage.getItem(`${prefix}defaultView`) !== next) {
    localStorage.setItem(`${prefix}defaultView`, next);
    localStorage.setItem(`${prefix}warrantyView`, next);
    localStorage.setItem('viewPreference', next);
  }
  if (saveToApi && authService.isAuthenticated()) {
    await saveUserPreferences({ default_view: next }).catch((e) => console.error('[switchView] API save error:', e));
  }

  const list = $('warrantiesList');
  if (list) {
    list.classList.remove('grid-view', 'list-view', 'table-view');
    list.classList.add(`${next}-view`);
  }
  const btns = { grid: $('gridViewBtn'), list: $('listViewBtn'), table: $('tableViewBtn') };
  if (Object.values(btns).every(Boolean)) {
    for (const [k, btn] of Object.entries(btns)) btn.classList.toggle('active', k === next);
  }
  document.querySelector('.table-view-header')?.classList.toggle('visible', next === 'table');
  updateViewIcon(next, $('currentViewIcon'));
  await saveFilterPreferences(false).catch(() => {});
  if (reapplyFilters && storeGetWarranties().length > 0) applyFilters();
}

export function loadViewPreference() {
  const prefix = getPreferenceKeyPrefix();
  const saved = localStorage.getItem(`${prefix}defaultView`) || localStorage.getItem('viewPreference') || localStorage.getItem(`${prefix}warrantyView`) || 'grid';
  switchView(saved, false, false);
}

async function switchScope(scope, expectedScopeToken) {
  const myToken = expectedScopeToken ?? ++scopeRequestToken;
  saveViewScopePreference(scope);
  updateScopeUI(scope);
  try {
    await loadWarranties(authService.isAuthenticated(), { scopeOverride: scope });
  } catch (error) {
    if (myToken !== scopeRequestToken) return;
    console.error('[warrantyListController] Error switching scope', error);
    showToast(tr(scope === 'global' ? 'messages.error_loading_global_warranties' : 'messages.error_loading_personal_warranties', 'Failed to load warranties'), 'error');
  }
}

export const switchToPersonalView = () => switchScope('personal');

export async function switchToGlobalView() {
  const myToken = ++scopeRequestToken;
  let enabled = true;
  try { enabled = Boolean((await getGlobalViewStatus())?.enabled); }
  catch (e) { console.error('[warrantyListController] Failed to check global view status', e); }
  if (myToken !== scopeRequestToken) return;
  if (!enabled) return showToast(tr('messages.global_view_disabled', 'Global view is disabled'), 'error');
  return switchScope('global', myToken);
}

export async function initViewControls(force = false) {
  if (!authService.getToken()) return;
  if (!force && viewControlsInitPromise) return viewControlsInitPromise;
  const runInit = (async () => {
    const scopeDropdown = $('scopeDropdown');
    const adminSwitcher = $('adminViewSwitcher');
    try {
      const enabled = Boolean((await getGlobalViewStatus())?.enabled);
      if (adminSwitcher) adminSwitcher.style.display = 'none';
      if (scopeDropdown) scopeDropdown.style.display = enabled ? 'block' : 'none';
      if (!enabled) {
        if (loadViewScopePreference() === 'global') saveViewScopePreference('personal');
        if (getIsGlobalView()) await switchScope('personal');
      } else {
        updateScopeUI(loadViewScopePreference());
      }
    } catch (error) {
      if (viewControlsInitPromise === runInit) viewControlsInitPromise = null;
      console.error('[warrantyListController] initViewControls failed', error);
      if (scopeDropdown) scopeDropdown.style.display = 'block';
    }
  })();
  viewControlsInitPromise = runInit;
  return runInit;
}

export function loadFilterAndSortPreferences() {
  try {
    const raw = localStorage.getItem(`${getPreferenceKeyPrefix()}warrantyFilters`);
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (!saved || typeof saved !== 'object') return;

    const existing = getFilters();
    const next = {};
    for (const [k, fallback] of [
      ['status', existing.status], ['tag', existing.tag], ['vendor', existing.vendor],
      ['warranty_type', existing.warranty_type], ['search', ''], ['sortBy', existing.sortBy],
    ]) {
      if (saved[k] === undefined) continue;
      const val = k === 'search' ? (saved[k] || '') : (saved[k] || fallback);
      if (val !== existing[k]) next[k] = val;
    }
    if (Object.keys(next).length) setFilters(next);

    const searchInput = $('searchWarranties');
    const clearBtn = $('clearSearch');
    if (searchInput && saved.search) {
      searchInput.value = saved.search;
      if (clearBtn) clearBtn.style.display = 'flex';
      searchInput.parentElement?.classList.add('active-search');
    }
  } catch (e) {
    console.warn('Failed to load filter/sort preferences', e);
  }
}

const bindOnce = (node, event, handler, flag = '_wlcBound') => {
  if (!node || node[flag]) return;
  node.addEventListener(event, handler);
  node[flag] = true;
};

export function initEventListeners() {
  bindOnce($('globalManageTagsBtn'), 'click', async () => {
    if (!getAllTags()?.length) {
      showLoadingSpinner();
      try { await loadTagsModule(); }
      catch (e) {
        console.error('Failed to load tags before opening modal:', e);
        showToast(tr('messages.could_not_load_tags', 'Could not load tags'), 'error');
        hideLoadingSpinner();
        return;
      }
      hideLoadingSpinner();
    }
    openTagManagementModal();
  });

  const nonBackdropClosable = new Set(['addWarrantyModal', 'editModal', 'claimsModal', 'claimFormModal', 'importMergeModal']);
  document.querySelectorAll('.modal-backdrop, [data-dismiss="modal"]').forEach((node) => {
    bindOnce(node, 'click', (e) => {
      if (e.target !== node && !e.target.matches('[data-dismiss="modal"]')) return;
      const modal = e.target.closest('.modal-backdrop');
      if (!modal || (nonBackdropClosable.has(modal.id) && e.target === modal)) return;
      if (modal.id === 'qrModal') { closeQrModal(); return; }
      if (modal.id === 'qrScannerModal') { closeQrScannerModal(); return; }
      if (modal.id === 'importMergeModal') { closeImportMergeModal(); return; }
      modal.classList.remove('active');
      if (modal.id === 'addWarrantyModal') window.resetAddWarrantyWizard?.();
    });
  });
  document.querySelectorAll('.modal').forEach((m) => bindOnce(m, 'click', (e) => e.stopPropagation()));

  const searchInput = $('searchWarranties');
  const clearSearchBtn = $('clearSearch');
  if (searchInput && !searchInput._wlcBound) {
    let timer;
    searchInput.addEventListener('input', () => {
      updateFilter('search', searchInput.value.toLowerCase(), { silent: true });
      if (clearSearchBtn) clearSearchBtn.style.display = searchInput.value ? 'flex' : 'none';
      searchInput.parentElement?.classList.toggle('active-search', Boolean(searchInput.value));
      clearTimeout(timer);
      timer = setTimeout(() => { applyFilters(); saveFilterPreferences(); }, 200);
    });
    searchInput._wlcBound = true;
  }
  bindOnce(clearSearchBtn, 'click', () => {
    if (!searchInput) return;
    searchInput.value = '';
    clearSearchBtn.style.display = 'none';
    searchInput.parentElement?.classList.remove('active-search');
    searchInput.focus();
    updateFilter('search', '', { force: true });
    saveFilterPreferences();
  });

  for (const [id, key] of [
    ['statusFilter', 'status'], ['tagFilter', 'tag'], ['vendorFilter', 'vendor'],
    ['warrantyTypeFilter', 'warranty_type'], ['sortBy', 'sortBy'],
  ]) {
    const sel = $(id);
    bindOnce(sel, 'change', () => { updateFilter(key, sel.value, { force: true }); saveFilterPreferences(); });
  }

  for (const [id, view] of [['gridViewBtn', 'grid'], ['listViewBtn', 'list'], ['tableViewBtn', 'table']]) {
    bindOnce($(id), 'click', () => switchView(view));
  }
  bindOnce($('personalViewBtn'), 'click', switchToPersonalView, '_scopeBound');
  bindOnce($('globalViewBtn'), 'click', switchToGlobalView, '_scopeBound');
  bindOnce($('scopePersonalOption'), 'click', () => { switchToPersonalView(); $('scopeMenu')?.classList.remove('active'); }, '_scopeBound');
  bindOnce($('scopeGlobalOption'), 'click', () => { switchToGlobalView(); $('scopeMenu')?.classList.remove('active'); }, '_scopeBound');

  if (!window._wlcStoreEventsBound) {
    window.addEventListener(StoreEvents.WARRANTIES_CHANGED, () => {
      if (isUpdatingWarrantiesFromLoad || !areWarrantiesLoaded()) return;
      populateAllFilters();
      applyFilters();
    });
    window.addEventListener(StoreEvents.FILTERS_CHANGED, applyFilters);
    window._wlcStoreEventsBound = true;
  }

  bindOnce($('exportBtn'), 'click', exportWarranties);
  bindOnce($('backupBtn'), 'click', exportBackupZip);
  const importBtn = $('importBtn');
  const csvFileInput = $('csvFileInput');
  if (importBtn && csvFileInput && !importBtn._wlcBound) {
    importBtn.addEventListener('click', () => csvFileInput.click());
    csvFileInput.addEventListener('change', (e) => { if (e.target.files?.length) importCsv(e.target.files[0]); });
    importBtn._wlcBound = true;
  }
  bindOnce($('refreshBtn'), 'click', () => loadWarranties());

  const typeSel = $('warrantyType');
  const typeCustom = $('warrantyTypeCustom');
  if (typeSel && typeCustom && !typeSel._wlcBound) {
    typeSel.addEventListener('change', () => {
      const other = typeSel.value === 'other';
      typeCustom.style.display = other ? 'block' : 'none';
      if (other) typeCustom.focus();
      else typeCustom.value = '';
      window.updateSummary?.();
    });
    typeCustom.addEventListener('input', () => window.updateSummary?.());
    typeSel._wlcBound = true;
  }

  bindOnce($('qrCopyLinkBtn'), 'click', copyWarrantyQrLink);
  bindOnce($('qrDownloadBtn'), 'click', downloadWarrantyQr);
  bindOnce($('scanQrBtn'), 'click', () => {
    openQrScannerModal((warrantyId) => {
      const warranty = storeGetWarranties().find((w) => w.id === warrantyId);
      if (warranty) {
        openEditModal(warranty);
      } else {
        window.location.assign(`${window.location.pathname}?warranty=${warrantyId}`);
      }
    });
  });
  bindOnce($('qrScannerFileInput'), 'change', (e) => scanQrFromFile(e.target.files?.[0]));
  bindOnce($('confirmDeleteBtn'), 'click', deleteWarrantyAction);
  bindOnce($('confirmArchiveBtn'), 'click', confirmArchiveAction);

  const closeAllOverflowMenus = () => {
    document.querySelectorAll('.overflow-menu:not([hidden])').forEach((menu) => {
      menu.hidden = true;
      menu.closest('.card-overflow')?.querySelector('.overflow-btn')?.setAttribute('aria-expanded', 'false');
    });
    document.querySelectorAll('.overflow-submenu:not([hidden])').forEach((submenu) => { submenu.hidden = true; });
    document.querySelectorAll('.export-toggle-btn[aria-expanded="true"]').forEach((toggle) => toggle.setAttribute('aria-expanded', 'false'));
  };
  const list = $('warrantiesList');
  if (list && !list._wlcDelegated) {
    const getProductName = (node) => node.closest('.warranty-card')?.querySelector('.product-name-header .warranty-title')?.textContent.trim() || '';
    const findWarranty = (id) => storeGetWarranties().find((w) => w.id === id);
    list.addEventListener('click', (e) => {
      const overflowBtn = e.target.closest('.overflow-btn');
      if (overflowBtn) {
        e.preventDefault();
        const menu = overflowBtn.closest('.card-overflow')?.querySelector('.overflow-menu');
        const willOpen = menu ? menu.hidden : false;
        closeAllOverflowMenus();
        if (menu && willOpen) { menu.hidden = false; overflowBtn.setAttribute('aria-expanded', 'true'); }
        return;
      }
      const exportToggle = e.target.closest('.export-toggle-btn');
      if (exportToggle) {
        e.preventDefault();
        const submenu = exportToggle.parentElement.querySelector('.overflow-submenu');
        const willExpand = submenu ? submenu.hidden : false;
        if (submenu) submenu.hidden = !willExpand;
        exportToggle.setAttribute('aria-expanded', String(willExpand));
        return;
      }
      if (e.target.closest('.overflow-item')) closeAllOverflowMenus();

      const btn = e.target.closest('.claims-link,.expiry-history-badge,.edit-btn,.duplicate-btn,.delete-btn,.notes-link,.archive-btn,.unarchive-btn,.void-btn,.unvoid-btn,.export-pdf-btn,.export-xlsx-btn,.export-csv-btn,.export-zip-btn,.qr-code-btn');
      if (!btn) return;
      e.preventDefault();
      if (btn.classList.contains('edit-btn') && btn.disabled) return;
      const id = parseInt(btn.dataset?.id, 10);
      if (!Number.isFinite(id)) return;

      if (btn.classList.contains('export-pdf-btn')) exportSingleWarranty(id, 'pdf');
      else if (btn.classList.contains('export-xlsx-btn')) exportSingleWarranty(id, 'xlsx');
      else if (btn.classList.contains('export-csv-btn')) exportSingleWarranty(id, 'csv');
      else if (btn.classList.contains('export-zip-btn')) exportSingleWarranty(id, 'zip');
      else if (btn.classList.contains('qr-code-btn')) showWarrantyQr(id);
      else if (btn.classList.contains('claims-link')) window.openClaimsModal?.(id);
      else if (btn.classList.contains('expiry-history-badge')) window.openExpiryHistoryModal?.(findWarranty(id) || id);
      else if (btn.classList.contains('edit-btn')) { const w = findWarranty(id); if (w) openEditModal(w); }
      else if (btn.classList.contains('duplicate-btn')) { const w = findWarranty(id); if (w) window.openDuplicateForm?.(w); }
      else if (btn.classList.contains('delete-btn')) window.openDeleteModal?.(id, getProductName(btn));
      else if (btn.classList.contains('notes-link')) { const w = findWarranty(id); if (w) window.showNotesModal?.(w.notes, w); }
      else if (btn.classList.contains('archive-btn')) window.openArchiveModal?.(id, getProductName(btn));
      else if (btn.classList.contains('unarchive-btn')) toggleArchive(id, false);
      else if (btn.classList.contains('void-btn')) {
        if (window.confirm(tr('messages.confirm_void_warranty', 'Void this warranty? It will be marked inactive and excluded from totals and notifications. You can restore it later.'))) {
          toggleVoid(id, true);
        }
      } else if (btn.classList.contains('unvoid-btn')) toggleVoid(id, false);
    });
    list._wlcDelegated = true;
  }
  bindOnce(document, 'click', (e) => { if (!e.target.closest('.card-overflow')) closeAllOverflowMenus(); }, '_wlcOverflowCloser');
}

if (typeof window !== 'undefined') {
  window.warrantyListController = {
    loadWarranties, waitForInFlightLoad, areWarrantiesLoaded, applyFilters, applyFilterBatch, clearAllFilters,
    renderWarranties, filterWarranties, populateAllFilters, populateTagFilter, populateVendorFilter,
    populateWarrantyTypeFilter, saveFilterPreferences, loadFilterAndSortPreferences, switchView,
    loadViewPreference, switchToPersonalView, switchToGlobalView, initViewControls, initEventListeners,
  };
  Object.assign(window, {
    loadWarranties, applyFilters, getPreferenceKeyPrefix,
    populateTagFilter, populateVendorFilter, populateWarrantyTypeFilter, saveFilterPreferences,
    loadFilterAndSortPreferences, switchView, loadViewPreference, switchToPersonalView, switchToGlobalView,
    initViewControls, saveViewScopePreference, loadViewScopePreference,
  });
}

export const init = initEventListeners;
