import authService from '../services/authService.js';
import { listWarranties, saveUserPreferences, getGlobalViewStatus } from '../services/apiService.js';
import {
	getFilters,
	updateFilter,
	setFilters,
	getWarranties as storeGetWarranties,
	getWarrantiesRef,
	setWarranties,
	areWarrantiesLoaded,
	getIsGlobalView,
	setIsGlobalView,
	getCurrentView,
	setCurrentView,
	getUserPreferencePrefix,
	setUserPreferencePrefix,
	getAllTags,
	wasLastLoadedArchived,
	didLastLoadIncludeArchived,
	StoreEvents,
} from '../store.js';
import {
	showLoading,
	hideLoading,
	showLoadingSpinner,
	hideLoadingSpinner,
	showToast,
	renderEmptyState,
} from '../components/ui.js';
import { loadTags as loadTagsModule, openTagManagementModal } from '../components/tagManager.js';
import { renderWarrantiesList } from '../components/warrantyRenderer.js';
import { processWarrantyData } from '../lib/warrantyProcessing.js';
import { exportWarranties, handleImport as importCsv } from '../components/importExport.js';
import { deleteWarranty as deleteWarrantyAction, toggleArchiveStatus as toggleArchive, toggleVoidStatus as toggleVoid, confirmArchive as confirmArchiveAction } from '../components/warrantyActions.js';
import { openEditModal, saveWarranty as saveEditedWarranty } from '../components/editModal.js';

// Warranty List Controller
// Incremental extraction of main list responsibilities with strict backward compatibility.

let inFlightLoad = null;
let loadRequestSeq = 0;
let scopeRequestToken = 0;
let isUpdatingWarrantiesFromLoad = false;
let viewControlsInitPromise = null;

export function waitForInFlightLoad() {
	return inFlightLoad ? inFlightLoad.promise : Promise.resolve();
}

function callIfExists(fn, ...args) {
	if (typeof fn === 'function') return fn(...args);
}

const DEFAULT_SCOPE = 'personal';
const VIEW_SCOPE_KEY = 'viewScope';

function getPreferenceKeyPrefix() {
	const user = authService.getCurrentUser();
	if (user && typeof user.is_admin === 'boolean') {
		const resolved = user.is_admin ? 'admin_' : 'user_';
		if (getUserPreferencePrefix() !== resolved) {
			setUserPreferencePrefix(resolved);
		}
		return resolved;
	}
	return getUserPreferencePrefix() || 'user_';
}

function saveViewScopePreference(scope) {
	localStorage.setItem(`${getPreferenceKeyPrefix()}${VIEW_SCOPE_KEY}`, scope);
}

function loadViewScopePreference() {
	return localStorage.getItem(`${getPreferenceKeyPrefix()}${VIEW_SCOPE_KEY}`) || DEFAULT_SCOPE;
}

function queryViewElements() {
	return {
		warrantiesList: document.getElementById('warrantiesList'),
		gridViewBtn: document.getElementById('gridViewBtn'),
		listViewBtn: document.getElementById('listViewBtn'),
		tableViewBtn: document.getElementById('tableViewBtn'),
		tableViewHeader: document.querySelector('.table-view-header'),
		currentViewIcon: document.getElementById('currentViewIcon'),
	};
}

function updateViewButtons(viewType, { gridViewBtn, listViewBtn, tableViewBtn }) {
	const buttons = [gridViewBtn, listViewBtn, tableViewBtn];
	if (!buttons.every(Boolean)) return;
	buttons.forEach((btn) => btn.classList.remove('active'));
	if (viewType === 'grid' && gridViewBtn) gridViewBtn.classList.add('active');
	if (viewType === 'list' && listViewBtn) listViewBtn.classList.add('active');
	if (viewType === 'table' && tableViewBtn) tableViewBtn.classList.add('active');
}

function updateViewIcon(viewType, icon) {
	if (!icon) return;
	icon.className = 'fas';
	if (viewType === 'list') {
		icon.classList.add('fa-list');
		icon.setAttribute('aria-label', 'List');
	} else if (viewType === 'table') {
		icon.classList.add('fa-table');
		icon.setAttribute('aria-label', 'Table');
	} else {
		icon.classList.add('fa-th-large');
		icon.setAttribute('aria-label', 'Grid');
	}
}

function updateWarrantiesPanelTitle(isGlobal = false) {
	const title = document.getElementById('warrantiesPanelTitle');
	if (!title) return;
	if (window.i18next && window.i18next.t) {
		title.textContent = isGlobal ? window.i18next.t('warranties.title_global') : window.i18next.t('warranties.title');
	} else {
		title.textContent = isGlobal ? "All Users' Warranties" : 'Your Warranties';
	}
}

function updateScopeIcon(scope) {
	const icon = document.getElementById('currentScopeIcon');
	if (!icon) return;
	icon.className = 'fas';
	if (scope === 'global') {
		icon.classList.add('fa-globe');
		icon.setAttribute('aria-label', 'Global');
	} else {
		icon.classList.add('fa-user');
		icon.setAttribute('aria-label', 'Personal');
	}
}

function updateScopeButtons(scope) {
	const personalViewBtn = document.getElementById('personalViewBtn');
	const globalViewBtn = document.getElementById('globalViewBtn');
	if (personalViewBtn) personalViewBtn.classList.toggle('active', scope === 'personal');
	if (globalViewBtn) globalViewBtn.classList.toggle('active', scope === 'global');
	const scopePersonalOption = document.getElementById('scopePersonalOption');
	const scopeGlobalOption = document.getElementById('scopeGlobalOption');
	if (scopePersonalOption) scopePersonalOption.classList.toggle('active', scope === 'personal');
	if (scopeGlobalOption) scopeGlobalOption.classList.toggle('active', scope === 'global');
}

