import { getCurrentView, getFilters, getIsGlobalView } from '../store.js';
import { escapeHtml, renderEmptyState } from './ui.js';
import authService from '../services/authService.js';
import { formatDate, calculateProductAge, calculateDurationFromDates } from '../lib/dates.js';
import { getCurrencySymbol, getCurrencyPosition, formatCurrencyHTML } from '../lib/currency.js';
import { loadSecureImages } from './paperless.js';

const PHOTO_CONFIG = {
  grid: { size: 80, radius: 8, border: '2px solid var(--border-color)' },
  list: { size: 96, radius: 6, border: '2px solid var(--border-color)' },
  table: { size: 55, radius: 4, border: '1px solid var(--border-color)' },
};

const t = (key, fallback, options) => {
  try { return window.i18next?.t ? window.i18next.t(key, options) : fallback; }
  catch { return fallback; }
};

const COLLATOR = typeof Intl !== 'undefined' && Intl.Collator ? new Intl.Collator(undefined, { sensitivity: 'base' }) : null;
const compareText = (a, b) => (COLLATOR ? COLLATOR.compare(a, b) : a.localeCompare(b));
const RENDER_CHUNK_SIZE = 48;
let activeChunkObserver = null;
let renderGeneration = 0;

// Block javascript:/data:/vbscript: URLs, including ASCII control-char obfuscation.
const sanitizeUrl = (url) => {
  const s = String(url || '').trim();
  return /^(javascript|data|vbscript):/i.test(s.replace(/[\u0000-\u0020\u007f]+/g, '')) ? '#' : s;
};

const contrastColorCache = new Map();
function getContrastColor(hexColor) {
  if (!hexColor) return '#ffffff';
  const cached = contrastColorCache.get(hexColor);
  if (cached) return cached;
  const bigint = parseInt(hexColor.replace('#', ''), 16);
  if (Number.isNaN(bigint)) return '#ffffff';
  const lum = (0.299 * ((bigint >> 16) & 255) + 0.587 * ((bigint >> 8) & 255) + 0.114 * (bigint & 255)) / 255;
  const result = lum > 0.5 ? '#000000' : '#ffffff';
  contrastColorCache.set(hexColor, result);
  return result;
}

const getExpirationTs = (w) => (typeof w._expTs === 'number' ? w._expTs : w.is_lifetime ? Infinity : w.expiration_date ? new Date(w.expiration_date).getTime() : 0);
const getPurchaseTs = (w) => (typeof w._purchaseTs === 'number' ? w._purchaseTs : w.purchase_date ? new Date(w.purchase_date).getTime() : 0);

function sortWarranties(warranties, filters) {
  const todayTs = Date.now();
  const fieldCmp = (key, cachedKey) => (a, b) => compareText(a[cachedKey] ?? (a[key] || '').toLowerCase(), b[cachedKey] ?? (b[key] || '').toLowerCase());
  switch (filters.sortBy) {
    case 'name': return warranties.sort(fieldCmp('product_name', '_productNameLower'));
    case 'purchase': return warranties.sort((a, b) => getPurchaseTs(b) - getPurchaseTs(a));
    case 'age': return warranties.sort((a, b) => {
      const tsA = getPurchaseTs(a), tsB = getPurchaseTs(b);
      return (tsB && tsB <= todayTs ? todayTs - tsB : 0) - (tsA && tsA <= todayTs ? todayTs - tsA : 0);
    });
    case 'vendor': return warranties.sort(fieldCmp('vendor', '_vendorLower'));
    case 'warranty_type': return warranties.sort(fieldCmp('warranty_type', '_warrantyTypeLower'));
    default: return warranties.sort((a, b) => {
      const tsA = getExpirationTs(a), tsB = getExpirationTs(b);
      const expA = tsA < todayTs, expB = tsB < todayTs;
      return expA !== expB ? (expA ? 1 : -1) : tsA - tsB;
    });
  }
}

