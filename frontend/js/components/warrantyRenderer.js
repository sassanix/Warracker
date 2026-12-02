import { getCurrentView, getFilters, getIsGlobalView } from '../store.js';
import { renderEmptyState } from './ui.js';
import authService from '../services/authService.js';
import {
	formatDate,
	calculateProductAge,
	calculateDurationFromDates,
} from '../lib/dates.js';
import {
	getCurrencySymbol,
	getCurrencySymbolByCode,
	getCurrencyPosition,
	formatCurrencyHTML,
} from '../lib/currency.js';
import { loadSecureImages } from './paperless.js';

const VIEW_BUTTON_IDS = {
	grid: 'gridViewBtn',
	list: 'listViewBtn',
	table: 'tableViewBtn',
};

const PHOTO_CONFIG = {
	grid: { size: 80, radius: 8, border: '2px solid var(--border-color)' },
	list: { size: 180, radius: 6, border: '2px solid var(--border-color)' },
	table: { size: 55, radius: 4, border: '1px solid var(--border-color)' },
};

const t = (key, fallback, options) => {
	try {
		if (window.i18next?.t) {
			return window.i18next.t(key, options);
		}
		return fallback;
	} catch (error) {
		console.warn('[warrantyRenderer] failed to translate', key, error);
		return fallback;
	}
};

const COLLATOR = typeof Intl !== 'undefined' && Intl.Collator
	? new Intl.Collator(undefined, { sensitivity: 'base' })
	: null;

const HTML_ESCAPE_CHARS = {
	'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
};

const RENDER_CHUNK_SIZE = 48;
let activeChunkObserver = null;
let renderGeneration = 0;