function getWarrantiesListElement() {
	return document.getElementById('warrantiesList');
}

function processWarranty(warranty) {
	return processWarrantyData(warranty);
}

// Public API (delegations kept for now until full extraction of implementations)
export async function loadWarranties(isAuthenticatedOverride, options = {}) {
	const isAuthenticated =
		typeof isAuthenticatedOverride === 'boolean' ? isAuthenticatedOverride : authService.isAuthenticated();

	const filters = getFilters();
	const scope = isAuthenticated
		? (options && (options.scopeOverride === 'global' || options.scopeOverride === 'personal')
			? options.scopeOverride
			: loadViewScopePreference())
		: DEFAULT_SCOPE;
	const loadKey = `${isAuthenticated}:${scope}:${filters.status}`;

	if (inFlightLoad && inFlightLoad.key === loadKey) {
		return inFlightLoad.promise;
	}

	// Cancel any superseded in-flight request (e.g. switching Global -> Personal)
	// so its slower response can never overwrite the newly selected scope.
	if (inFlightLoad && inFlightLoad.controller) {
		try {
			inFlightLoad.controller.abort();
		} catch { /* ignore */ }
	}

	const myLoadSeq = ++loadRequestSeq;
	const abortController = typeof AbortController !== 'undefined' ? new AbortController() : null;

	const runLoad = (async () => {
		showLoading();
		try {
			loadViewPreference();

			if (!isAuthenticated) {
				if (myLoadSeq !== loadRequestSeq) return;
				renderEmptyState(
					getWarrantiesListElement(),
					(window.i18next && window.i18next.t('messages.login_to_view_warranties') || 'Please log in to view warranties.'),
				);
				isUpdatingWarrantiesFromLoad = true;
				try {
					setIsGlobalView(false);
					setWarranties([], { warrantiesLoaded: false, lastLoadedArchived: false, lastLoadedIncludesArchived: false });
				} finally {
					isUpdatingWarrantiesFromLoad = false;
				}
				return;
			}

			// Update scope header indicators immediately, but keep store's
			// isGlobalView synchronized with the warranties currently in store
			// until the new scope's response arrives.
			updateScopeButtons(scope);
			updateScopeIcon(scope);
			updateWarrantiesPanelTitle(scope === 'global');

			const lastLoadedArchived = filters.status === 'archived';
			const lastLoadedIncludesArchived = filters.status === 'all';

			const primary = await listWarranties({
				scope,
				archived: lastLoadedArchived,
				includeArchived: lastLoadedIncludesArchived,
				signal: abortController?.signal,
			});

			// Drop stale responses if a newer load/scope switch has started.
			if (myLoadSeq !== loadRequestSeq || abortController?.signal?.aborted) {
				return;
			}

			// The user may have logged out while the fetch was in flight.
			// Stop here instead of updating store state or rendering for a logged-out user.
			if (!authService.isAuthenticated()) {
				return;
			}

			const today = new Date();
			today.setHours(0, 0, 0, 0);
			const processed = [];
			if (Array.isArray(primary)) {
				for (let i = 0; i < primary.length; i += 1) {
					const warranty = primary[i];
					const item = (lastLoadedArchived || warranty.is_archived)
						? { ...warranty, __isArchived: true }
						: warranty;
					processed.push(processWarrantyData(item, today));
				}
			}
			isUpdatingWarrantiesFromLoad = true;
			try {
				setIsGlobalView(scope === 'global');
				setWarranties(processed, {
					warrantiesLoaded: true,
					lastLoadedArchived,
					lastLoadedIncludesArchived,
				});
			} finally {
				isUpdatingWarrantiesFromLoad = false;
			}

			if (!processed.length) {
				renderEmptyState(
					getWarrantiesListElement(),
					(window.i18next && window.i18next.t('messages.no_warranties_found_add_first') || 'No warranties yet. Add your first warranty to get started.'),
				);
				return;
			}

			populateAllFilters();
			applyFilters();
		} catch (error) {
			if (error?.name === 'AbortError' || myLoadSeq !== loadRequestSeq) {
				return;
			}
			console.error('[controller.loadWarranties] Error:', error);
			// Clear stale warranties from a prior scope so a later applyFilters()
			// cannot re-render them under the newly selected scope.
			isUpdatingWarrantiesFromLoad = true;
			try {
				setIsGlobalView(scope === 'global');
				setWarranties([], { warrantiesLoaded: false, lastLoadedArchived: false, lastLoadedIncludesArchived: false });
			} finally {
				isUpdatingWarrantiesFromLoad = false;
			}
			renderEmptyState(
				getWarrantiesListElement(),
				(window.i18next && window.i18next.t('messages.error_loading_warranties_try_again') || 'Error loading warranties. Please try again.'),
			);
			showToast(
				error?.message ||
					((window.i18next && window.i18next.t('messages.error_loading_warranties_try_again') || 'Failed to load warranties')),
				'error',
			);
		} finally {
			if (myLoadSeq === loadRequestSeq) {
				hideLoading();
			}
		}
	})();

	const entry = { key: loadKey, promise: runLoad, controller: abortController };
	inFlightLoad = entry;
	try {
		return await runLoad;
	} finally {
		if (inFlightLoad === entry) {
			inFlightLoad = null;
		}
	}
}
export function applyFilters() {
	// Do not trigger a premature warranty fetch or empty render during initial
	// filter hydration / i18n setup before the auth-driven load completes.
	if (!areWarrantiesLoaded()) {
		return;
	}

	const filters = getFilters();
	const warranties = getWarrantiesRef();

	const wasArchivedLoaded = wasLastLoadedArchived();
	const includesArchivedLoaded = didLastLoadIncludeArchived();

	if (
		(filters.status === 'archived' && !wasArchivedLoaded) ||
		(filters.status !== 'archived' && wasArchivedLoaded) ||
		(filters.status === 'all' && !includesArchivedLoaded)
	) {
		loadWarranties();
		return;
	}

	const statusFilterVal = filters.status;
	const filterByStatus = statusFilterVal !== 'all' && statusFilterVal !== 'archived';
	const hasTagFilter = filters.tag !== 'all';
	const tagId = hasTagFilter ? parseInt(filters.tag, 10) : null;
	const hasVendorFilter = filters.vendor !== 'all';
	const vendorFilterLower = hasVendorFilter ? (filters.vendor || '').toLowerCase() : '';
	const hasTypeFilter = filters.warranty_type !== 'all';
	const typeFilterLower = hasTypeFilter ? (filters.warranty_type || '').toLowerCase() : '';
	const searchTerm = (filters.search || '').toLowerCase();
	const hasSearch = searchTerm.length > 0;

	let filtered;
	if (!filterByStatus && !hasTagFilter && !hasVendorFilter && !hasTypeFilter && !hasSearch) {
		filtered = warranties;
	} else {
		filtered = [];
		for (let i = 0; i < warranties.length; i += 1) {
			const warranty = warranties[i];
			if (filterByStatus) {
				if (warranty.is_archived || warranty.status !== statusFilterVal) continue;
			}
			if (hasTagFilter) {
				if (warranty._tagIdSet !== undefined) {
					if (!warranty._tagIdSet || !warranty._tagIdSet.has(tagId)) continue;
				} else if (!Array.isArray(warranty.tags) || !warranty.tags.some((tag) => tag.id === tagId)) {
					continue;
				}
			}
			if (hasVendorFilter) {
				const v = warranty._vendorLower !== undefined ? warranty._vendorLower : (warranty.vendor || '').toLowerCase();
				if (v !== vendorFilterLower) continue;
			}
			if (hasTypeFilter) {
				const wt = warranty._warrantyTypeLower !== undefined ? warranty._warrantyTypeLower : (warranty.warranty_type || '').toLowerCase();
				if (wt !== typeFilterLower) continue;
			}
			if (hasSearch) {
				if (warranty._searchText !== undefined) {
					if (!warranty._searchText.includes(searchTerm)) continue;
				} else {
					const productNameMatch = (warranty.product_name || '').toLowerCase().includes(searchTerm);
					const tagMatch = Array.isArray(warranty.tags) && warranty.tags.some((tag) => (tag.name || '').toLowerCase().includes(searchTerm));
					const notesMatch = (warranty.notes || '').toLowerCase().includes(searchTerm);
					const vendorMatch = (warranty.vendor || '').toLowerCase().includes(searchTerm);
					const modelNumberMatch = (warranty.model_number || '').toLowerCase().includes(searchTerm);
					const serialNumberMatch = Array.isArray(warranty.serial_numbers) && warranty.serial_numbers.some((sn) => sn && String(sn).toLowerCase().includes(searchTerm));
					if (!productNameMatch && !tagMatch && !notesMatch && !vendorMatch && !modelNumberMatch && !serialNumberMatch) continue;
				}
			}
			filtered.push(warranty);
		}
	}

	renderWarrantiesList(filtered);
}
export function renderWarranties() { return callIfExists(window.renderWarranties); }
export function filterWarranties() { return callIfExists(window.filterWarranties); }

