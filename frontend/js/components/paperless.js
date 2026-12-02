import authService from '../services/authService.js';
import { showToast, showLoadingSpinner, hideLoadingSpinner } from './ui.js';
import { loadWarranties, applyFilters } from '../controllers/warrantyListController.js';
import { getIsGlobalView, getUserPreferencePrefix, setUserPreferencePrefix } from '../store.js';

let paperlessNgxEnabled = false;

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
};

function resolvePreferencePrefix() {
	let prefix = getUserPreferencePrefix();
	if (prefix) return prefix;
	const user = authService.getCurrentUser?.();
	prefix = user?.is_admin ? 'admin_' : 'user_';
	setUserPreferencePrefix(prefix);
	return prefix;
}

function getAuthToken() {
	return authService.getToken() || localStorage.getItem('auth_token');
}

// Paperless document fields (title, correspondent, tag names) are
// user-controlled text from the Paperless instance; they must be escaped
// before being placed into innerHTML.
function escapeHtml(value = '') {
	return String(value)
		.replace(/&/g, '&amp;')
		.replace(/</g, '&lt;')
		.replace(/>/g, '&gt;')
		.replace(/"/g, '&quot;')
		.replace(/'/g, '&#39;');
}

function getSelectionInputId(documentType) {
	if (documentType.startsWith('edit_')) {
		const base = documentType.replace('edit_', '');
		return `selectedEditPaperless${capitalize(base)}`;
	}
	return `selectedPaperless${capitalize(documentType)}`;
}

function getSelectionDisplayId(documentType) {
	if (documentType.startsWith('edit_')) {
		return `selectedEdit${capitalize(documentType.replace('edit_', ''))}FromPaperless`;
	}
	return `selected${capitalize(documentType)}FromPaperless`;
}

function capitalize(value = '') {
	return value.charAt(0).toUpperCase() + value.slice(1);
}

export function showPaperlessUploadLoading(documentType) {
	let overlay = document.getElementById('paperless-upload-overlay');
	if (overlay) {
		overlay.style.display = 'flex';
		return;
	}
	overlay = document.createElement('div');
	overlay.id = 'paperless-upload-overlay';
	overlay.innerHTML = `
		<div class="paperless-upload-modal">
			<div class="paperless-upload-content">
				<div class="paperless-upload-spinner"></div>
				<h3>${window.t ? window.t('paperless.uploading_documents') : 'Uploading documents...'}</h3>
				<p id="paperless-upload-status">${window.t ? window.t('paperless.uploading', { documentType }) : `Uploading ${documentType}`} </p>
				<div class="paperless-upload-progress">
					<div class="paperless-upload-progress-bar" id="paperless-progress-bar"></div>
				</div>
			</div>
		</div>
	`;
	document.body.appendChild(overlay);
}

export function updatePaperlessUploadStatus(message, isProcessing = false) {
	const statusEl = document.getElementById('paperless-upload-status');
	const progressBar = document.getElementById('paperless-progress-bar');
	if (statusEl) statusEl.textContent = message;
	if (progressBar) {
		progressBar.classList.toggle('processing', isProcessing);
	}
}

export function hidePaperlessUploadLoading() {
	const overlay = document.getElementById('paperless-upload-overlay');
	if (!overlay) return;
	const progressBar = document.getElementById('paperless-progress-bar');
	if (progressBar) progressBar.classList.remove('processing');
	overlay.remove();
}

let paperlessStatusPromise = null;
let paperlessStatusChecked = false;

export async function checkPaperlessNgxStatus(force = false) {
	if (!force && paperlessStatusChecked) {
		return paperlessNgxEnabled;
	}
	if (!force && paperlessStatusPromise) {
		return paperlessStatusPromise;
	}
	const runCheck = (async () => {
		try {
			const token = getAuthToken();
			if (!token) return false;
			// Any signed-in user may read the enabled flag (see
			// GET /api/paperless/status). The old /api/admin/settings
			// route is admin-only, so it hid Paperless browse/link from
			// every non-admin user; it remains only as a fallback.
			const statusResponse = await fetch('/api/paperless/status', {
				headers: {
					Authorization: `Bearer ${token}`,
					'Content-Type': 'application/json',
				},
			});
			if (statusResponse.ok) {
				const status = await statusResponse.json();
				paperlessNgxEnabled = status.paperless_enabled === 'true' || status.paperless_enabled === true;
				paperlessStatusChecked = true;
				window.paperlessNgxEnabled = paperlessNgxEnabled;
				return paperlessNgxEnabled;
			}
			const response = await fetch('/api/admin/settings', {
				headers: {
					Authorization: `Bearer ${token}`,
					'Content-Type': 'application/json',
				},
			});
			if (!response.ok) return false;
			const settings = await response.json();
			paperlessNgxEnabled = settings.paperless_enabled === 'true';
			paperlessStatusChecked = true;
			window.paperlessNgxEnabled = paperlessNgxEnabled;
			return paperlessNgxEnabled;
		} catch (error) {
			console.error('[paperless] Failed to check status', error);
			return false;
		} finally {
			if (paperlessStatusPromise === runCheck) {
				paperlessStatusPromise = null;
			}
		}
	})();
	paperlessStatusPromise = runCheck;
	return runCheck;
}

export async function initPaperlessIntegration() {
	const isEnabled = await checkPaperlessNgxStatus();
	const infoAlert = document.getElementById('paperlessInfoAlert');
	['invoice', 'manual'].forEach((type) => {
		const addSelection = document.getElementById(`${type}StorageSelection`);
		const editSelection = document.getElementById(`edit${capitalize(type)}StorageSelection`);
		if (addSelection) addSelection.style.display = isEnabled ? 'block' : 'none';
		if (editSelection) editSelection.style.display = isEnabled ? 'block' : 'none';
	});
	if (infoAlert) infoAlert.style.display = isEnabled ? 'block' : 'none';
	togglePaperlessBrowseSections();
}

export function getStorageOption(documentType, isEdit = false) {
	const allowed = ['invoice', 'manual'];
	if (!allowed.includes(documentType)) return 'local';
	// For add form: invoiceStorage, manualStorage (lowercase)
	// For edit form: editInvoiceStorage, editManualStorage (capitalize after 'edit')
	const name = isEdit 
		? `edit${capitalize(documentType)}Storage`
		: `${documentType}Storage`;
	const radio = document.querySelector(`input[name="${name}"]:checked`);
	return radio ? radio.value : 'local';
}

async function uploadToPaperlessNgx(file, documentType, productName) {
	try {
		const token = getAuthToken();
		if (!token) throw new Error('Authentication token not available');
		showPaperlessUploadLoading(documentType);

		const formData = new FormData();
		formData.append('file', file);
		formData.append('document_type', documentType);
		// Issue #147: title the Paperless document after the product, not the
		// generated "Warracker ..." filename-style title
		const typeLabel = documentType.charAt(0).toUpperCase() + documentType.slice(1);
		const title = productName ? `${productName} - ${typeLabel}` : `Warracker ${documentType} - ${file.name}`;
		formData.append('title', title);
		formData.append('tags', ['warracker', documentType].join(','));

		updatePaperlessUploadStatus(window.t ? window.t('paperless.uploading_to_server') : 'Uploading file to Paperless-ngx...');
		const response = await fetch('/api/paperless/upload', {
			method: 'POST',
			headers: { Authorization: `Bearer ${token}` },
			body: formData,
		});
		if (!response.ok) {
			let errorMessage = window.t ? window.t('paperless.upload_failed') : 'Failed to upload to Paperless-ngx';
			try {
				const errorData = await response.json();
				errorMessage = errorData.error || errorMessage;
			} catch {
				errorMessage = `HTTP ${response.status}: ${response.statusText}`;
			}
			hidePaperlessUploadLoading();
			throw new Error(errorMessage);
		}
		const result = await response.json();
		if (result.document_id) {
			updatePaperlessUploadStatus(window.t ? window.t('paperless.upload_complete') : 'Document uploaded and ready!');
		} else {
			updatePaperlessUploadStatus(window.t ? window.t('paperless.upload_processing') : 'Document uploaded, processing...', true);
		}
		return {
			success: true,
			document_id: result.document_id,
			message: result.message,
			error: result.error,
		};
	} catch (error) {
		console.error('[paperless] Upload error', error);
		hidePaperlessUploadLoading();
		return { success: false, error: error.message };
	}
}

export async function processPaperlessUploads(formData) {
	if (!paperlessNgxEnabled) return {};
	const uploads = {};
	const documentTypes = ['invoice', 'manual'];
	for (const docType of documentTypes) {
		const storage = formData.get(`${docType}Storage`) || 'local';
		const input = document.getElementById(docType);
		const file = input?.files[0];
		if (storage === 'paperless' && file) {
			const uploadResult = await uploadToPaperlessNgx(file, docType, formData.get('product_name'));
			if (uploadResult.success || (uploadResult.error?.includes('duplicate') && uploadResult.document_id)) {
				const mapping = {
					productPhoto: 'paperless_photo_id',
					invoice: 'paperless_invoice_id',
					manual: 'paperless_manual_id',
					otherDocument: 'paperless_other_id',
				};
				const dbField = mapping[docType];
				if (dbField && uploadResult.document_id) {
					uploads[dbField] = uploadResult.document_id;
					hidePaperlessUploadLoading();
					if (uploadResult.error?.includes('duplicate')) {
						showToast(window.t ? window.t('paperless.duplicate_linked') : 'Duplicate document detected in Paperless-ngx. Linked to existing document.', 'info');
					}
				} else if (dbField && !uploadResult.document_id) {
					updatePaperlessUploadStatus(window.t ? window.t('paperless.processing_search') : 'Document processing, searching for link...', true);
				}
				if (formData.has(docType)) formData.delete(docType);
			} else {
				throw new Error(uploadResult.error || 'Failed to upload document to Paperless-ngx');
			}
		}
	}
	return uploads;
}

export async function processEditPaperlessUploads(formData) {
	if (!paperlessNgxEnabled) return {};
	const uploads = {};
	const documentTypes = ['invoice', 'manual'];
	for (const docType of documentTypes) {
		const storage = getStorageOption(docType, true);
		if (storage !== 'paperless') continue;
		const input = document.getElementById(`edit${capitalize(docType)}`);
		const file = input?.files[0];
		if (!file) continue;
		const uploadResult = await uploadToPaperlessNgx(file, docType, formData.get('product_name'));
		if (uploadResult.success || (uploadResult.error?.includes('duplicate') && uploadResult.document_id)) {
			const mapping = {
				productPhoto: 'paperless_photo_id',
				invoice: 'paperless_invoice_id',
				manual: 'paperless_manual_id',
				otherDocument: 'paperless_other_id',
			};
			const dbField = mapping[docType];
			if (dbField && uploadResult.document_id) {
				uploads[dbField] = uploadResult.document_id;
				hidePaperlessUploadLoading();
				if (uploadResult.error?.includes('duplicate')) {
					showToast(window.t ? window.t('paperless.duplicate_linked') : 'Duplicate document detected in Paperless-ngx. Linked to existing document.', 'info');
				}
			} else if (dbField && !uploadResult.document_id) {
				updatePaperlessUploadStatus(window.t ? window.t('paperless.processing_search') : 'Document processing, searching for link...', true);
			}
			if (formData.has(docType)) formData.delete(docType);
		} else {
			throw new Error(uploadResult.error || 'Failed to upload document to Paperless-ngx');
		}
	}
	return uploads;
}

async function debugPaperlessConfiguration() {
	try {
		const token = getAuthToken();
		if (!token) return null;
		const response = await fetch('/api/paperless/debug', {
			headers: {
				Authorization: `Bearer ${token}`,
				'Content-Type': 'application/json',
			},
		});
		if (!response.ok) return null;
		return response.json();
	} catch (error) {
		console.error('[paperless] debug failed', error);
		return null;
	}
}

async function getUserPaperlessViewPreference(warrantyContext = null) {
	const prefix = resolvePreferencePrefix();
	const local = localStorage.getItem(`${prefix}paperlessViewInApp`);
	const globalView = getIsGlobalView();
	const currentUser = authService.getCurrentUser?.();
	if (warrantyContext && globalView && currentUser && warrantyContext.user_id && warrantyContext.user_id !== currentUser.id) {
		return true;
	}
	if (local !== null) return local === 'true';
	try {
		const token = getAuthToken();
		if (!token) return false;
		const response = await fetch('/api/auth/preferences', {
			headers: { Authorization: `Bearer ${token}` },
		});
		if (!response.ok) return false;
		const prefs = await response.json();
		return Boolean(prefs.paperless_view_in_app);
	} catch (error) {
		console.warn('[paperless] Failed to read user preference', error);
		return false;
	}
}

const SAFE_INLINE_BLOB_MIME_TYPES = new Set([
	'application/pdf',
	'image/png',
	'image/jpeg',
	'image/webp',
	'image/gif',
	'text/plain',
]);

function extractFilenameFromResponse(response, fallbackName) {
	const cd = response?.headers?.get?.('Content-Disposition') || '';
	const utf8Match = cd.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
	if (utf8Match) {
		try { return decodeURIComponent(utf8Match[1].trim()); } catch (_) {}
	}
	const plainMatch = cd.match(/filename\s*=\s*"?([^";]+)"?/i);
	if (plainMatch && plainMatch[1]) return plainMatch[1].trim();
	return fallbackName;
}

export async function openPaperlessDocument(paperlessId, warrantyContext = null) {
	try {
		const debugInfo = await debugPaperlessConfiguration();
		if (debugInfo && (!debugInfo.paperless_enabled || debugInfo.paperless_enabled === 'false')) {
			showToast(window.t ? window.t('paperless.disabled') : 'Paperless-ngx integration is not enabled', 'error');
			return;
		}
		const token = getAuthToken();
		if (!token) {
			showToast(window.t ? window.t('messages.authentication_required') : 'Authentication required', 'error');
			return;
		}
		const viewInApp = await getUserPaperlessViewPreference(warrantyContext);
		if (viewInApp) {
			// Fetch with the token in the Authorization header and open
			// a blob URL: a token in the query string would persist in
			// browser history and in the service worker cache (AUTH-02).
			const fileResponse = await fetch(`/api/paperless-file/${paperlessId}`, {
				headers: { Authorization: `Bearer ${token}` },
			});
			if (!fileResponse.ok) throw new Error('Failed to open document');
			const blob = await fileResponse.blob();
			const mimeType = (blob.type || '').split(';')[0].trim().toLowerCase();
			if (SAFE_INLINE_BLOB_MIME_TYPES.has(mimeType)) {
				const blobUrl = window.URL.createObjectURL(blob);
				const win = window.open(blobUrl, '_blank');
				if (win) {
					try { win.opener = null; } catch (_) {}
				}
				setTimeout(() => window.URL.revokeObjectURL(blobUrl), 10000);
				if (!win) showToast(window.t ? window.t('paperless.popup_blocked') : 'Please allow popups to view documents', 'warning');
			} else {
				// Never render active or unrecognized content types in a same-origin blob tab.
				const downloadBlob = new Blob([blob], { type: 'application/octet-stream' });
				const blobUrl = window.URL.createObjectURL(downloadBlob);
				const link = document.createElement('a');
				link.style.display = 'none';
				link.href = blobUrl;
				link.download = extractFilenameFromResponse(fileResponse, `document-${paperlessId}`);
				document.body.appendChild(link);
				link.click();
				document.body.removeChild(link);
				setTimeout(() => window.URL.revokeObjectURL(blobUrl), 10000);
			}
			return;
		}
		const response = await fetch('/api/paperless/url', {
			headers: { Authorization: `Bearer ${token}` },
		});
		if (!response.ok) throw new Error('Failed to get Paperless-ngx URL');
		const result = await response.json();
		if (!result.success) throw new Error(result.message || 'Failed to get Paperless-ngx URL');
		const baseUrl = result.url.replace(/\/$/, '');
		const docUrl = `${baseUrl}/documents/${paperlessId}/details`;
		const win = window.open(docUrl, '_blank');
		if (win) {
			try { win.opener = null; } catch (_) {}
		} else {
			showToast(window.t ? window.t('paperless.popup_blocked') : 'Please allow popups to view documents in Paperless-ngx', 'warning');
		}
	} catch (error) {
		console.error('[paperless] openPaperlessDocument failed', error);
		showToast(error.message || 'Error opening document', 'error');
	}
}

export async function autoLinkRecentDocuments(warrantyId, documentTypes = ['invoice', 'manual'], maxRetries = 10, retryDelay = 10000, fileInfo = {}) {
	const token = getAuthToken();
	if (!token) return;
	let attempt = 0;
	const tryLinking = async () => {
		attempt += 1;
		try {
			const debugInfo = await debugPaperlessConfiguration();
			if (!debugInfo || !debugInfo.paperless_enabled) return;
			let linkedDocuments = [];
			for (const [docType, filename] of Object.entries(fileInfo)) {
				if (!documentTypes.includes(docType)) continue;
				const baseName = filename.replace(/\.[^/.]+$/, '');
				const queries = [filename, baseName, `"${filename}"`, `"${baseName}"`, `Warracker ${docType} - ${baseName}`];
				for (const query of queries) {
					const response = await fetch(`/api/paperless/search?ordering=-created&query=${encodeURIComponent(query)}`, {
						headers: {
							Authorization: `Bearer ${token}`,
							'Content-Type': 'application/json',
						},
					});
					if (!response.ok) continue;
					const result = await response.json();
					const docs = result.results || [];
					const oneDayAgo = new Date(Date.now() - 24 * 60 * 60 * 1000);
					const recentDocs = docs.filter((doc) => {
						try {
							const docDate = new Date(doc.created);
							return docDate > oneDayAgo;
						} catch {
							return true;
						}
					});
					if (recentDocs.length > 0) {
						linkedDocuments = linkedDocuments.concat(recentDocs.map((doc) => ({ docType, document_id: doc.id })));
						break;
					}
				}
			}
			if (!linkedDocuments.length) {
				if (attempt < maxRetries) {
					setTimeout(tryLinking, retryDelay);
				} else {
					hidePaperlessUploadLoading();
				}
				return;
			}
			const linkPayload = {
				warranty_id: warrantyId,
				documents: linkedDocuments,
			};
			const response = await fetch('/api/paperless/link-documents', {
				method: 'POST',
				headers: {
					Authorization: `Bearer ${token}`,
					'Content-Type': 'application/json',
				},
				body: JSON.stringify(linkPayload),
			});
			if (!response.ok) {
				throw new Error(await response.text());
			}
			hidePaperlessUploadLoading();
			showToast(window.t ? window.t('paperless.documents_linked') : 'Documents linked successfully', 'success');
			await loadWarranties(true);
			setTimeout(() => loadSecureImages(), 200);
		} catch (error) {
			console.error('[paperless] autoLink failed', error);
			if (attempt < maxRetries) {
				setTimeout(tryLinking, retryDelay);
			} else {
				hidePaperlessUploadLoading();
			}
		}
	};
	tryLinking();
}

export function openPaperlessBrowser(documentType) {
	browserState.documentType = documentType;
	browserState.mode = documentType.startsWith('edit_') ? 'edit' : 'add';
	browserState.currentPage = 1;
	browserState.searchQuery = '';
	const modal = document.getElementById('paperlessBrowserModal');
	if (modal) {
		modal.classList.add('active');
		const searchInput = document.getElementById('paperlessSearchInput');
		const typeFilter = document.getElementById('paperlessTypeFilter');
		const tagFilter = document.getElementById('paperlessTagFilter');
		if (searchInput) searchInput.value = '';
		if (typeFilter) typeFilter.value = '';
		if (tagFilter) tagFilter.value = '';
		const selectBtn = document.getElementById('selectPaperlessDocBtn');
		if (selectBtn) selectBtn.style.display = 'none';
		fetchPaperlessDocuments();
		loadPaperlessTags();
	}
}

function closePaperlessBrowser() {
	const modal = document.getElementById('paperlessBrowserModal');
	if (modal) modal.classList.remove('active');
	browserState.selectedDocument = null;
	const selectBtn = document.getElementById('selectPaperlessDocBtn');
	if (selectBtn) selectBtn.style.display = 'none';
}

async function fetchPaperlessDocuments(page = 1, query = '') {
	try {
		const token = getAuthToken();
		if (!token) throw new Error('Authentication required');
		showPaperlessLoading();
		const PAGE_SIZE = 25;
		const offset = (page - 1) * PAGE_SIZE;
		const params = new URLSearchParams();
		params.append('limit', PAGE_SIZE.toString());
		params.append('offset', offset.toString());
		if (query) params.append('query', query);
		const response = await fetch(`/api/paperless/search?${params.toString()}`, {
			headers: {
				Authorization: `Bearer ${token}`,
				'Content-Type': 'application/json',
			},
		});
		if (!response.ok) throw new Error('Failed to fetch documents');
		const data = await response.json();
		browserState.currentPage = page;
		browserState.totalPages = Math.ceil((data.count || 0) / PAGE_SIZE) || 1;
		browserState.documents = data.results || [];
		renderPaperlessDocuments();
		updatePaperlessPagination();
	} catch (error) {
		console.error('[paperless] browse failed', error);
		showPaperlessError(error.message || 'Failed to load documents');
	}
}

async function loadPaperlessTags() {
	try {
		const token = getAuthToken();
		if (!token) return;
		const response = await fetch('/api/paperless/tags', {
			headers: {
				Authorization: `Bearer ${token}`,
				'Content-Type': 'application/json',
			},
		});
		if (!response.ok) return;
		const data = await response.json();
		const tagFilter = document.getElementById('paperlessTagFilter');
		if (!tagFilter) return;
		const allTagsLabel = (window.t ? window.t('paperless.all_tags') : null) || 'All Tags';
		tagFilter.innerHTML = `<option value="">${escapeHtml(allTagsLabel === 'paperless.all_tags' ? 'All Tags' : allTagsLabel)}</option>`;
		if (data.results) {
			data.results.forEach((tag) => {
				const option = document.createElement('option');
				option.value = tag.id;
				option.textContent = tag.name;
				tagFilter.appendChild(option);
			});
		}
	} catch (error) {
		console.error('[paperless] Failed to load tags', error);
	}
}

function renderPaperlessDocuments() {
	const container = document.getElementById('paperlessDocumentsList');
	if (!container) return;
	container.textContent = '';
	if (!browserState.documents.length) {
		showPaperlessError(window.t ? window.t('paperless.no_documents_found') : 'No documents found');
		return;
	}
	browserState.documents.forEach((doc) => {
		const item = document.createElement('div');
		item.className = 'paperless-document-item';
		item.dataset.id = doc.id;
		item.innerHTML = `
			<div class="document-title">${escapeHtml(doc.title || '')}</div>
			<div class="document-meta">
				<span><i class="fas fa-calendar"></i> ${doc.created ? new Date(doc.created).toLocaleDateString() : ''}</span>
				<span><i class="fas fa-file"></i> ${escapeHtml(doc.mime_type || 'Unknown')}</span>
				${doc.correspondent ? `<span><i class="fas fa-user"></i> ${escapeHtml(doc.correspondent)}</span>` : ''}
			</div>
			${Array.isArray(doc.tags) && doc.tags.length ? `
				<div class="document-tags">
					${doc.tags.map((tag) => `<span class="document-tag">${escapeHtml(tag)}</span>`).join('')}
				</div>` : ''}
		`;
		item.addEventListener('click', () => selectPaperlessDocument(doc.id));
		container.appendChild(item);
	});
}

function selectPaperlessDocument(documentId) {
	document.querySelectorAll('.paperless-document-item').forEach((item) => {
		item.classList.remove('selected');
	});
	const selectedItem = document.querySelector(`[data-id="${documentId}"]`);
	if (selectedItem) {
		selectedItem.classList.add('selected');
		const allDocs = browserState.documents.concat(window.currentPaperlessDocuments || []);
		const found = allDocs.find((d) => d.id === documentId);
		const titleEl = selectedItem.querySelector('.document-title');
		browserState.selectedDocument = found || { id: documentId, title: titleEl ? titleEl.textContent : `Document #${documentId}` };
		const selectBtn = document.getElementById('selectPaperlessDocBtn');
		if (selectBtn) {
			selectBtn.style.display = 'inline-block';
			selectBtn.onclick = () => confirmPaperlessSelection();
		}
	}
}

function confirmPaperlessSelection() {
	const doc = browserState.selectedDocument;
	if (!doc) return;
	const type = browserState.documentType;
	const inputId = getSelectionInputId(type);
	const displayId = getSelectionDisplayId(type);
	let input = document.getElementById(inputId);
	if (!input) {
		input = document.createElement('input');
		input.type = 'hidden';
		input.id = inputId;
		input.name = inputId;
		document.body.appendChild(input);
	}
	input.value = doc.id;
	const display = document.getElementById(displayId);
	if (display) {
		display.style.display = 'flex';
		const nameEl = display.querySelector('.selected-doc-name');
		if (nameEl) nameEl.textContent = doc.title || `Document #${doc.id}`;
	}
	closePaperlessBrowser();
}

function updatePaperlessSelectionUI() {
	const types = ['invoice', 'manual', 'productPhoto', 'otherDocument', 'edit_invoice', 'edit_manual', 'edit_productPhoto', 'edit_otherDocument'];
	types.forEach((type) => {
		const inputId = getSelectionInputId(type);
		const input = document.getElementById(inputId);
		const display = document.getElementById(getSelectionDisplayId(type));
		if (!display) return;
		if (input && input.value) {
			display.style.display = 'flex';
			const nameEl = display.querySelector('.selected-doc-name');
			if (nameEl) nameEl.textContent = `${window.t ? window.t('paperless.document_selected') : 'Document selected'} (#${input.value})`;
		} else {
			display.style.display = 'none';
		}
	});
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
	const searchInput = document.getElementById('paperlessSearchInput');
	const query = searchInput ? searchInput.value.trim() : '';
	fetchPaperlessDocuments(targetPage, query);
}

function updatePaperlessPagination() {
	const paginationDiv = document.getElementById('paperlessPagination');
	const prevBtn = document.getElementById('prevPageBtn');
	const nextBtn = document.getElementById('nextPageBtn');
	const pageInfo = document.getElementById('pageInfo');
	if (!paginationDiv) return;
	if (browserState.totalPages <= 1) {
		paginationDiv.style.display = 'none';
		return;
	}
	paginationDiv.style.display = 'flex';
	if (prevBtn) prevBtn.disabled = browserState.currentPage <= 1;
	if (nextBtn) nextBtn.disabled = browserState.currentPage >= browserState.totalPages;
	if (pageInfo) {
		const pageText = (window.i18next && window.i18next.isInitialized)
			? window.i18next.t('paperless.page_of', {
				current: browserState.currentPage,
				total: browserState.totalPages,
				defaultValue: `Page ${browserState.currentPage} of ${browserState.totalPages}`,
			})
			: `Page ${browserState.currentPage} of ${browserState.totalPages}`;
		pageInfo.textContent = pageText;
	}
}

function showPaperlessLoading() {
	const container = document.getElementById('paperlessDocumentsList');
	if (!container) return;
	container.innerHTML = `<div class="loading-message" style="text-align: center; padding: 40px;">
		<i class="fas fa-spinner fa-spin"></i> ${window.t ? window.t('paperless.loading_documents') : 'Loading documents...'}
	</div>`;
}

function showPaperlessError(message) {
	const container = document.getElementById('paperlessDocumentsList');
	if (!container) return;
	container.innerHTML = `<div class="no-documents-message">
		<i class="fas fa-exclamation-triangle"></i>
		<h4>${escapeHtml(window.t ? window.t('errors.error') : 'Error')}</h4>
		<p>${escapeHtml(message == null ? '' : message)}</p>
	</div>`;
}

export function togglePaperlessBrowseSections() {
	const browseSections = document.querySelectorAll('.paperless-browse-section');
	browseSections.forEach((section) => {
		section.style.display = paperlessNgxEnabled ? 'block' : 'none';
	});
}

// Image preload cache - bounded LRU storing blob URLs by secure path
const imageCache = new Map();
const cachedBlobUrls = new Set();
const MAX_CACHED_IMAGES = 250;
const inFlightImageLoads = new Map();
const MAX_CONCURRENT_IMAGE_FETCHES = 4;
let activeImageFetches = 0;
let imageFetchQueue = [];
let imageFetchQueueHead = 0;
let secureImageObserver = null;

function runWithImageConcurrencyLimit(task) {
	return new Promise((resolve, reject) => {
		const start = () => {
			activeImageFetches += 1;
			Promise.resolve()
				.then(task)
				.then(resolve, reject)
				.finally(() => {
					activeImageFetches -= 1;
					if (imageFetchQueueHead < imageFetchQueue.length) {
						const next = imageFetchQueue[imageFetchQueueHead++];
						if (imageFetchQueueHead > 64 && imageFetchQueueHead * 2 >= imageFetchQueue.length) {
							imageFetchQueue = imageFetchQueue.slice(imageFetchQueueHead);
							imageFetchQueueHead = 0;
						}
						if (next) next();
					} else if (imageFetchQueue.length > 0) {
						imageFetchQueue = [];
						imageFetchQueueHead = 0;
					}
				});
		};
		if (activeImageFetches < MAX_CONCURRENT_IMAGE_FETCHES) {
			start();
		} else {
			imageFetchQueue.push(start);
		}
	});
}

function cacheImageBlobUrl(secureUrl, blobUrl) {
	if (imageCache.has(secureUrl)) {
		imageCache.delete(secureUrl);
	}
	imageCache.set(secureUrl, blobUrl);
	cachedBlobUrls.add(blobUrl);
	while (imageCache.size > MAX_CACHED_IMAGES) {
		const oldestKey = imageCache.keys().next().value;
		const oldestUrl = imageCache.get(oldestKey);
		imageCache.delete(oldestKey);
		if (oldestUrl) {
			cachedBlobUrls.delete(oldestUrl);
			try {
				URL.revokeObjectURL(oldestUrl);
			} catch (_) {
				// Ignore revoke errors
			}
		}
	}
}

function fetchSecureImageBlobUrl(secureUrl, token) {
	if (imageCache.has(secureUrl)) {
		const existing = imageCache.get(secureUrl);
		// Touch LRU order
		imageCache.delete(secureUrl);
		imageCache.set(secureUrl, existing);
		return Promise.resolve(existing);
	}
	if (inFlightImageLoads.has(secureUrl)) {
		return inFlightImageLoads.get(secureUrl);
	}
	const promise = runWithImageConcurrencyLimit(async () => {
		const response = await fetch(secureUrl, {
			headers: { Authorization: `Bearer ${token}` },
		});
		if (!response.ok) return null;
		const blob = await response.blob();
		const blobUrl = URL.createObjectURL(blob);
		cacheImageBlobUrl(secureUrl, blobUrl);
		return blobUrl;
	})
		.catch(() => null)
		.finally(() => {
			inFlightImageLoads.delete(secureUrl);
		});
	inFlightImageLoads.set(secureUrl, promise);
	return promise;
}

// Preload images from warranties data before rendering (capped to visible batch)
export async function preloadWarrantyImages(warranties) {
	const token = getAuthToken();
	if (!token || !Array.isArray(warranties)) return;

	const uniquePaths = [];
	const seen = new Set();
	for (let i = 0; i < warranties.length && uniquePaths.length < 24; i += 1) {
		const w = warranties[i];
		if (!w || !w.product_photo_path || w.product_photo_path === 'null') continue;
		const path = `/api/secure-file/${w.product_photo_path.replace('uploads/', '')}`;
		if (!seen.has(path) && !imageCache.has(path)) {
			seen.add(path);
			uniquePaths.push(path);
		}
	}

	if (uniquePaths.length === 0) return;
	await Promise.all(uniquePaths.map((secureUrl) => fetchSecureImageBlobUrl(secureUrl, token)));
}

async function applySecureImage(img, token) {
	try {
		const secureUrl = img.getAttribute('data-secure-src');
		if (!secureUrl) return;

		const existingBlobUrl = img.getAttribute('data-blob-url');
		// Skip if already loaded and has valid blob URL
		if (img.classList.contains('loaded') && existingBlobUrl && img.src.startsWith('blob:')) {
			return;
		}
		// Only revoke a detached blob URL if it is not still referenced by imageCache
		if (existingBlobUrl) {
			if (!cachedBlobUrls.has(existingBlobUrl)) {
				URL.revokeObjectURL(existingBlobUrl);
			}
			img.removeAttribute('data-blob-url');
			img.classList.remove('loaded');
		}

		// Reuse cache or deduplicated in-flight fetch (with bounded concurrency)
		const blobUrl = await fetchSecureImageBlobUrl(secureUrl, token);
		if (!blobUrl) {
			img.style.display = 'none';
			return;
		}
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
		secureImageObserver = new IntersectionObserver(
			(entries) => {
				const token = getAuthToken();
				if (!token) return;
				for (let i = 0; i < entries.length; i += 1) {
					const entry = entries[i];
					if (!entry.isIntersecting) continue;
					const img = entry.target;
					secureImageObserver.unobserve(img);
					applySecureImage(img, token);
				}
			},
			{ rootMargin: '400px 0px' },
		);
	}
	return secureImageObserver;
}

export async function loadSecureImages(root = null) {
	const token = getAuthToken();
	if (!token) return;
	const scope = root && typeof root.querySelectorAll === 'function' ? root : document;
	const secureImages = scope.querySelectorAll('img.secure-image[data-secure-src]');
	if (!secureImages.length) return;

	const observer = getSecureImageObserver();
	const immediatePromises = [];

	for (let i = 0; i < secureImages.length; i += 1) {
		const img = secureImages[i];
		const secureUrl = img.getAttribute('data-secure-src');
		if (!secureUrl) continue;
		const existingBlobUrl = img.getAttribute('data-blob-url');
		if (img.classList.contains('loaded') && existingBlobUrl && img.src.startsWith('blob:')) {
			continue;
		}
		// Apply immediately if cached or when IntersectionObserver is unavailable (e.g. unit tests)
		if (!observer || imageCache.has(secureUrl)) {
			immediatePromises.push(applySecureImage(img, token));
		} else {
			observer.observe(img);
		}
	}

	if (immediatePromises.length) {
		await Promise.all(immediatePromises);
	}
}

// Clear cache (call when user logs out or warranties change significantly)
export function clearImageCache() {
	imageCache.forEach((blobUrl) => URL.revokeObjectURL(blobUrl));
	imageCache.clear();
	cachedBlobUrls.clear();
	inFlightImageLoads.clear();
	if (secureImageObserver) {
		secureImageObserver.disconnect();
	}
}

if (typeof window !== 'undefined') {
	window.openPaperlessDocument = openPaperlessDocument;
	window.openPaperlessBrowser = openPaperlessBrowser;
	window.selectPaperlessDocument = selectPaperlessDocument;
	window.confirmPaperlessSelection = confirmPaperlessSelection;
	window.clearPaperlessSelection = clearPaperlessSelection;
	window.autoLinkRecentDocuments = autoLinkRecentDocuments;
	window.loadSecureImages = loadSecureImages;
	window.preloadWarrantyImages = preloadWarrantyImages;
	window.clearImageCache = clearImageCache;
	window.changePage = changePage;
	// Expose via components namespace for modular access
	window.components = window.components || {};
	window.components.paperless = Object.assign(window.components.paperless || {}, {
		checkPaperlessNgxStatus,
		initPaperlessIntegration,
		loadSecureImages,
		preloadWarrantyImages,
		clearImageCache,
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
function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

export function renderLoading(container) {
  if (!container) return;
  container.textContent = '';
  const wrap = el('div', 'loading-message');
  wrap.style.textAlign = 'center';
  wrap.style.padding = '40px';
  const spinner = el('i', 'fas fa-spinner fa-spin');
  wrap.appendChild(spinner);
  wrap.appendChild(document.createTextNode(' ' + ((window.i18next && window.i18next.t('paperless.loading_documents')) || 'Loading documents...')));
  container.appendChild(wrap);
}

export function renderError(container, message) {
  if (!container) return;
  container.textContent = '';
  const wrap = el('div', 'no-documents-message');
  const icon = el('i', 'fas fa-exclamation-triangle');
  const h4 = el('h4', null, (window.i18next && window.i18next.t('errors.error')) || 'Error');
  const p = el('p', null, message || ((window.i18next && window.i18next.t('paperless.failed_to_load')) || 'Failed to load documents'));
  wrap.appendChild(icon);
  wrap.appendChild(h4);
  wrap.appendChild(p);
  container.appendChild(wrap);
}

function createDocItem(doc) {
  const item = el('div', 'paperless-document-item');
  item.dataset.id = String(doc.id);
  item.addEventListener('click', () => {
    if (window.selectPaperlessDocument) window.selectPaperlessDocument(doc.id);
  });

  const title = el('div', 'document-title', doc.title || '');
  const meta = el('div', 'document-meta');
  const createdDate = doc.created ? new Date(doc.created).toLocaleDateString() : '';
  const fileType = doc.mime_type || 'Unknown';
  const tags = Array.isArray(doc.tags) ? doc.tags : [];

  const dateSpan = el('span');
  dateSpan.appendChild(el('i', 'fas fa-calendar'));
  dateSpan.appendChild(document.createTextNode(' ' + createdDate));
  const typeSpan = el('span');
  typeSpan.appendChild(el('i', 'fas fa-file'));
  typeSpan.appendChild(document.createTextNode(' ' + fileType));
  meta.appendChild(dateSpan);
  meta.appendChild(typeSpan);
  if (doc.correspondent) {
    const corr = el('span');
    corr.appendChild(el('i', 'fas fa-user'));
    corr.appendChild(document.createTextNode(' ' + doc.correspondent));
    meta.appendChild(corr);
  }

  item.appendChild(title);
  item.appendChild(meta);

  if (tags.length > 0) {
    const tagsWrap = el('div', 'document-tags');
    tags.forEach(t => {
      const badge = el('span', 'document-tag', String(t));
      tagsWrap.appendChild(badge);
    });
    item.appendChild(tagsWrap);
  }

  return item;
}

export function renderDocumentsList(container, documents = []) {
  if (!container) return;
  container.textContent = '';
  if (!Array.isArray(documents) || documents.length === 0) {
    const wrap = el('div', 'no-documents-message');
    wrap.appendChild(el('i', 'fas fa-file-alt'));
    wrap.appendChild(el('h4', null, (window.i18next && window.i18next.t('paperless.no_documents_found')) || 'No documents found'));
    wrap.appendChild(el('p', null, (window.i18next && window.i18next.t('paperless.try_adjusting_filters')) || 'Try adjusting your search terms or filters.'));
    container.appendChild(wrap);
    return;
  }
  documents.forEach(doc => container.appendChild(createDocItem(doc)));
}

// Global exposure
if (typeof window !== 'undefined') {
  window.components = window.components || {};
  window.components.paperless = Object.assign(window.components.paperless || {}, {
    renderLoading,
    renderError,
    renderDocumentsList,
  });
}