// Escape user-controlled strings before injecting into innerHTML templates
// (stored-XSS defense; safe for both element content and attribute contexts).
const escapeHtml = (text) => {
	if (text === null || text === undefined) return '';
	return String(text).replace(/[&<>"']/g, (s) => HTML_ESCAPE_CHARS[s]);
};

// Block javascript:/data:/vbscript: URLs in href attributes, including
// obfuscations using ASCII control characters (tabs/newlines) stripped by
// the WHATWG URL parser.
const sanitizeUrl = (url) => {
	const s = String(url || '').trim();
	const normalized = s.replace(/[\u0000-\u0020\u007f]+/g, '');
	if (/^(javascript|data|vbscript):/i.test(normalized)) return '#';
	return s;
};

const contrastColorCache = new Map();
function getContrastColor(hexColor) {
	if (!hexColor) return '#ffffff';
	const cached = contrastColorCache.get(hexColor);
	if (cached) return cached;
	const hex = hexColor.replace('#', '');
	const bigint = parseInt(hex, 16);
	if (Number.isNaN(bigint)) return '#ffffff';
	const r = (bigint >> 16) & 255;
	const g = (bigint >> 8) & 255;
	const b = bigint & 255;
	const luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
	const result = luminance > 0.5 ? '#000000' : '#ffffff';
	contrastColorCache.set(hexColor, result);
	return result;
}

function getElements() {
	return {
		list: document.getElementById('warrantiesList'),
		tableHeader: document.querySelector('.table-view-header'),
		gridBtn: document.getElementById(VIEW_BUTTON_IDS.grid),
		listBtn: document.getElementById(VIEW_BUTTON_IDS.list),
		tableBtn: document.getElementById(VIEW_BUTTON_IDS.table),
	};
}

function updateViewUI(currentView, isArchivedView, elements) {
	if (elements.tableHeader) {
		elements.tableHeader.classList.toggle('visible', currentView === 'table');
	}
	['grid', 'list', 'table'].forEach((view) => {
		const btn = elements[`${view}Btn`];
		if (btn) btn.classList.toggle('active', view === currentView);
	});
	if (elements.list) {
		elements.list.className = `warranties-list ${currentView}-view ${isArchivedView ? 'archived-view' : ''}`;
	}
}

function normalizeWarranties(warranties) {
	return Array.isArray(warranties) ? warranties.slice() : [];
}

function getExpirationTs(w) {
	if (typeof w._expTs === 'number') return w._expTs;
	if (w.is_lifetime) return Number.POSITIVE_INFINITY;
	return w.expiration_date ? new Date(w.expiration_date).getTime() : 0;
}

function getPurchaseTs(w) {
	if (typeof w._purchaseTs === 'number') return w._purchaseTs;
	return w.purchase_date ? new Date(w.purchase_date).getTime() : 0;
}

function compareText(a, b) {
	if (COLLATOR) return COLLATOR.compare(a, b);
	return a.localeCompare(b);
}

function sortWarranties(warranties, filters) {
	const todayTs = Date.now();
	switch (filters.sortBy) {
	case 'name':
		return warranties.sort((a, b) => compareText(
			a._productNameLower ?? (a.product_name || '').toLowerCase(),
			b._productNameLower ?? (b.product_name || '').toLowerCase(),
		));
	case 'purchase':
		return warranties.sort((a, b) => getPurchaseTs(b) - getPurchaseTs(a));
	case 'age':
		// Older purchase date = larger age in days; sort oldest first (descending age)
		return warranties.sort((a, b) => {
			const tsA = getPurchaseTs(a);
			const tsB = getPurchaseTs(b);
			const ageA = tsA && tsA <= todayTs ? (todayTs - tsA) : 0;
			const ageB = tsB && tsB <= todayTs ? (todayTs - tsB) : 0;
			return ageB - ageA;
		});
	case 'vendor':
		return warranties.sort((a, b) => compareText(
			a._vendorLower ?? (a.vendor || '').toLowerCase(),
			b._vendorLower ?? (b.vendor || '').toLowerCase(),
		));
	case 'warranty_type':
		return warranties.sort((a, b) => compareText(
			a._warrantyTypeLower ?? (a.warranty_type || '').toLowerCase(),
			b._warrantyTypeLower ?? (b.warranty_type || '').toLowerCase(),
		));
	case 'expiration':
	default:
		return warranties.sort((a, b) => {
			const tsA = getExpirationTs(a);
			const tsB = getExpirationTs(b);
			const isExpiredA = tsA < todayTs;
			const isExpiredB = tsB < todayTs;
			if (isExpiredA && !isExpiredB) return 1;
			if (!isExpiredA && isExpiredB) return -1;
			return tsA - tsB;
		});
	}
}

function buildRenderContext(currentView, isArchivedView, isGlobalView) {
	const currentUser = authService.getCurrentUser?.() || null;
	const claimsLabel = t('claims.claims', 'Claims');
	return {
		view: currentView,
		isArchivedView,
		isGlobalView,
		currentUserId: currentUser?.id ?? null,
		isAdmin: Boolean(currentUser?.is_admin),
		hasUser: Boolean(currentUser),
		currencySymbol: getCurrencySymbol(),
		currencyPosition: getCurrencyPosition(),
		labels: {
			lifetime: t('warranties.lifetime', 'Lifetime'),
			na: t('warranties.na', 'N/A'),
			archived: t('warranties.archived', 'Archived'),
			voidStatus: t('warranties.void', 'Void'),
			unknownStatus: t('warranties.unknown_status', 'Unknown Status'),
			notes: t('warranties.notes', 'Notes'),
			productWebsite: t('warranties.product_website', 'Product Website'),
			invoice: t('warranties.invoice_receipt_short', 'Invoice'),
			manual: t('warranties.product_manual', 'Manual'),
			files: t('warranties.files', 'Files'),
			storedInPaperless: escapeHtml(t('warranties.stored_in_paperless', 'Stored in Paperless-ngx')),
			link: t('warranties.link', 'Link'),
			price: t('warranties.price', 'Price'),
			serialNumber: t('warranties.serial_number', 'Serial Number'),
			owner: t('warranties.owner', 'Owner'),
			claimsTitle: escapeHtml(claimsLabel),
			claimsOpenTitle: escapeHtml(`${claimsLabel} (${t('claims.status_in_progress', 'In Progress')})`),
			claimsFinishedTitle: escapeHtml(`${claimsLabel} (${t('claims.status_resolved', 'Resolved')})`),
			viewOnly: escapeHtml(t('warranties.view_only_not_your_warranty', 'View only - not your warranty')),
			edit: escapeHtml(t('actions.edit', 'Edit')),
			editDisabledArchived: escapeHtml(t('warranties.edit_disabled_archived', 'Edit (disabled in archived view)')),
			archive: escapeHtml(t('actions.archive', 'Archive')),
			unarchive: escapeHtml(t('actions.unarchive', 'Unarchive')),
			deleteAction: escapeHtml(t('actions.delete', 'Delete')),
			unarchiveWarranty: t('warranties.unarchive_warranty', 'Unarchive warranty'),
			archiveWarranty: t('warranties.archive_warranty', 'Archive warranty'),
			unvoidWarranty: t('warranties.unvoid_warranty', 'Unvoid warranty'),
			voidWarranty: t('warranties.void_warranty', 'Void warranty'),
			duplicateWarranty: t('warranties.duplicate_warranty', 'Duplicate warranty'),
			deleteWarranty: t('warranties.delete', 'Delete Warranty'),
			moreActions: t('warranties.more_actions', 'More actions'),
			clickFullImage: escapeHtml(t('warranties.click_to_view_full_image', 'Click to view full size image')),
			age: t('warranties.age', 'Age'),
			warranty: t('warranties.warranty', 'Warranty'),
			warrantyEnds: t('warranties.warranty_ends', 'Warranty Ends'),
			modelNumber: t('warranties.model_number', 'Model Number'),
			vendor: t('warranties.vendor', 'Vendor'),
			type: t('warranties.type', 'Type'),
			yearOne: t('warranties.year', 'year', { count: 1 }),
			yearMany: t('warranties.year', 'years', { count: 2 }),
			monthOne: t('warranties.month', 'month', { count: 1 }),
			monthMany: t('warranties.month', 'months', { count: 2 }),
			dayOne: t('warranties.day', 'day', { count: 1 }),
			dayMany: t('warranties.day', 'days', { count: 2 }),
		},
	};
}

function buildWarrantyDurationText(warranty, labels) {
	if (warranty.is_lifetime) {
		return labels.lifetime;
	}
	let years = warranty.display_duration_years ?? warranty.warranty_duration_years ?? 0;
	let months = warranty.display_duration_months ?? warranty.warranty_duration_months ?? 0;
	let days = warranty.display_duration_days ?? warranty.warranty_duration_days ?? 0;

	if (years === 0 && months === 0 && days === 0 && warranty.expiration_date && warranty.purchase_date) {
		const calculated = calculateDurationFromDates(warranty.purchase_date, warranty.expiration_date);
		if (calculated) {
			years = calculated.years || 0;
			months = calculated.months || 0;
			days = calculated.days || 0;
		}
	}
	const parts = [];
	if (years > 0) parts.push(`${years} ${years === 1 ? labels.yearOne : labels.yearMany}`);
	if (months > 0) parts.push(`${months} ${months === 1 ? labels.monthOne : labels.monthMany}`);
	if (days > 0) parts.push(`${days} ${days === 1 ? labels.dayOne : labels.dayMany}`);
	return parts.length ? parts.join(', ') : labels.na;
}

function buildTagsHtml(tags) {
	if (!tags || !tags.length) return '';
	let inner = '';
	for (let i = 0; i < tags.length; i += 1) {
		const tag = tags[i];
		inner += `<span class="tag" style="background-color: ${escapeHtml(tag.color)}; color: ${getContrastColor(tag.color)}">${escapeHtml(tag.name)}</span>`;
	}
	return `<div class="tags-row">${inner}</div>`;
}

let _currentNotesLabel = 'Notes';

function buildNotesLink(warranty) {
	const entryCount = Number(warranty.note_entry_count) || 0;
	const countSuffix = entryCount > 0 ? ` (${entryCount})` : '';
	return `<a href="#" class="notes-link" data-id="${warranty.id}" title="${_currentNotesLabel}"><i class='fas fa-sticky-note'></i> ${_currentNotesLabel}${countSuffix}</a>`;
}

function generateDocumentLinkFast(warranty, docType, ctx) {
	let localPath;
	let paperlessId;
	let url;
	let icon;
	let label;
	let className;

	if (docType === 'invoice') {
		localPath = warranty.invoice_path;
		paperlessId = warranty.paperless_invoice_id;
		url = warranty.invoice_url;
		icon = 'fas fa-file-invoice';
		label = ctx.labels.invoice;
		className = 'invoice-link';
	} else if (docType === 'manual') {
		localPath = warranty.manual_path;
		paperlessId = warranty.paperless_manual_id;
		url = warranty.manual_url;
		icon = 'fas fa-book';
		label = ctx.labels.manual;
		className = 'manual-link';
	} else if (docType === 'other') {
		const isOwner = warranty.user_id !== undefined && warranty.user_id !== null &&
			ctx.currentUserId !== null &&
			Number(warranty.user_id) === Number(ctx.currentUserId);
		if (!ctx.isAdmin && !isOwner) return '';
		localPath = warranty.other_document_path;
		paperlessId = warranty.paperless_other_id;
		url = warranty.other_document_url;
		icon = 'fas fa-file-alt';
		label = ctx.labels.files;
		className = 'other-document-link';
	} else {
		return '';
	}

	const hasLocal = Boolean(localPath && localPath !== 'null');
	const hasPaperless = Boolean(paperlessId && paperlessId !== null);
	const hasUrl = Boolean(url && url.trim() !== '');
	if (!hasLocal && !hasPaperless && !hasUrl) return '';

	let linksHtml = '';
	if (hasLocal) {
		linksHtml += `<a href="#" onclick="openSecureFile('${localPath}'); return false;" class="${className}"><i class="${icon}"></i> ${label}</a>`;
	} else if (hasPaperless) {
		const context = JSON.stringify({ user_id: warranty.user_id, id: warranty.id }).replace(/"/g, '&quot;');
		linksHtml += `<a href="#" onclick="openPaperlessDocument(${paperlessId}, JSON.parse('${context}')); return false;" class="${className}"><i class="${icon}"></i> ${label}<i class="fas fa-cloud" style="color: #4dabf7; margin-left: 4px; font-size: 0.8em;" title="${ctx.labels.storedInPaperless}"></i></a>`;
	}

	if (hasUrl) {
		const config = { url };
		if (linksHtml) linksHtml += ' ';
		linksHtml += `<a href="${escapeHtml(sanitizeUrl(config.url))}" target="_blank" rel="noopener noreferrer" class="document-url-link ${className}"><i class="fas fa-link"></i> ${label} ${ctx.labels.link}</a>`;
	}
	return linksHtml;
}

function buildDocumentLinks(warranty, notesLinkHtml, ctx) {
	const links = [];
	if (warranty.product_url) {
		links.push(`<a href="${escapeHtml(sanitizeUrl(warranty.product_url))}" class="product-link" target="_blank" rel="noopener noreferrer"><i class="fas fa-globe"></i> ${ctx.labels.productWebsite}</a>`);
	}
	const invoiceLink = generateDocumentLinkFast(warranty, 'invoice', ctx);
	const manualLink = generateDocumentLinkFast(warranty, 'manual', ctx);
	const otherLink = generateDocumentLinkFast(warranty, 'other', ctx);
	if (invoiceLink) links.push(invoiceLink);
	if (manualLink) links.push(manualLink);
	if (otherLink) links.push(otherLink);
	if (notesLinkHtml) links.push(notesLinkHtml);
	if (!links.length) return '';
	return `<div class="document-links-row"><div class="document-links-inner-container">${links.join('')}</div></div>`;
}

function getPriceHtml(warranty, ctx) {
	if (!warranty.purchase_price) return '';
	const formatted = formatCurrencyHTML(warranty.purchase_price, ctx.currencySymbol, ctx.currencyPosition);
	return `<div><i class="fas fa-coins"></i> ${ctx.labels.price}: <span>${formatted}</span></div>`;
}

function buildSerialNumberHtml(serialNumbers, labels) {
	if (!serialNumbers.length) return '';
	const first = serialNumbers[0];
	let extra = '';
	if (serialNumbers.length > 1) {
		let items = '';
		for (let i = 1; i < serialNumbers.length; i += 1) {
			items += `<li>${escapeHtml(serialNumbers[i])}</li>`;
		}
		extra = `<div style="margin-left: 28px;"><ul style="margin-top: 5px;">${items}</ul></div>`;
	}
	return `<div><i class="fas fa-barcode"></i> ${labels.serialNumber}: <span>${escapeHtml(first)}</span></div>${extra}`;
}

function buildUserInfo(warranty, ctx) {
	if (!ctx.isGlobalView || !warranty.user_display_name) return '';
	return `<div><strong>${ctx.labels.owner}:</strong> <span>${escapeHtml(warranty.user_display_name)}</span></div>`;
}

function resolveCanEdit(warranty, ctx) {
	if (typeof warranty.permissions?.canEdit === 'boolean') {
		return warranty.permissions.canEdit;
	}
	if (!ctx.hasUser) return false;
	if (ctx.isAdmin) return true;
	if (warranty.user_id !== undefined && warranty.user_id !== null && ctx.currentUserId !== null) {
		return Number(warranty.user_id) === Number(ctx.currentUserId);
	}
	return false;
}

function buildClaimsMeta(warranty, labels) {
	if (warranty.claim_status_summary === 'OPEN') {
		return { className: 'action-btn claims-link claims-open', title: labels.claimsOpenTitle };
	}
	if (warranty.claim_status_summary === 'FINISHED') {
		return { className: 'action-btn claims-link claims-finished', title: labels.claimsFinishedTitle };
	}
	return { className: 'action-btn claims-link', title: labels.claimsTitle };
}

function buildGridOverflowMenu(warranty, ctx) {
	const archived = ctx.isArchivedView || warranty.is_archived;
	const L = ctx.labels;
	const id = warranty.id;
	let items = '';
	if (archived) {
		items += `<button class="overflow-item unarchive-btn" data-id="${id}"><i class="fas fa-box-open"></i><span>${L.unarchiveWarranty}</span></button>`;
	} else {
		items += `<button class="overflow-item archive-btn" data-id="${id}"><i class="fas fa-archive"></i><span>${L.archiveWarranty}</span></button>`;
		items += warranty.is_voided
			? `<button class="overflow-item unvoid-btn" data-id="${id}"><i class="fas fa-undo"></i><span>${L.unvoidWarranty}</span></button>`
			: `<button class="overflow-item void-btn" data-id="${id}"><i class="fas fa-ban"></i><span>${L.voidWarranty}</span></button>`;
	}
	items += `<button class="overflow-item duplicate-btn" data-id="${id}"><i class="fas fa-copy"></i><span>${L.duplicateWarranty}</span></button>`;
	items += `<button class="overflow-item delete-btn" data-id="${id}"><i class="fas fa-trash"></i><span>${L.deleteWarranty}</span></button>`;
	return `<div class="card-overflow"><button class="action-btn overflow-btn" title="${L.moreActions}" data-id="${id}" aria-haspopup="true" aria-expanded="false"><i class="fas fa-ellipsis-v"></i></button><div class="overflow-menu" role="menu" hidden>${items}</div></div>`;
}

function buildActionButtons(warranty, canEdit, claimsMeta, ctx) {
	const L = ctx.labels;
	const id = warranty.id;
	if (!canEdit) {
		return `<button class="${claimsMeta.className}" title="${claimsMeta.title}" data-id="${id}"><i class="fas fa-clipboard-list"></i></button><span class="action-btn-placeholder" title="${L.viewOnly}"><i class="fas fa-eye" style="color: #666;"></i></span>`;
	}
	const archived = ctx.isArchivedView || warranty.is_archived;
	if (ctx.view === 'grid') {
		const editBtn = archived
			? ''
			: `<button class="action-btn edit-btn" title="${L.edit}" data-id="${id}"><i class="fas fa-edit"></i></button>`;
		return `<button class="${claimsMeta.className}" title="${claimsMeta.title}" data-id="${id}"><i class="fas fa-clipboard-list"></i></button>${editBtn}${buildGridOverflowMenu(warranty, ctx)}`;
	}
	const middleBtns = archived
		? `<button class="action-btn unarchive-btn" title="${L.unarchive}" data-id="${id}"><i class="fas fa-box-open"></i></button><button class="action-btn edit-btn" title="${L.editDisabledArchived}" data-id="${id}" disabled><i class="fas fa-edit"></i></button>`
		: `<button class="action-btn edit-btn" title="${L.edit}" data-id="${id}"><i class="fas fa-edit"></i></button><button class="action-btn archive-btn" title="${L.archive}" data-id="${id}"><i class="fas fa-archive"></i></button>${
			warranty.is_voided
				? `<button class="action-btn unvoid-btn" title="${L.unvoidWarranty}" data-id="${id}"><i class="fas fa-undo"></i></button>`
				: `<button class="action-btn void-btn" title="${L.voidWarranty}" data-id="${id}"><i class="fas fa-ban"></i></button>`
		}`;
	return `<button class="${claimsMeta.className}" title="${claimsMeta.title}" data-id="${id}"><i class="fas fa-clipboard-list"></i></button>${middleBtns}<button class="action-btn duplicate-btn" title="${L.duplicateWarranty}" data-id="${id}"><i class="fas fa-copy"></i></button><button class="action-btn delete-btn" title="${L.deleteAction}" data-id="${id}"><i class="fas fa-trash"></i></button>`;
}

function cardClassName(warranty, view, statusClass) {
	const isArchived = warranty.is_archived || warranty.viewFlags?.isArchivedView;
	if (isArchived) return 'warranty-card archived';
	if (warranty.is_voided) return 'warranty-card voided';
	const modifier = statusClass === 'expired'
		? 'expired'
		: (statusClass === 'expiring' ? 'expiring-soon' : 'active');
	if (view === 'table') return `warranty-card ${modifier} status-${statusClass}`;
	return `warranty-card ${modifier}`;
}

function buildPhotoHtml(warranty, ctx) {
	const config = PHOTO_CONFIG[ctx.view];
	if (!config || !warranty.product_photo_path || warranty.product_photo_path === 'null') return '';
	const sanitizedPath = warranty.product_photo_path.replace('uploads/', '');
	return `<div class="product-photo-thumbnail"><a href="#" onclick="openSecureFile('${warranty.product_photo_path}'); return false;" title="${ctx.labels.clickFullImage}"><img data-secure-src="/api/secure-file/${sanitizedPath}" alt="Product Photo" decoding="async" style="width: ${config.size}px; height: ${config.size}px; object-fit: cover; border-radius: ${config.radius}px; border: ${config.border}; cursor: pointer;" onerror="this.style.display='none'" class="secure-image"></a></div>`;
}

function buildExpiryHistoryBadge(warranty) {
	const count = Number(warranty && warranty.expiry_change_count) || 0;
	if (count <= 0) return '';
	const tooltip = escapeHtml(t(
		'warranties.expiry_history_tooltip',
		'Expiry changed {{count}} time(s) — click to view history',
		{ count },
	));
	return ` <button type="button" class="expiry-history-badge" data-id="${warranty.id}" title="${tooltip}" aria-label="${tooltip}"><i class="fas fa-history" aria-hidden="true"></i><span>${count}</span></button>`;
}

function buildCardElement(warranty, ctx) {
	const L = ctx.labels;
	const statusText = (ctx.isArchivedView || warranty.is_archived)
		? L.archived
		: warranty.is_voided
			? L.voidStatus
			: warranty.statusText || L.unknownStatus;
	const statusClass = (ctx.isArchivedView || warranty.is_archived)
		? 'archived'
		: warranty.is_voided
			? 'void'
			: (warranty.status || 'unknown');
	_currentNotesLabel = L.notes;
	const notesLinkHtml = buildNotesLink(warranty);
	const documentLinks = buildDocumentLinks(warranty, notesLinkHtml, ctx);
	const tagsHtml = buildTagsHtml(warranty.tags);
	const priceHtml = getPriceHtml(warranty, ctx);
	const serialNumbers = Array.isArray(warranty.serial_numbers)
		? warranty.serial_numbers.filter((sn) => sn && typeof sn === 'string' && sn.trim() !== '')
		: [];
	const serialsHtml = serialNumbers.length ? buildSerialNumberHtml(serialNumbers, L) : '';
	const productAge = calculateProductAge(warranty.purchase_date);
	const expirationDateValue = warranty.expiration_date || warranty.expirationDate || null;
	const expirationDateText = warranty.is_lifetime
		? L.lifetime
		: (expirationDateValue ? formatDate(expirationDateValue) : L.na);
	const userInfoHtml = buildUserInfo(warranty, ctx);
	const canEdit = resolveCanEdit(warranty, ctx);
	const claimsMeta = buildClaimsMeta(warranty, L);
	const actionButtons = buildActionButtons(warranty, canEdit, claimsMeta, ctx);
	const photoHtml = buildPhotoHtml(warranty, ctx);
	const warrantyDurationText = buildWarrantyDurationText(warranty, L);
	const expiryHistoryBadge = buildExpiryHistoryBadge(warranty);
	const safeName = escapeHtml(warranty.product_name || 'Unnamed Product');

	let infoHtml = userInfoHtml;
	infoHtml += `<div><i class="fas fa-calendar"></i> ${L.age}: <span>${productAge}</span></div>`;
	infoHtml += `<div><i class="fas fa-file-alt"></i> ${L.warranty}: <span>${warrantyDurationText}</span></div>`;
	infoHtml += `<div class="warranty-ends-row"><i class="fas fa-wrench"></i> ${L.warrantyEnds}: <span>${expirationDateText}</span>${expiryHistoryBadge}</div>`;
	if (priceHtml) infoHtml += priceHtml;
	if (serialsHtml) infoHtml += serialsHtml;
	if (warranty.model_number) infoHtml += `<div><i class="fas fa-tag"></i> ${L.modelNumber}: <span>${escapeHtml(warranty.model_number)}</span></div>`;
	if (warranty.vendor) infoHtml += `<div><i class="fas fa-store"></i> ${L.vendor}: <span>${escapeHtml(warranty.vendor)}</span></div>`;
	if (warranty.warranty_type) infoHtml += `<div><i class="fas fa-shield-alt"></i> ${L.type}: <span>${escapeHtml(warranty.warranty_type)}</span></div>`;

	const statusRow = `<div class="warranty-status-row status-${statusClass}"><span>${statusText}</span></div>`;
	const base = `<div class="product-name-header"><h3 class="warranty-title" title="${safeName}">${safeName}</h3><div class="warranty-actions">${actionButtons}</div></div><div class="warranty-content">${photoHtml}<div class="warranty-info">${infoHtml}</div></div>`;

	const card = document.createElement('div');
	card.className = cardClassName(warranty, ctx.view, statusClass);
	card.dataset.id = warranty.id;
	card.innerHTML = ctx.view === 'table'
		? `${base}${statusRow}${documentLinks}${tagsHtml}`
		: `${base}${documentLinks}${tagsHtml}${statusRow}`;
	return card;
}

function disconnectChunkObserver() {
	if (activeChunkObserver) {
		activeChunkObserver.disconnect();
		activeChunkObserver = null;
	}
}

export function renderWarrantiesList(warranties, options = {}) {
	const elements = getElements();
	if (!elements.list) return;

	renderGeneration += 1;
	const myGeneration = renderGeneration;
	disconnectChunkObserver();

	const normalized = normalizeWarranties(warranties);
	if (!normalized.length) {
		const message = options.emptyMessage || (options.meta?.isArchivedView
			? t('messages.no_archived_warranties', 'No archived warranties.')
			: t('messages.no_warranties_found_add_first', 'No warranties yet. Add your first warranty to get started.'));
		renderEmptyState(elements.list, message);
		return;
	}

	const filters = getFilters();
	const currentView = options.meta?.currentView || getCurrentView() || 'grid';
	const isArchivedView = options.meta?.isArchivedView ?? filters.status === 'archived';
	const isGlobalView = getIsGlobalView();
	const sorted = sortWarranties(normalized, filters);
	const ctx = buildRenderContext(currentView, isArchivedView, isGlobalView);

	updateViewUI(currentView, isArchivedView, elements);

	const listEl = elements.list;
	const canChunk = typeof IntersectionObserver !== 'undefined' && sorted.length > RENDER_CHUNK_SIZE;
	const initialCount = canChunk ? RENDER_CHUNK_SIZE : sorted.length;

	const fragment = document.createDocumentFragment();
	for (let i = 0; i < initialCount; i += 1) {
		fragment.appendChild(buildCardElement(sorted[i], ctx));
	}

	listEl.innerHTML = '';
	listEl.appendChild(fragment);
	// CSS Grid natively equalizes row heights via align-items: stretch,
	// so no synchronous getBoundingClientRect() layout loop is needed.
	loadSecureImages(listEl);

	if (canChunk) {
		let nextIndex = initialCount;
		const sentinel = document.createElement('div');
		sentinel.className = 'warranty-scroll-sentinel';
		sentinel.style.cssText = 'grid-column: 1 / -1; height: 1px; pointer-events: none;';
		listEl.appendChild(sentinel);

		const appendNextChunk = () => {
			if (myGeneration !== renderGeneration) return;
			const end = Math.min(nextIndex + RENDER_CHUNK_SIZE, sorted.length);
			const chunkFrag = document.createDocumentFragment();
			for (let i = nextIndex; i < end; i += 1) {
				chunkFrag.appendChild(buildCardElement(sorted[i], ctx));
			}
			nextIndex = end;
			listEl.insertBefore(chunkFrag, sentinel);
			loadSecureImages(listEl);
			if (nextIndex >= sorted.length) {
				disconnectChunkObserver();
				if (sentinel.parentNode) sentinel.parentNode.removeChild(sentinel);
			}
		};

		activeChunkObserver = new IntersectionObserver(
			(entries) => {
				if (myGeneration !== renderGeneration) {
					disconnectChunkObserver();
					return;
				}
				if (entries.some((e) => e.isIntersecting)) {
					appendNextChunk();
				}
			},
			{ rootMargin: '800px 0px' },
		);
		activeChunkObserver.observe(sentinel);
	}
}

if (typeof window !== 'undefined') {
	window.components = window.components || {};
	window.components.warrantyRenderer = { renderWarrantiesList };
}