function replaceSelectOptions(selectEl, items, getVal, getLabel) {
	if (!selectEl) return;
	const prevValue = selectEl.value;
	while (selectEl.options.length > 1) selectEl.remove(1);
	if (!items.length) return;
	const frag = document.createDocumentFragment();
	for (let i = 0; i < items.length; i += 1) {
		const option = document.createElement('option');
		option.value = getVal(items[i]);
		option.textContent = getLabel(items[i]);
		frag.appendChild(option);
	}
	selectEl.appendChild(frag);
	if (prevValue && Array.from(selectEl.options).some((o) => o.value === prevValue)) {
		selectEl.value = prevValue;
	}
}

export function populateAllFilters() {
	const tagFilter = document.getElementById('tagFilter');
	const vendorFilterElement = document.getElementById('vendorFilter');
	const warrantyTypeFilterElement = document.getElementById('warrantyTypeFilter');
	if (!tagFilter && !vendorFilterElement && !warrantyTypeFilterElement) return;

	const uniqueTags = new Map();
	const uniqueVendors = new Set();
	const uniqueTypes = new Set();
	const all = getWarrantiesRef();

	for (let i = 0; i < all.length; i += 1) {
		const warranty = all[i];
		if (tagFilter && Array.isArray(warranty.tags)) {
			for (let j = 0; j < warranty.tags.length; j += 1) {
				const tag = warranty.tags[j];
				if (tag && !uniqueTags.has(tag.id)) {
					uniqueTags.set(tag.id, tag);
				}
			}
		}
		if (vendorFilterElement && warranty.vendor) {
			const v = warranty._vendorLower !== undefined ? warranty._vendorLower : warranty.vendor.trim().toLowerCase();
			if (v) uniqueVendors.add(v);
		}
		if (warrantyTypeFilterElement && warranty.warranty_type) {
			const wt = warranty._warrantyTypeLower !== undefined ? warranty._warrantyTypeLower : warranty.warranty_type.trim().toLowerCase();
			if (wt) uniqueTypes.add(wt);
		}
	}

	if (tagFilter) {
		const sortedTags = Array.from(uniqueTags.values()).sort((a, b) => a.name.localeCompare(b.name));
		replaceSelectOptions(tagFilter, sortedTags, (tag) => tag.id, (tag) => tag.name);
	}
	if (vendorFilterElement) {
		const sortedVendors = Array.from(uniqueVendors).sort((a, b) => a.localeCompare(b));
		replaceSelectOptions(vendorFilterElement, sortedVendors, (v) => v, (v) => v.charAt(0).toUpperCase() + v.slice(1));
	}
	if (warrantyTypeFilterElement) {
		const sortedTypes = Array.from(uniqueTypes).sort((a, b) => a.localeCompare(b));
		replaceSelectOptions(warrantyTypeFilterElement, sortedTypes, (t) => t, (t) => t.charAt(0).toUpperCase() + t.slice(1));
	}
}