function buildRenderContext(view, isArchivedView, isGlobalView) {
  const user = authService.getCurrentUser?.() || null;
  const claimsLabel = t('claims.claims', 'Claims');
  return {
    view, isArchivedView, isGlobalView,
    currentUserId: user?.id ?? null,
    isAdmin: Boolean(user?.is_admin),
    hasUser: Boolean(user),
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
      export: escapeHtml(t('actions.export', 'Export')),
      exportPdf: escapeHtml(t('actions.export_pdf', 'Export PDF')),
      exportExcel: escapeHtml(t('actions.export_excel', 'Export Excel')),
      exportCsv: escapeHtml(t('actions.export_csv', 'Export CSV')),
      exportZip: escapeHtml(t('actions.export_zip', 'Export ZIP')),
      showQrCode: escapeHtml(t('actions.show_qr_code', 'Show QR code')),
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

function buildWarrantyDurationText(w, L) {
  if (w.is_lifetime) return L.lifetime;
  let years = w.display_duration_years ?? w.warranty_duration_years ?? 0;
  let months = w.display_duration_months ?? w.warranty_duration_months ?? 0;
  let days = w.display_duration_days ?? w.warranty_duration_days ?? 0;
  if (!years && !months && !days && w.expiration_date && w.purchase_date) {
    const calc = calculateDurationFromDates(w.purchase_date, w.expiration_date);
    if (calc) ({ years = 0, months = 0, days = 0 } = calc);
  }
  const parts = [];
  if (years > 0) parts.push(`${years} ${years === 1 ? L.yearOne : L.yearMany}`);
  if (months > 0) parts.push(`${months} ${months === 1 ? L.monthOne : L.monthMany}`);
  if (days > 0) parts.push(`${days} ${days === 1 ? L.dayOne : L.dayMany}`);
  return parts.length ? parts.join(', ') : L.na;
}

const buildTagsHtml = (tags) =>
  tags?.length
    ? `<div class="tags-row">${tags.map((tag) => `<span class="tag" style="background-color: ${escapeHtml(tag.color)}; color: ${getContrastColor(tag.color)}">${escapeHtml(tag.name)}</span>`).join('')}</div>`
    : '';

let _currentNotesLabel = 'Notes';

function buildNotesLink(warranty) {
  const entryCount = Number(warranty.note_entry_count) || 0;
  const countSuffix = entryCount > 0 ? ` (${entryCount})` : '';
  return `<a href="#" class="notes-link" data-id="${warranty.id}" title="${_currentNotesLabel}"><i class='fas fa-sticky-note'></i> ${_currentNotesLabel}${countSuffix}</a>`;
}

const DOC_LINK_SPEC = {
  invoice: { path: 'invoice_path', paperless: 'paperless_invoice_id', url: 'invoice_url', icon: 'fas fa-file-invoice', labelKey: 'invoice', cls: 'invoice-link' },
  manual: { path: 'manual_path', paperless: 'paperless_manual_id', url: 'manual_url', icon: 'fas fa-book', labelKey: 'manual', cls: 'manual-link' },
  other: { path: 'other_document_path', paperless: 'paperless_other_id', url: 'other_document_url', icon: 'fas fa-file-alt', labelKey: 'files', cls: 'other-document-link', ownerOnly: true },
};

function generateDocumentLinkFast(warranty, docType, ctx) {
  const spec = DOC_LINK_SPEC[docType];
  if (!spec) return '';
  if (spec.ownerOnly) {
    const isOwner = warranty.user_id != null && ctx.currentUserId !== null && Number(warranty.user_id) === Number(ctx.currentUserId);
    if (!ctx.isAdmin && !isOwner) return '';
  }
  const localPath = warranty[spec.path];
  const paperlessId = warranty[spec.paperless];
  const url = warranty[spec.url];
  const hasLocal = Boolean(localPath && localPath !== 'null');
  const hasPaperless = Boolean(paperlessId && paperlessId !== null);
  const hasUrl = Boolean(url && url.trim());
  if (!hasLocal && !hasPaperless && !hasUrl) return '';

  const label = ctx.labels[spec.labelKey];
  let html = '';
  if (hasLocal) {
    html += `<a href="#" onclick="openSecureFile('${localPath}'); return false;" class="${spec.cls}"><i class="${spec.icon}"></i> ${label}</a>`;
  } else if (hasPaperless) {
    const context = JSON.stringify({ user_id: warranty.user_id, id: warranty.id }).replace(/"/g, '&quot;');
    html += `<a href="#" onclick="openPaperlessDocument(${paperlessId}, JSON.parse('${context}')); return false;" class="${spec.cls}"><i class="${spec.icon}"></i> ${label}<i class="fas fa-cloud" style="color: #4dabf7; margin-left: 4px; font-size: 0.8em;" title="${ctx.labels.storedInPaperless}"></i></a>`;
  }
  if (hasUrl) {
    const config = { url };
    if (html) html += ' ';
    html += `<a href="${escapeHtml(sanitizeUrl(config.url))}" target="_blank" rel="noopener noreferrer" class="document-url-link ${spec.cls}"><i class="fas fa-link"></i> ${label} ${ctx.labels.link}</a>`;
  }
  return html;
}

function buildDocumentLinks(w, notesLinkHtml, ctx) {
  const links = [];
  if (w.product_url) {
    links.push(`<a href="${escapeHtml(sanitizeUrl(w.product_url))}" class="product-link" target="_blank" rel="noopener noreferrer"><i class="fas fa-globe"></i> ${ctx.labels.productWebsite}</a>`);
  }
  for (const type of ['invoice', 'manual', 'other']) {
    const html = generateDocumentLinkFast(w, type, ctx);
    if (html) links.push(html);
  }
  if (notesLinkHtml) links.push(notesLinkHtml);
  return links.length ? `<div class="document-links-row"><div class="document-links-inner-container">${links.join('')}</div></div>` : '';
}

function buildSerialNumberHtml(serials, L) {
  if (!serials.length) return '';
  const extra = serials.length > 1
    ? `<div class="serial-number-extra" style="margin-left: 28px;"><ul style="margin-top: 5px;">${serials.slice(1).map((sn) => `<li>${escapeHtml(sn)}</li>`).join('')}</ul></div>`
    : '';
  return `<div><i class="fas fa-barcode"></i> ${L.serialNumber}: <span>${escapeHtml(serials[0])}</span></div>${extra}`;
}

function resolveCanEdit(w, ctx) {
  if (typeof w.permissions?.canEdit === 'boolean') return w.permissions.canEdit;
  if (!ctx.hasUser) return false;
  return ctx.isAdmin || (w.user_id != null && ctx.currentUserId !== null && Number(w.user_id) === Number(ctx.currentUserId));
}

function buildExportItems(w, L) {
  const id = w.id;
  return `<button class="overflow-item export-toggle-btn" data-id="${id}" aria-expanded="false"><i class="fas fa-download"></i><span>${L.export}</span><i class="fas fa-chevron-down export-chevron"></i></button>`
    + `<div class="overflow-submenu" hidden>`
    + `<button class="overflow-item export-pdf-btn" data-id="${id}"><i class="fas fa-file-pdf"></i><span>${L.exportPdf}</span></button>`
    + `<button class="overflow-item export-xlsx-btn" data-id="${id}"><i class="fas fa-file-excel"></i><span>${L.exportExcel}</span></button>`
    + `<button class="overflow-item export-csv-btn" data-id="${id}"><i class="fas fa-file-csv"></i><span>${L.exportCsv}</span></button>`
    + `<button class="overflow-item export-zip-btn" data-id="${id}"><i class="fas fa-file-archive"></i><span>${L.exportZip}</span></button>`
    + `</div>`
    + `<button class="overflow-item qr-code-btn" data-id="${id}"><i class="fas fa-qrcode"></i><span>${L.showQrCode}</span></button>`;
}

function buildActionButtons(w, canEdit, ctx) {
  const L = ctx.labels;
  const id = w.id;
  const claimsCls = w.claim_status_summary === 'OPEN' ? 'action-btn claims-link claims-open' : w.claim_status_summary === 'FINISHED' ? 'action-btn claims-link claims-finished' : 'action-btn claims-link';
  const claimsTitle = w.claim_status_summary === 'OPEN' ? L.claimsOpenTitle : w.claim_status_summary === 'FINISHED' ? L.claimsFinishedTitle : L.claimsTitle;
  const claimsBtn = `<button class="${claimsCls}" title="${claimsTitle}" data-id="${id}"><i class="fas fa-clipboard-list"></i></button>`;

  if (!canEdit) {
    return `<span class="action-btn-placeholder" title="${L.viewOnly}"><i class="fas fa-eye" style="color: #666;"></i></span><div class="card-overflow"><button class="action-btn overflow-btn" title="${L.moreActions}" data-id="${id}" aria-haspopup="true" aria-expanded="false"><i class="fas fa-ellipsis-v"></i></button><div class="overflow-menu" role="menu" hidden>${buildExportItems(w, L)}</div></div>`;
  }
  const archived = ctx.isArchivedView || w.is_archived;
  if (ctx.view === 'grid') {
    const editBtn = archived ? '' : `<button class="action-btn edit-btn" title="${L.edit}" data-id="${id}"><i class="fas fa-edit"></i></button>`;
    const items = (archived
      ? `<button class="overflow-item unarchive-btn" data-id="${id}"><i class="fas fa-box-open"></i><span>${L.unarchiveWarranty}</span></button>`
      : `<button class="overflow-item archive-btn" data-id="${id}"><i class="fas fa-archive"></i><span>${L.archiveWarranty}</span></button>`
        + (w.is_voided
          ? `<button class="overflow-item unvoid-btn" data-id="${id}"><i class="fas fa-undo"></i><span>${L.unvoidWarranty}</span></button>`
          : `<button class="overflow-item void-btn" data-id="${id}"><i class="fas fa-ban"></i><span>${L.voidWarranty}</span></button>`))
      + `<button class="overflow-item duplicate-btn" data-id="${id}"><i class="fas fa-copy"></i><span>${L.duplicateWarranty}</span></button>`
      + buildExportItems(w, L)
      + `<button class="overflow-item delete-btn" data-id="${id}"><i class="fas fa-trash"></i><span>${L.deleteWarranty}</span></button>`;
    return `${claimsBtn}${editBtn}<div class="card-overflow"><button class="action-btn overflow-btn" title="${L.moreActions}" data-id="${id}" aria-haspopup="true" aria-expanded="false"><i class="fas fa-ellipsis-v"></i></button><div class="overflow-menu" role="menu" hidden>${items}</div></div>`;
  }
  const middle = archived
    ? `<button class="action-btn unarchive-btn" title="${L.unarchive}" data-id="${id}"><i class="fas fa-box-open"></i></button><button class="action-btn edit-btn" title="${L.editDisabledArchived}" data-id="${id}" disabled><i class="fas fa-edit"></i></button>`
    : `<button class="action-btn edit-btn" title="${L.edit}" data-id="${id}"><i class="fas fa-edit"></i></button><button class="action-btn archive-btn" title="${L.archive}" data-id="${id}"><i class="fas fa-archive"></i></button>${
      w.is_voided
        ? `<button class="action-btn unvoid-btn" title="${L.unvoidWarranty}" data-id="${id}"><i class="fas fa-undo"></i></button>`
        : `<button class="action-btn void-btn" title="${L.voidWarranty}" data-id="${id}"><i class="fas fa-ban"></i></button>`}`;
  return `${claimsBtn}${middle}<button class="action-btn duplicate-btn" title="${L.duplicateWarranty}" data-id="${id}"><i class="fas fa-copy"></i></button><button class="action-btn delete-btn" title="${L.deleteAction}" data-id="${id}"><i class="fas fa-trash"></i></button><div class="card-overflow"><button class="action-btn overflow-btn" title="${L.moreActions}" data-id="${id}" aria-haspopup="true" aria-expanded="false"><i class="fas fa-ellipsis-v"></i></button><div class="overflow-menu" role="menu" hidden>${buildExportItems(w, L)}</div></div>`;
}

function cardClassName(warranty, view, statusClass) {
  if (warranty.is_archived || warranty.viewFlags?.isArchivedView) return 'warranty-card archived';
  if (warranty.is_voided) return 'warranty-card voided';
  const modifier = statusClass === 'expired' ? 'expired' : (statusClass === 'expiring' ? 'expiring-soon' : 'active');
  if (view === 'table') return `warranty-card ${modifier} status-${statusClass}`;
  return `warranty-card ${modifier}`;
}

function buildPhotoHtml(warranty, ctx) {
  const cfg = PHOTO_CONFIG[ctx.view];
  if (!cfg || !warranty.product_photo_path || warranty.product_photo_path === 'null') return '';
  const sanitized = warranty.product_photo_path.replace('uploads/', '');
  return `<div class="product-photo-thumbnail"><a href="#" onclick="openSecureFile('${warranty.product_photo_path}'); return false;" title="${ctx.labels.clickFullImage}"><img data-secure-src="/api/secure-file/${sanitized}" alt="Product Photo" decoding="async" style="width: ${cfg.size}px; height: ${cfg.size}px; object-fit: cover; border-radius: ${cfg.radius}px; border: ${cfg.border}; cursor: pointer;" onerror="this.style.display='none'" class="secure-image"></a></div>`;
}

function buildExpiryHistoryBadge(w) {
  const count = Number(w?.expiry_change_count) || 0;
  if (count <= 0) return '';
  const tip = escapeHtml(t('warranties.expiry_history_tooltip', 'Expiry changed {{count}} time(s) — click to view history', { count }));
  return ` <button type="button" class="expiry-history-badge" data-id="${w.id}" title="${tip}" aria-label="${tip}"><i class="fas fa-history" aria-hidden="true"></i><span>${count}</span></button>`;
}

function buildCardElement(w, ctx) {
  const L = ctx.labels;
  const archived = ctx.isArchivedView || w.is_archived;
  const statusText = archived ? L.archived : w.is_voided ? L.voidStatus : (w.statusText || L.unknownStatus);
  const statusClass = archived ? 'archived' : w.is_voided ? 'void' : (w.status || 'unknown');
  _currentNotesLabel = L.notes;

  const serials = Array.isArray(w.serial_numbers) ? w.serial_numbers.filter((sn) => typeof sn === 'string' && sn.trim()) : [];
  const expVal = w.expiration_date || w.expirationDate || null;
  const expText = w.is_lifetime ? L.lifetime : expVal ? formatDate(expVal) : L.na;
  const safeName = escapeHtml(w.product_name || 'Unnamed Product');

  const infoParts = [
    ctx.isGlobalView && w.user_display_name ? `<div><strong>${L.owner}:</strong> <span>${escapeHtml(w.user_display_name)}</span></div>` : '',
    `<div><i class="fas fa-calendar"></i> ${L.age}: <span>${calculateProductAge(w.purchase_date)}</span></div>`,
    `<div><i class="fas fa-file-alt"></i> ${L.warranty}: <span>${buildWarrantyDurationText(w, L)}</span></div>`,
    `<div class="warranty-ends-row"><i class="fas fa-wrench"></i> ${L.warrantyEnds}: <span>${expText}</span>${buildExpiryHistoryBadge(w)}</div>`,
    w.purchase_price ? `<div><i class="fas fa-coins"></i> ${L.price}: <span>${formatCurrencyHTML(w.purchase_price, ctx.currencySymbol, ctx.currencyPosition)}</span></div>` : '',
    buildSerialNumberHtml(serials, L),
    w.model_number ? `<div><i class="fas fa-tag"></i> ${L.modelNumber}: <span>${escapeHtml(w.model_number)}</span></div>` : '',
    w.vendor ? `<div><i class="fas fa-store"></i> ${L.vendor}: <span>${escapeHtml(w.vendor)}</span></div>` : '',
    w.warranty_type ? `<div><i class="fas fa-shield-alt"></i> ${L.type}: <span>${escapeHtml(w.warranty_type)}</span></div>` : '',
  ].join('');

  const documentLinks = buildDocumentLinks(w, buildNotesLink(w), ctx);
  const tagsHtml = buildTagsHtml(w.tags);
  const statusRow = `<div class="warranty-status-row status-${statusClass}"><span>${statusText}</span></div>`;
  const base = `<div class="product-name-header"><h3 class="warranty-title" title="${safeName}">${safeName}</h3><div class="warranty-actions">${buildActionButtons(w, resolveCanEdit(w, ctx), ctx)}</div></div><div class="warranty-content">${buildPhotoHtml(w, ctx)}<div class="warranty-info">${infoParts}</div></div>`;

  const card = document.createElement('div');
  card.className = cardClassName(w, ctx.view, statusClass);
  card.dataset.id = w.id;
  card.innerHTML = ctx.view === 'table' ? `${base}${statusRow}${documentLinks}${tagsHtml}` : `${base}${documentLinks}${tagsHtml}${statusRow}`;
  return card;
}

function disconnectChunkObserver() {
  activeChunkObserver?.disconnect();
  activeChunkObserver = null;
}

export function renderWarrantiesList(warranties, options = {}) {
  const listEl = document.getElementById('warrantiesList');
  if (!listEl) return;

  const myGeneration = ++renderGeneration;
  disconnectChunkObserver();

  const normalized = Array.isArray(warranties) ? warranties.slice() : [];
  if (!normalized.length) {
    const msg = options.emptyMessage || (options.meta?.isArchivedView
      ? t('messages.no_archived_warranties', 'No archived warranties.')
      : t('messages.no_warranties_found_add_first', 'No warranties yet. Add your first warranty to get started.'));
    renderEmptyState(listEl, msg);
    return;
  }

  const filters = getFilters();
  const currentView = options.meta?.currentView || getCurrentView() || 'grid';
  const isArchivedView = options.meta?.isArchivedView ?? filters.status === 'archived';
  const sorted = sortWarranties(normalized, filters);
  const ctx = buildRenderContext(currentView, isArchivedView, getIsGlobalView());

  document.querySelector('.table-view-header')?.classList.toggle('visible', currentView === 'table');
  for (const [view, id] of [['grid', 'gridViewBtn'], ['list', 'listViewBtn'], ['table', 'tableViewBtn']]) {
    document.getElementById(id)?.classList.toggle('active', view === currentView);
  }
  listEl.className = `warranties-list ${currentView}-view ${isArchivedView ? 'archived-view' : ''}`;

  const canChunk = typeof IntersectionObserver !== 'undefined' && sorted.length > RENDER_CHUNK_SIZE;
  const initialCount = canChunk ? RENDER_CHUNK_SIZE : sorted.length;
  const frag = document.createDocumentFragment();
  for (let i = 0; i < initialCount; i += 1) frag.appendChild(buildCardElement(sorted[i], ctx));
  listEl.innerHTML = '';
  listEl.appendChild(frag);
  loadSecureImages(listEl);

  if (canChunk) {
    let nextIndex = initialCount;
    const sentinel = document.createElement('div');
    sentinel.className = 'warranty-scroll-sentinel';
    sentinel.style.cssText = 'grid-column: 1 / -1; height: 1px; pointer-events: none;';
    listEl.appendChild(sentinel);

    activeChunkObserver = new IntersectionObserver((entries) => {
      if (myGeneration !== renderGeneration) return disconnectChunkObserver();
      if (!entries.some((e) => e.isIntersecting)) return;
      const end = Math.min(nextIndex + RENDER_CHUNK_SIZE, sorted.length);
      const chunk = document.createDocumentFragment();
      for (let i = nextIndex; i < end; i += 1) chunk.appendChild(buildCardElement(sorted[i], ctx));
      nextIndex = end;
      listEl.insertBefore(chunk, sentinel);
      loadSecureImages(listEl);
      if (nextIndex >= sorted.length) { disconnectChunkObserver(); sentinel.remove(); }
    }, { rootMargin: '800px 0px' });
    activeChunkObserver.observe(sentinel);
  }
}

if (typeof window !== 'undefined') {
  window.components = window.components || {};
  window.components.warrantyRenderer = { renderWarrantiesList };
}