// Extracted implementations: dropdown population
export function populateTagFilter() {
	const tagFilter = document.getElementById('tagFilter');
	if (!tagFilter) return;
	const uniqueTags = new Map();
	const all = getWarrantiesRef();
	for (let i = 0; i < all.length; i += 1) {
		const tags = all[i].tags;
		if (Array.isArray(tags)) {
			for (let j = 0; j < tags.length; j += 1) {
				const tag = tags[j];
				if (tag && !uniqueTags.has(tag.id)) uniqueTags.set(tag.id, tag);
			}
		}
	}
	const sortedTags = Array.from(uniqueTags.values()).sort((a, b) => a.name.localeCompare(b.name));
	replaceSelectOptions(tagFilter, sortedTags, (tag) => tag.id, (tag) => tag.name);
}

export function populateVendorFilter() {
	const vendorFilterElement = document.getElementById('vendorFilter');
	if (!vendorFilterElement) return;
	const uniqueVendors = new Set();
	const all = getWarrantiesRef();
	for (let i = 0; i < all.length; i += 1) {
		const w = all[i];
		if (w.vendor) {
			const v = w._vendorLower !== undefined ? w._vendorLower : w.vendor.trim().toLowerCase();
			if (v) uniqueVendors.add(v);
		}
	}
	const sortedVendors = Array.from(uniqueVendors).sort((a, b) => a.localeCompare(b));
	replaceSelectOptions(vendorFilterElement, sortedVendors, (v) => v, (v) => v.charAt(0).toUpperCase() + v.slice(1));
}

export function populateWarrantyTypeFilter() {
	const warrantyTypeFilterElement = document.getElementById('warrantyTypeFilter');
	if (!warrantyTypeFilterElement) return;
	const uniqueTypes = new Set();
	const all = getWarrantiesRef();
	for (let i = 0; i < all.length; i += 1) {
		const w = all[i];
		if (w.warranty_type) {
			const wt = w._warrantyTypeLower !== undefined ? w._warrantyTypeLower : w.warranty_type.trim().toLowerCase();
			if (wt) uniqueTypes.add(wt);
		}
	}
	const sorted = Array.from(uniqueTypes).sort((a, b) => a.localeCompare(b));
	replaceSelectOptions(warrantyTypeFilterElement, sorted, (t) => t, (t) => t.charAt(0).toUpperCase() + t.slice(1));
}

export function applyFilterBatch(nextFilters = {}) {
	setFilters(nextFilters);
	saveFilterPreferences();
}

export function clearAllFilters() {
	setFilters({
		status: 'all',
		tag: 'all',
		vendor: 'all',
		warranty_type: 'all',
		search: '',
	});
	saveFilterPreferences();
}

// Extracted implementations: persist and restore filters/sort
export async function saveFilterPreferences(saveToApi = true) {
	try {
		const prefix = getPreferenceKeyPrefix();
		const filters = getFilters();
		const filtersToSave = {
			status: filters.status || 'all',
			tag: filters.tag || 'all',
			vendor: filters.vendor || 'all',
			warranty_type: filters.warranty_type || 'all',
			search: filters.search || '',
			sortBy: filters.sortBy || 'expiration'
		};
		localStorage.setItem(`${prefix}warrantyFilters`, JSON.stringify(filtersToSave));

		if (saveToApi && authService.isAuthenticated()) {
			try {
				await saveUserPreferences({ saved_filters: filtersToSave });
			} catch (e) {
				console.error('[Filters] Error saving filter preferences to API:', e);
			}
		}
	} catch (e) {
		console.warn('Failed to save filter preferences', e);
	}
}

export async function switchView(viewType, saveToApi = true, reapplyFilters = true) {
	if (!viewType || viewType === getCurrentView()) {
		setCurrentView(viewType || getCurrentView() || 'grid');
	}
	setCurrentView(viewType);

	const prefix = getPreferenceKeyPrefix();
	const viewKey = `${prefix}defaultView`;
	const legacyKey = `${prefix}warrantyView`;
	if (localStorage.getItem(viewKey) !== viewType) {
		localStorage.setItem(viewKey, viewType);
		localStorage.setItem(legacyKey, viewType);
		localStorage.setItem('viewPreference', viewType);
	}

	if (saveToApi && authService.isAuthenticated()) {
		try {
			await saveUserPreferences({ default_view: viewType });
		} catch (error) {
			console.error('[switchView] Failed to save preference to API', error);
		}
	}

	const { warrantiesList, gridViewBtn, listViewBtn, tableViewBtn, tableViewHeader, currentViewIcon } = queryViewElements();
	if (warrantiesList) {
		warrantiesList.classList.remove('grid-view', 'list-view', 'table-view');
		warrantiesList.classList.add(`${viewType}-view`);
	}
	updateViewButtons(viewType, { gridViewBtn, listViewBtn, tableViewBtn });
	if (tableViewHeader) {
		tableViewHeader.classList.toggle('visible', viewType === 'table');
	}
	updateViewIcon(viewType, currentViewIcon);

	try {
		await saveFilterPreferences(false);
	} catch (error) {
		console.error('[switchView] Failed to persist filters locally', error);
	}

	if (reapplyFilters && storeGetWarranties().length > 0) {
		applyFilters();
	}
}

export function loadViewPreference() {
	const prefix = getPreferenceKeyPrefix();
	const savedView =
		localStorage.getItem(`${prefix}defaultView`) ||
		localStorage.getItem('viewPreference') ||
		localStorage.getItem(`${prefix}warrantyView`) ||
		'grid';
	switchView(savedView, false, false);
}

async function ensureGlobalScopeEnabled() {
	try {
		const result = await getGlobalViewStatus();
		return !!result?.enabled;
	} catch (error) {
		console.error('[warrantyListController] Failed to check global view status', error);
		return true;
	}
}

async function switchScope(scope, expectedScopeToken) {
	const myScopeToken = expectedScopeToken ?? ++scopeRequestToken;
	const isGlobal = scope === 'global';
	saveViewScopePreference(scope);
	updateScopeButtons(scope);
	updateScopeIcon(scope);
	updateWarrantiesPanelTitle(isGlobal);
	try {
		await loadWarranties(authService.isAuthenticated(), { scopeOverride: scope });
		if (myScopeToken !== scopeRequestToken) return;
	} catch (error) {
		if (myScopeToken !== scopeRequestToken) return;
		console.error('[warrantyListController] Error switching scope', error);
		showToast(
			window.t
				? window.t(isGlobal ? 'messages.error_loading_global_warranties' : 'messages.error_loading_personal_warranties')
				: 'Failed to load warranties',
			'error',
		);
	}
}

export const switchToPersonalView = () => switchScope('personal');

export async function switchToGlobalView() {
	const myScopeToken = ++scopeRequestToken;
	const enabled = await ensureGlobalScopeEnabled();
	if (myScopeToken !== scopeRequestToken) {
		return;
	}
	if (!enabled) {
		showToast(window.t ? window.t('messages.global_view_disabled') : 'Global view is disabled', 'error');
		return;
	}
	return switchScope('global', myScopeToken);
}

export async function initViewControls(force = false) {
	if (!authService.getToken()) {
		return;
	}
	if (!force && viewControlsInitPromise) {
		return viewControlsInitPromise;
	}
	const runInit = (async () => {
		const scopeDropdown = document.getElementById('scopeDropdown');
		const adminViewSwitcher = document.getElementById('adminViewSwitcher');
		try {
			const status = await getGlobalViewStatus();
			if (adminViewSwitcher) adminViewSwitcher.style.display = 'none';
			const enabled = !!status?.enabled;
			if (scopeDropdown) scopeDropdown.style.display = enabled ? 'block' : 'none';
			if (!enabled) {
				if (loadViewScopePreference() === 'global') {
					saveViewScopePreference('personal');
				}
				if (getIsGlobalView()) {
					await switchScope('personal');
				}
			} else {
				const savedScope = loadViewScopePreference();
				updateScopeButtons(savedScope);
				updateScopeIcon(savedScope);
				updateWarrantiesPanelTitle(savedScope === 'global');
			}
		} catch (error) {
			if (viewControlsInitPromise === runInit) {
				viewControlsInitPromise = null;
			}
			console.error('[warrantyListController] initViewControls failed', error);
			if (scopeDropdown) scopeDropdown.style.display = 'block';
		}
	})();
	viewControlsInitPromise = runInit;
	return runInit;
}

export function loadFilterAndSortPreferences() {
	try {
		const prefix = getPreferenceKeyPrefix();
		const savedFiltersRaw = localStorage.getItem(`${prefix}warrantyFilters`);
		if (!savedFiltersRaw) return;
		const savedFilters = JSON.parse(savedFiltersRaw);
		if (!savedFilters || typeof savedFilters !== 'object') return;

		const existing = getFilters();
		const nextFilters = {};
		const assignIfChanged = (key, fallbackValue) => {
			if (savedFilters[key] === undefined) return;
			const nextVal = key === 'search' ? (savedFilters[key] || '') : (savedFilters[key] || fallbackValue);
			if (nextVal !== existing[key]) {
				nextFilters[key] = nextVal;
			}
		};
		assignIfChanged('status', existing.status);
		assignIfChanged('tag', existing.tag);
		assignIfChanged('vendor', existing.vendor);
		assignIfChanged('warranty_type', existing.warranty_type);
		assignIfChanged('search', '');
		assignIfChanged('sortBy', existing.sortBy);

		if (Object.keys(nextFilters).length > 0) {
			setFilters(nextFilters);
		}

		const searchInput = document.getElementById('searchWarranties');
		const clearSearchBtn = document.getElementById('clearSearch');
		if (searchInput && savedFilters.search) {
			searchInput.value = savedFilters.search;
			if (clearSearchBtn) clearSearchBtn.style.display = 'flex';
			if (searchInput.parentElement) searchInput.parentElement.classList.add('active-search');
		}
	} catch (e) {
		console.warn('Failed to load filter/sort preferences', e);
	}
}

// Extracted: setupUIEventListeners -> initEventListeners
export function initEventListeners() {
	// --- Global Manage Tags Button ---
	const globalManageTagsBtn = document.getElementById('globalManageTagsBtn');
	if (globalManageTagsBtn && !globalManageTagsBtn._wlcBound) {
		globalManageTagsBtn.addEventListener('click', async () => {
			const tags = getAllTags();
			if (!tags || tags.length === 0) {
				showLoadingSpinner();
				try {
					await loadTagsModule();
				} catch (error) {
					console.error('Failed to load tags before opening modal:', error);
					showToast(window.t ? window.t('messages.could_not_load_tags') : 'Could not load tags', 'error');
					hideLoadingSpinner();
					return;
				}
				hideLoadingSpinner();
			}
			openTagManagementModal();
		});
		globalManageTagsBtn._wlcBound = true;
	}

	// Initialize edit tabs if available
	callIfExists(window.initEditTabs);

	// Close modals on backdrop or dismiss buttons
	document.querySelectorAll('.modal-backdrop, [data-dismiss="modal"]').forEach(element => {
		if (element._wlcBound) return;
		element.addEventListener('click', (e) => {
			if (e.target === element || e.target.matches('[data-dismiss="modal"]')) {
				const modalToClose = e.target.closest('.modal-backdrop');
				if (modalToClose) {
					if ((modalToClose.id === 'addWarrantyModal' || modalToClose.id === 'editModal' || modalToClose.id === 'claimsModal' || modalToClose.id === 'claimFormModal') && e.target === modalToClose) {
						return;
					}
					modalToClose.classList.remove('active');
					if (modalToClose.id === 'editModal') {
						// optional reset area
					} else if (modalToClose.id === 'addWarrantyModal') {
						callIfExists(window.resetAddWarrantyWizard);
					}
				}
			}
		});
		element._wlcBound = true;
	});

	// Prevent modal content clicks from closing the modal
	document.querySelectorAll('.modal').forEach(modal => {
		if (modal._wlcBound) return;
		modal.addEventListener('click', (e) => e.stopPropagation());
		modal._wlcBound = true;
	});

	// Filter controls
	const searchInput = document.getElementById('searchWarranties');
	const clearSearchBtn = document.getElementById('clearSearch');
	const statusFilter = document.getElementById('statusFilter');
	const tagFilter = document.getElementById('tagFilter');
	const sortBySelect = document.getElementById('sortBy');
	const vendorFilter = document.getElementById('vendorFilter');
	const warrantyTypeFilter = document.getElementById('warrantyTypeFilter');

	if (searchInput && !searchInput._wlcBound) {
		let searchDebounceTimeout;
		searchInput.addEventListener('input', () => {
			// Update store silently so typing does not trigger an immediate full re-render on every keystroke
			updateFilter('search', searchInput.value.toLowerCase(), { silent: true });
			if (clearSearchBtn) clearSearchBtn.style.display = searchInput.value ? 'flex' : 'none';
			if (searchInput.value) {
				searchInput.parentElement.classList.add('active-search');
			} else {
				searchInput.parentElement.classList.remove('active-search');
			}
			if (searchDebounceTimeout) clearTimeout(searchDebounceTimeout);
			searchDebounceTimeout = setTimeout(() => {
				applyFilters();
				saveFilterPreferences();
			}, 200);
		});
		searchInput._wlcBound = true;
	}

	if (clearSearchBtn && !clearSearchBtn._wlcBound) {
		clearSearchBtn.addEventListener('click', () => {
			if (searchInput) {
				searchInput.value = '';
				clearSearchBtn.style.display = 'none';
				searchInput.parentElement.classList.remove('active-search');
				searchInput.focus();
				updateFilter('search', '', { force: true });
				saveFilterPreferences();
			}
		});
		clearSearchBtn._wlcBound = true;
	}

	if (statusFilter && !statusFilter._wlcBound) {
		statusFilter.addEventListener('change', () => {
			updateFilter('status', statusFilter.value, { force: true });
			saveFilterPreferences();
		});
		statusFilter._wlcBound = true;
	}

	if (tagFilter && !tagFilter._wlcBound) {
		tagFilter.addEventListener('change', () => {
			updateFilter('tag', tagFilter.value, { force: true });
			saveFilterPreferences();
		});
		tagFilter._wlcBound = true;
	}

	if (vendorFilter && !vendorFilter._wlcBound) {
		vendorFilter.addEventListener('change', () => {
			updateFilter('vendor', vendorFilter.value, { force: true });
			saveFilterPreferences();
		});
		vendorFilter._wlcBound = true;
	}

	if (warrantyTypeFilter && !warrantyTypeFilter._wlcBound) {
		warrantyTypeFilter.addEventListener('change', () => {
			updateFilter('warranty_type', warrantyTypeFilter.value, { force: true });
			saveFilterPreferences();
		});
		warrantyTypeFilter._wlcBound = true;
	}

	if (sortBySelect && !sortBySelect._wlcBound) {
		sortBySelect.addEventListener('change', () => {
			updateFilter('sortBy', sortBySelect.value, { force: true });
			saveFilterPreferences();
		});
		sortBySelect._wlcBound = true;
	}

	// View switchers
	const gridViewBtn = document.getElementById('gridViewBtn');
	const listViewBtn = document.getElementById('listViewBtn');
	const tableViewBtn = document.getElementById('tableViewBtn');
	if (gridViewBtn && !gridViewBtn._wlcBound) { gridViewBtn.addEventListener('click', () => switchView('grid')); gridViewBtn._wlcBound = true; }
	if (listViewBtn && !listViewBtn._wlcBound) { listViewBtn.addEventListener('click', () => switchView('list')); listViewBtn._wlcBound = true; }
	if (tableViewBtn && !tableViewBtn._wlcBound) { tableViewBtn.addEventListener('click', () => switchView('table')); tableViewBtn._wlcBound = true; }

	const personalViewBtn = document.getElementById('personalViewBtn');
	if (personalViewBtn && !personalViewBtn._scopeBound) {
		personalViewBtn.addEventListener('click', () => switchToPersonalView());
		personalViewBtn._scopeBound = true;
	}
	const globalViewBtn = document.getElementById('globalViewBtn');
	if (globalViewBtn && !globalViewBtn._scopeBound) {
		globalViewBtn.addEventListener('click', () => switchToGlobalView());
		globalViewBtn._scopeBound = true;
	}
	const scopePersonalOption = document.getElementById('scopePersonalOption');
	if (scopePersonalOption && !scopePersonalOption._scopeBound) {
		scopePersonalOption.addEventListener('click', () => {
			switchToPersonalView();
			const scopeMenu = document.getElementById('scopeMenu');
			if (scopeMenu) scopeMenu.classList.remove('active');
		});
		scopePersonalOption._scopeBound = true;
	}
	const scopeGlobalOption = document.getElementById('scopeGlobalOption');
	if (scopeGlobalOption && !scopeGlobalOption._scopeBound) {
		scopeGlobalOption.addEventListener('click', () => {
			switchToGlobalView();
			const scopeMenu = document.getElementById('scopeMenu');
			if (scopeMenu) scopeMenu.classList.remove('active');
		});
		scopeGlobalOption._scopeBound = true;
	}

	if (!window._wlcStoreEventsBound) {
		const handleWarrantiesChanged = () => {
			if (isUpdatingWarrantiesFromLoad || !areWarrantiesLoaded()) {
				return;
			}
			populateAllFilters();
			applyFilters();
		};
		const handleFiltersChanged = () => applyFilters();
		window.addEventListener(StoreEvents.WARRANTIES_CHANGED, handleWarrantiesChanged);
		window.addEventListener(StoreEvents.FILTERS_CHANGED, handleFiltersChanged);
		window._wlcStoreEventsBound = true;
	}

	// Export / Import
	const exportBtn = document.getElementById('exportBtn');
	if (exportBtn && !exportBtn._wlcBound) { exportBtn.addEventListener('click', exportWarranties); exportBtn._wlcBound = true; }
	const importBtn = document.getElementById('importBtn');
	const csvFileInput = document.getElementById('csvFileInput');
	if (importBtn && csvFileInput && !importBtn._wlcBound) {
		importBtn.addEventListener('click', () => csvFileInput.click());
		csvFileInput.addEventListener('change', (event) => {
			if (event.target.files && event.target.files.length > 0) {
				importCsv(event.target.files[0]);
			}
		});
		importBtn._wlcBound = true;
	}

	// Refresh
	const refreshBtn = document.getElementById('refreshBtn');
	if (refreshBtn && !refreshBtn._wlcBound) {
		refreshBtn.addEventListener('click', () => loadWarranties());
		refreshBtn._wlcBound = true;
	}

	// Warranty Type custom input handling
	const warrantyTypeInput = document.getElementById('warrantyType');
	const warrantyTypeCustomInput = document.getElementById('warrantyTypeCustom');
	if (warrantyTypeInput && warrantyTypeCustomInput && !warrantyTypeInput._wlcBound) {
		warrantyTypeInput.addEventListener('change', () => {
			if (warrantyTypeInput.value === 'other') {
				warrantyTypeCustomInput.style.display = 'block';
				warrantyTypeCustomInput.focus();
			} else {
				warrantyTypeCustomInput.style.display = 'none';
				warrantyTypeCustomInput.value = '';
			}
			callIfExists(window.updateSummary);
		});
		warrantyTypeCustomInput.addEventListener('input', () => callIfExists(window.updateSummary));
		warrantyTypeInput._wlcBound = true;
	}

	const editWarrantyTypeInput = document.getElementById('editWarrantyType');
	const editWarrantyTypeCustomInput = document.getElementById('editWarrantyTypeCustom');
	if (editWarrantyTypeInput && editWarrantyTypeCustomInput && !editWarrantyTypeInput._wlcBound) {
		editWarrantyTypeInput.addEventListener('change', () => {
			if (editWarrantyTypeInput.value === 'other') {
				editWarrantyTypeCustomInput.style.display = 'block';
				editWarrantyTypeCustomInput.focus();
			} else {
				editWarrantyTypeCustomInput.style.display = 'none';
				editWarrantyTypeCustomInput.value = '';
			}
		});
		editWarrantyTypeInput._wlcBound = true;
	}

	// Save warranty changes
	const saveWarrantyBtn = document.getElementById('saveWarrantyBtn');
	if (saveWarrantyBtn && !saveWarrantyBtn._wlcBound) {
	let handler = saveEditedWarranty;
	if (typeof window.setupSaveWarrantyObserver === 'function') {
		try {
			handler = window.setupSaveWarrantyObserver(saveEditedWarranty);
			window.saveWarrantyObserverAttachedByScriptJS = true;
		} catch (e) {
			console.error('[warrantyListController] Failed to wrap saveWarranty:', e);
		}
	}
	saveWarrantyBtn.addEventListener('click', () => {
		if (typeof handler === 'function') handler();
	});
		saveWarrantyBtn._wlcBound = true;
	}

	// Confirm delete/archive
	const confirmDeleteBtn = document.getElementById('confirmDeleteBtn');
	if (confirmDeleteBtn && !confirmDeleteBtn._wlcBound) { confirmDeleteBtn.addEventListener('click', deleteWarrantyAction); confirmDeleteBtn._wlcBound = true; }
	const confirmArchiveBtn = document.getElementById('confirmArchiveBtn');
	if (confirmArchiveBtn && !confirmArchiveBtn._wlcBound) { confirmArchiveBtn.addEventListener('click', confirmArchiveAction); confirmArchiveBtn._wlcBound = true; }

	// List delegated events (claims/edit/delete/notes/archive/unarchive) - controller owns this exclusively
	const list = document.getElementById('warrantiesList');
	const closeAllOverflowMenus = () => {
		document.querySelectorAll('.overflow-menu:not([hidden])').forEach((menu) => {
			menu.hidden = true;
			menu.closest('.card-overflow')?.querySelector('.overflow-btn')?.setAttribute('aria-expanded', 'false');
		});
	};
	if (list && !list._wlcDelegated) {
		list.addEventListener('click', (e) => {
			if (e.target.closest('.overflow-btn')) {
				e.preventDefault();
				const btn = e.target.closest('.overflow-btn');
				const menu = btn.closest('.card-overflow')?.querySelector('.overflow-menu');
				const willOpen = menu ? menu.hidden : false;
				closeAllOverflowMenus();
				if (menu && willOpen) {
					menu.hidden = false;
					btn.setAttribute('aria-expanded', 'true');
				}
				return;
			}
			if (e.target.closest('.overflow-item')) {
				closeAllOverflowMenus();
			}
			if (e.target.closest('.claims-link')) {
				e.preventDefault();
				const id = parseInt(e.target.closest('.claims-link')?.dataset?.id);
				if (typeof window.openClaimsModal === 'function' && id) window.openClaimsModal(id);
				return;
			}
			if (e.target.closest('.expiry-history-badge')) {
				e.preventDefault();
				const id = parseInt(e.target.closest('.expiry-history-badge')?.dataset?.id, 10);
				const warranty = storeGetWarranties().find(w => w.id === id);
				if (typeof window.openExpiryHistoryModal === 'function' && id) {
					window.openExpiryHistoryModal(warranty || id);
				}
				return;
			}
			if (e.target.closest('.edit-btn')) {
				e.preventDefault();
				const el = e.target.closest('.edit-btn');
				if (el?.disabled) return;
				const id = parseInt(el?.dataset?.id);
				const warranty = storeGetWarranties().find(w => w.id === id);
				if (warranty) {
					if (typeof openEditModal === 'function') {
						openEditModal(warranty);
					} else if (typeof window.openEditModal === 'function') {
						window.openEditModal(warranty);
					}
				}
				return;
			}
			if (e.target.closest('.duplicate-btn')) {
				e.preventDefault();
				const el = e.target.closest('.duplicate-btn');
				const id = parseInt(el?.dataset?.id);
				const warranty = storeGetWarranties().find(w => w.id === id);
				if (warranty && typeof window.openDuplicateForm === 'function') window.openDuplicateForm(warranty);
				return;
			}
			if (e.target.closest('.delete-btn')) {
				e.preventDefault();
				const el = e.target.closest('.delete-btn');
				const id = parseInt(el?.dataset?.id);
				const card = el?.closest('.warranty-card');
				const titleEl = card ? card.querySelector('.product-name-header .warranty-title') : null;
				const productName = titleEl ? titleEl.textContent.trim() : '';
				if (typeof window.openDeleteModal === 'function') window.openDeleteModal(id, productName);
				return;
			}
			if (e.target.closest('.notes-link')) {
				e.preventDefault();
				const el = e.target.closest('.notes-link');
				const id = parseInt(el?.dataset?.id);
				const warranty = storeGetWarranties().find(w => w.id === id);
				if (warranty && typeof window.showNotesModal === 'function') window.showNotesModal(warranty.notes, warranty);
				return;
			}
			if (e.target.closest('.archive-btn')) {
				e.preventDefault();
				const el = e.target.closest('.archive-btn');
				const id = parseInt(el?.dataset?.id);
				const card = el?.closest('.warranty-card');
				const titleEl = card ? card.querySelector('.product-name-header .warranty-title') : null;
				const productName = titleEl ? titleEl.textContent.trim() : '';
				if (typeof window.openArchiveModal === 'function') window.openArchiveModal(id, productName);
				return;
			}
			if (e.target.closest('.unarchive-btn')) {
				e.preventDefault();
				const id = parseInt(e.target.closest('.unarchive-btn')?.dataset?.id);
				if (Number.isFinite(id)) toggleArchive(id, false);
				return;
			}
			if (e.target.closest('.void-btn')) {
				e.preventDefault();
				const id = parseInt(e.target.closest('.void-btn')?.dataset?.id);
				const confirmMessage = (window.i18next && window.i18next.t('messages.confirm_void_warranty') || 'Void this warranty? It will be marked inactive and excluded from totals and notifications. You can restore it later.');
				if (Number.isFinite(id) && window.confirm(confirmMessage)) toggleVoid(id, true);
				return;
			}
			if (e.target.closest('.unvoid-btn')) {
				e.preventDefault();
				const id = parseInt(e.target.closest('.unvoid-btn')?.dataset?.id);
				if (Number.isFinite(id)) toggleVoid(id, false);
				return;
			}
		});
		list._wlcDelegated = true;
	}
	if (!document._wlcOverflowCloser) {
		document.addEventListener('click', (e) => {
			if (!e.target.closest('.card-overflow')) closeAllOverflowMenus();
		});
		document._wlcOverflowCloser = true;
	}
}

// Backward compatibility for legacy callers
if (typeof window !== 'undefined') {
	window.warrantyListController = {
		loadWarranties,
		waitForInFlightLoad,
		areWarrantiesLoaded,
		applyFilters,
		applyFilterBatch,
		clearAllFilters,
		renderWarranties,
		filterWarranties,
		populateAllFilters,
		populateTagFilter,
		populateVendorFilter,
		populateWarrantyTypeFilter,
		saveFilterPreferences,
		loadFilterAndSortPreferences,
		switchView,
		loadViewPreference,
		switchToPersonalView,
		switchToGlobalView,
		initViewControls,
		initEventListeners
	};
	// Legacy globals to avoid breaking existing references during staged extraction
	window.populateTagFilter = populateTagFilter;
	window.populateVendorFilter = populateVendorFilter;
	window.populateWarrantyTypeFilter = populateWarrantyTypeFilter;
	window.saveFilterPreferences = saveFilterPreferences;
	window.loadFilterAndSortPreferences = loadFilterAndSortPreferences;
	window.switchView = switchView;
	window.loadViewPreference = loadViewPreference;
	window.switchToPersonalView = switchToPersonalView;
	window.switchToGlobalView = switchToGlobalView;
	window.initViewControls = initViewControls;
	window.saveViewScopePreference = saveViewScopePreference;
	window.loadViewScopePreference = loadViewScopePreference;
}

export const init = initEventListeners;


