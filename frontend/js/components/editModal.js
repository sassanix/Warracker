// Edit modal helper components (DOM-based, no template interpolation for inputs)
import { updateWarranty } from '../services/apiService.js';
import { el, tr, showToast, showLoadingSpinner, hideLoadingSpinner, apiErrorMessage, resetModalScroll } from './ui.js';
import { autoLinkRecentDocuments, processEditPaperlessUploads, loadSecureImages, clearPaperlessSelection } from './paperless.js';
import { loadWarranties } from '../controllers/warrantyListController.js';
import { getCurrentWarrantyId, setCurrentWarrantyId, getEditSelectedTags, setEditSelectedTags } from '../store.js';
import { renderEditTagsList, renderEditSelectedTags, loadTags, openTagManagementModal } from './tagManager.js';
import { loadCurrencies, getCurrencyPosition, updatePriceInputCurrency, resolveFormCurrencySymbol } from '../lib/currency.js';
import { initEditExpiryTracking, getEditExpiryChangeReason } from './expiryHistory.js';
import { setupPhotoCapture } from '../lib/photoCapture.js';
import { ensureSharedModals } from './sharedModals.js';
import { syncOcrButtonAvailability, handleScanInvoiceFileForTarget, registerEditOcrSerialsHandler } from './addWarrantyForm.js';

const tx = (i18n, key, fallback, opts) => (i18n?.t ? i18n.t(key, opts ? { defaultValue: fallback, ...opts } : { defaultValue: fallback }) : fallback);

export function renderSerialNumbers(container, serialNumbers = [], i18n = window.i18next) {
  if (!container) return;
  container.textContent = '';

  const makeRow = (value = '', isFirst = false) => {
    const row = el('div', 'serial-number-input');
    const input = el('input', 'form-control');
    input.type = 'text';
    input.name = 'serial_numbers[]';
    input.placeholder = tx(i18n, 'warranties.enter_serial_number', 'Enter serial number');
    input.value = value;
    row.appendChild(input);

    const btn = el('button', isFirst ? 'btn btn-sm btn-primary add-serial-number' : 'btn btn-sm btn-danger remove-serial-number');
    btn.type = 'button';
    btn.append(
      el('i', isFirst ? 'fas fa-plus' : 'fas fa-minus'),
      document.createTextNode(' ' + (isFirst ? tx(i18n, 'warranties.add_serial_number', 'Add Serial Number') : tx(i18n, 'actions.delete', 'Delete'))),
    );
    if (!isFirst) btn.addEventListener('click', () => row.remove());
    row.appendChild(btn);
    return row;
  };

  const list = Array.isArray(serialNumbers) && serialNumbers.length ? serialNumbers : [''];
  list.forEach((sn, idx) => container.appendChild(makeRow(sn || '', idx === 0)));
}

function createCloudIcon() {
  const cloud = el('i', 'fas fa-cloud');
  cloud.style.cssText = 'color:#4dabf7;margin-left:4px;font-size:0.8em';
  cloud.title = 'Stored in Paperless-ngx';
  return cloud;
}

function renderCurrentDocument(element, deleteBtn, warranty, cfg, i18n = window.i18next) {
  if (!element) return;
  element.textContent = '';
  const localPath = warranty[cfg.pathKey];
  const paperlessId = warranty[cfg.paperlessKey];
  const hasLocal = Boolean(localPath && localPath !== 'null');
  const hasPaperless = Boolean(paperlessId && paperlessId !== null);

  if (!hasLocal && !hasPaperless) {
    element.appendChild(el('span', null, tx(i18n, cfg.emptyKey, cfg.emptyFallback)));
    if (deleteBtn) deleteBtn.style.display = 'none';
    return;
  }

  const span = el('span', 'text-success');
  const label = document.createTextNode(`${tx(i18n, cfg.labelKey, cfg.labelFallback)}: `);
  const replaceText = `(${tx(i18n, cfg.replaceKey || 'warranties.upload_new_file_replace', cfg.replaceFallback || 'Upload a new file to replace')})`;
  const children = [el('i', 'fas fa-check-circle'), document.createTextNode(' '), label];

  if (hasLocal && cfg.isPhoto) {
    const img = el('img', 'secure-image');
    img.setAttribute('data-secure-src', `/api/secure-file/${localPath.replace('uploads/', '')}`);
    img.alt = 'Current Photo';
    img.style.cssText = 'max-width:100px;max-height:100px;object-fit:cover;border-radius:8px;margin-left:10px;border:2px solid var(--border-color)';
    img.onerror = () => { img.style.display = 'none'; };
    children.push(img, document.createElement('br'), el('small', null, replaceText));
  } else {
    const link = el('a', 'view-document-link', tx(i18n, 'actions.view', 'View'));
    link.href = '#';
    link.addEventListener('click', (e) => {
      e.preventDefault();
      if (hasLocal) window.openSecureFile?.(localPath);
      else window.openPaperlessDocument?.(paperlessId, { user_id: warranty.user_id, id: warranty.id });
    });
    children.push(link);
    if (!hasLocal) children.push(createCloudIcon());
    if (cfg.isPhoto) children.push(document.createElement('br'), el('small', null, replaceText));
    else children.push(el('span', null, ` ${replaceText}`));
  }

  span.append(...children);
  element.appendChild(span);
  if (deleteBtn) deleteBtn.style.display = '';
}

const DOC_CONFIGS = {
  invoice: { pathKey: 'invoice_path', paperlessKey: 'paperless_invoice_id', labelKey: 'warranties.current_invoice', labelFallback: 'Current invoice', emptyKey: 'warranties.no_invoice_uploaded', emptyFallback: 'No invoice uploaded' },
  manual: { pathKey: 'manual_path', paperlessKey: 'paperless_manual_id', labelKey: 'warranties.current_manual', labelFallback: 'Current manual', emptyKey: 'warranties.no_manual_uploaded', emptyFallback: 'No manual uploaded' },
  photo: { pathKey: 'product_photo_path', paperlessKey: 'paperless_photo_id', labelKey: 'warranties.current_photo', labelFallback: 'Current photo', emptyKey: 'warranties.no_photo_uploaded', emptyFallback: 'No photo uploaded', replaceKey: 'warranties.upload_new_photo_replace', replaceFallback: 'Upload a new photo to replace', isPhoto: true },
  other: { pathKey: 'other_document_path', paperlessKey: 'paperless_other_id', labelKey: 'warranties.current_other_document', labelFallback: 'Current files', emptyKey: 'warranties.no_other_document_uploaded', emptyFallback: 'No files uploaded' },
};

export const renderCurrentInvoice = (elNode, btn, w, i18n = window.i18next) => renderCurrentDocument(elNode, btn, w, DOC_CONFIGS.invoice, i18n);
export const renderCurrentManual = (elNode, btn, w, i18n = window.i18next) => renderCurrentDocument(elNode, btn, w, DOC_CONFIGS.manual, i18n);
export const renderCurrentPhoto = (elNode, btn, w, i18n = window.i18next) => renderCurrentDocument(elNode, btn, w, DOC_CONFIGS.photo, i18n);
export const renderCurrentOther = (elNode, btn, w, i18n = window.i18next) => renderCurrentDocument(elNode, btn, w, DOC_CONFIGS.other, i18n);

const editState = { initialized: false, modal: null, form: null, tabs: [], contents: [], tagSearch: null, tagList: null };
const $ = (id) => document.getElementById(id);
const setVal = (id, value) => { const n = $(id); if (n) n.value = value ?? ''; };

function bindOnce(node, event, handler) {
  if (!node || node[`_editBound_${event}`]) return;
  node.addEventListener(event, handler);
  node[`_editBound_${event}`] = true;
}

function ensureInitialized() {
  if (editState.initialized) return;
  ensureSharedModals();
  editState.modal = $('editModal');
  editState.form = $('editWarrantyForm');
  if (!editState.modal || !editState.form) return;

  editState.tabs = Array.from(editState.modal.querySelectorAll('.edit-tab-btn'));
  editState.contents = Array.from(editState.modal.querySelectorAll('.edit-tab-content'));
  editState.tabs.forEach((btn) => bindOnce(btn, 'click', () => activateTab(btn.dataset.tab)));

  editState.tagSearch = $('editTagSearch');
  editState.tagList = $('editTagsList');
  if (editState.tagSearch && !editState.tagSearch._editBound) {
    editState.tagSearch.addEventListener('focus', () => renderEditTagsList(editState.tagSearch.value));
    editState.tagSearch.addEventListener('input', () => renderEditTagsList(editState.tagSearch.value));
    document.addEventListener('click', (e) => {
      if (!editState.tagSearch.contains(e.target) && !editState.tagList?.contains(e.target)) {
        editState.tagList?.classList.remove('show');
      }
    });
    editState.tagSearch._editBound = true;
  }

  bindOnce($('editManageTagsBtn'), 'click', (e) => { e.preventDefault(); openTagManagementModal(); });
  bindFileInput('editProductPhoto', 'editProductPhotoFileName', 'editProductPhotoPreview', 'editProductPhotoImg');
  bindFileInput('editInvoice', 'editFileName');
  bindFileInput('editManual', 'editManualFileName');
  bindFileInput('editOtherDocument', 'editOtherDocumentFileName');
  bindOnce($('editIsLifetime'), 'change', applyLifetimeState);
  ['editDurationMethod', 'editExactDateMethod'].forEach((id) => bindOnce($(id), 'change', applyWarrantyMethodState));
  editState.modal.querySelectorAll('[data-dismiss="modal"], .close-btn').forEach((btn) =>
    bindOnce(btn, 'click', (e) => { e.preventDefault(); closeEditModal(); }),
  );
  bindOnce($('saveWarrantyBtn'), 'click', () => saveWarranty());

  const typeSelect = $('editWarrantyType');
  const customInput = $('editWarrantyTypeCustom');
  if (typeSelect && customInput) {
    bindOnce(typeSelect, 'change', () => {
      const isOther = typeSelect.value === 'other';
      customInput.style.display = isOther ? 'block' : 'none';
      if (isOther) customInput.focus();
      else customInput.value = '';
    });
  }
  setupPhotoCapture('editProductPhoto');
  registerEditOcrSerialsHandler((serials) => renderSerialNumbers($('editSerialNumbersContainer'), serials, window.i18next));
  bindOnce($('editCurrency'), 'change', syncEditCurrencySymbol);
  bindOnce($('editScanInvoiceBtn'), 'click', () => $('editScanInvoiceInput')?.click());
  bindOnce($('editScanInvoiceInput'), 'change', (e) => handleScanInvoiceFileForTarget(e, 'edit'));
  editState.initialized = true;
}

function syncEditCurrencySymbol() {
  updatePriceInputCurrency('editPriceInputWrapper', 'editCurrencySymbol', resolveFormCurrencySymbol($('editCurrency')), getCurrencyPosition());
}

function activateTab(tabId) {
  if (!tabId) return;
  editState.tabs.forEach((btn) => btn.classList.toggle('active', btn.dataset.tab === tabId));
  editState.contents.forEach((c) => c.classList.toggle('active', c.id === tabId));
  resetModalScroll(editState.modal);
}

function bindFileInput(inputId, labelId, previewWrapperId, previewImgId) {
  const input = $(inputId);
  bindOnce(input, 'change', () => {
    const file = input.files?.[0];
    const label = labelId ? $(labelId) : null;
    if (label) label.textContent = file ? file.name : '';
    const wrapper = previewWrapperId ? $(previewWrapperId) : null;
    const img = previewImgId ? $(previewImgId) : null;
    if (!wrapper || !img) return;
    if (file?.type.startsWith('image/')) {
      const reader = new FileReader();
      reader.onload = (e) => { img.src = e.target.result; wrapper.style.display = 'block'; };
      reader.readAsDataURL(file);
    } else {
      wrapper.style.display = 'none';
    }
  });
}

function applyLifetimeState() {
  const checked = $('editIsLifetime')?.checked;
  if ($('editIsLifetime') == null) return;
  if (checked) {
    ['editWarrantyEntryMethod', 'editWarrantyDurationFields', 'editExactExpirationField'].forEach((id) => {
      const n = $(id);
      if (n) n.style.display = 'none';
    });
  } else {
    const wrap = $('editWarrantyEntryMethod');
    if (wrap) wrap.style.display = 'block';
    applyWarrantyMethodState();
  }
}

function applyWarrantyMethodState() {
  const useDuration = Boolean($('editDurationMethod')?.checked);
  const dur = $('editWarrantyDurationFields');
  const exact = $('editExactExpirationField');
  if (dur) dur.style.display = useDuration ? 'block' : 'none';
  if (exact) exact.style.display = useDuration ? 'none' : 'block';
}

function setDeleteHandler(buttonId, targetElement, message) {
  const btn = $(buttonId);
  bindOnce(btn, 'click', (e) => {
    e.preventDefault();
    btn.dataset.delete = 'true';
    if (targetElement) {
      targetElement.textContent = '';
      targetElement.appendChild(el('span', 'text-danger', message));
    }
    btn.style.display = 'none';
  });
}

function resetFileInputs(ids) {
  ids.forEach((id) => setVal(id, ''));
  ['editProductPhotoFileName', 'editFileName', 'editManualFileName', 'editOtherDocumentFileName'].forEach((id) => {
    const n = $(id);
    if (n) n.textContent = '';
  });
  const preview = $('editProductPhotoPreview');
  if (preview) preview.style.display = 'none';
}

function setStorageSelection(name, isPaperless) {
  document.getElementsByName(name)?.forEach((r) => {
    r.checked = isPaperless ? r.value === 'paperless' : r.value === 'local';
  });
}

const normalizeSerials = (serials) =>
  Array.isArray(serials)
    ? serials.map((sn) => (sn && typeof sn === 'object' && sn.serial_number ? sn.serial_number : sn ? String(sn) : '')).filter((v) => v.trim())
    : [];

const formatDateInput = (value) => (value ? (value.includes('T') ? value.split('T')[0] : value) : '');

function isExactMethodByDuration(warranty) {
  return (warranty.warranty_duration_years || 0) === 0
    && (warranty.warranty_duration_months || 0) === 0
    && (warranty.warranty_duration_days || 0) === 0
    && warranty.expiration_date;
}

export async function openEditModal(warranty) {
  if (!warranty) return;
  ensureInitialized();
  await Promise.all([loadTags().catch(() => {}), loadCurrencies().catch(() => {})]);
  setCurrentWarrantyId(warranty.id);
  if (typeof window !== 'undefined') window.currentWarrantyId = warranty.id;
  fillWarrantyFields(warranty);
  populateDocuments(warranty);
  syncOcrButtonAvailability();
  activateTab('edit-product-info');
  editState.modal?.classList.add('active');
  resetModalScroll(editState.modal);
  setTimeout(() => loadSecureImages(), 100);
}

function fillWarrantyFields(warranty) {
  renderSerialNumbers($('editSerialNumbersContainer'), normalizeSerials(warranty.serial_numbers), window.i18next);
  setVal('editProductName', warranty.product_name || '');
  setVal('editProductUrl', warranty.product_url || '');
  setVal('editModelNumber', warranty.model_number || '');
  setVal('editVendor', warranty.vendor || '');
  setVal('editPurchasePrice', warranty.purchase_price || '');
  setVal('editCurrency', warranty.currency || '');
  syncEditCurrencySymbol();
  setVal('editPurchaseDate', formatDateInput(warranty.purchase_date));

  const lifetimeCb = $('editIsLifetime');
  if (lifetimeCb) lifetimeCb.checked = Boolean(warranty.is_lifetime);
  const useExact = !warranty.is_lifetime && (warranty.original_input_method === 'exact_date' || isExactMethodByDuration(warranty));
  if ($('editDurationMethod')) $('editDurationMethod').checked = !useExact;
  if ($('editExactDateMethod')) $('editExactDateMethod').checked = useExact;
  setVal('editExactExpirationDate', useExact ? formatDateInput(warranty.expiration_date) : '');
  setVal('editWarrantyDurationYears', useExact ? '' : warranty.warranty_duration_years || 0);
  setVal('editWarrantyDurationMonths', useExact ? '' : warranty.warranty_duration_months || 0);
  setVal('editWarrantyDurationDays', useExact ? '' : warranty.warranty_duration_days || 0);

  applyLifetimeState();
  applyWarrantyMethodState();
  initEditExpiryTracking(warranty);

  const typeSelect = $('editWarrantyType');
  const customInput = $('editWarrantyTypeCustom');
  if (typeSelect) {
    const val = warranty.warranty_type || '';
    const exists = Array.from(typeSelect.options).some((o) => o.value === val);
    typeSelect.value = exists ? val : 'other';
    if (customInput) {
      customInput.style.display = exists ? 'none' : 'block';
      customInput.value = exists ? '' : val;
    }
  }
  setVal('editNotes', warranty.notes || '');
  const tags = Array.isArray(warranty.tags) ? warranty.tags.map(({ id, name, color }) => ({ id, name, color })) : [];
  setEditSelectedTags(tags);
  if (typeof window !== 'undefined') window.editSelectedTags = tags;
  renderEditSelectedTags();
  renderEditTagsList();
}

function populateDocuments(warranty) {
  setStorageSelection('editInvoiceStorage', Boolean(warranty.paperless_invoice_id));
  setStorageSelection('editManualStorage', Boolean(warranty.paperless_manual_id));
  const rows = [
    ['currentInvoice', 'deleteInvoiceBtn', renderCurrentInvoice, 'warranties.invoice_will_be_deleted', 'Invoice will be deleted'],
    ['currentManual', 'deleteManualBtn', renderCurrentManual, 'warranties.manual_will_be_deleted', 'Manual will be deleted'],
    ['currentProductPhoto', 'deleteProductPhotoBtn', renderCurrentPhoto, 'warranties.photo_will_be_deleted', 'Photo will be deleted'],
    ['currentOtherDocument', 'deleteOtherDocumentBtn', renderCurrentOther, 'warranties.other_document_will_be_deleted', 'Files will be deleted'],
  ];
  for (const [containerId, btnId, renderer, delKey, delFallback] of rows) {
    const container = $(containerId);
    const btn = $(btnId);
    if (btn) btn.dataset.delete = 'false';
    renderer(container, btn, warranty, window.i18next);
    setDeleteHandler(btnId, container, tr(delKey, delFallback));
  }
  setVal('editProductPhotoUrl', '');
  const invoiceUrlInput = document.getElementById('editInvoiceUrl');
  if (invoiceUrlInput) invoiceUrlInput.value = warranty.invoice_url || '';
  const manualUrlInput = document.getElementById('editManualUrl');
  if (manualUrlInput) manualUrlInput.value = warranty.manual_url || '';
  const otherDocUrlInput = document.getElementById('editOtherDocumentUrl');
  if (otherDocUrlInput) otherDocUrlInput.value = warranty.other_document_url || '';
  ['edit_invoice', 'edit_manual', 'edit_productPhoto', 'edit_otherDocument'].forEach(clearPaperlessSelection);
  resetFileInputs(['editProductPhoto', 'editInvoice', 'editManual', 'editOtherDocument']);
}

export async function saveWarranty() {
  let currentId = getCurrentWarrantyId() || window.currentWarrantyId;
  if (currentId) setCurrentWarrantyId(currentId);
  else {
    showToast(tr('messages.no_warranty_selected_for_update', 'No warranty selected'), 'error');
    return;
  }

  const productName = ($('editProductName')?.value || '').trim();
  const purchaseDate = $('editPurchaseDate')?.value || '';
  const isLifetime = Boolean($('editIsLifetime')?.checked);
  const isDurationMethod = Boolean($('editDurationMethod')?.checked);
  const years = parseInt($('editWarrantyDurationYears')?.value || 0, 10);
  const months = parseInt($('editWarrantyDurationMonths')?.value || 0, 10);
  const days = parseInt($('editWarrantyDurationDays')?.value || 0, 10);
  const exactInput = $('editExactExpirationDate');
  const exactDate = exactInput?.value || '';
  const durationFields = $('editWarrantyDurationFields');

  const fail = (key, fallback, focusEl) => {
    (window.showToast || showToast)(tr(key, fallback), 'error');
    focusEl?.focus?.();
  };
  if (!productName) return fail('messages.product_name_required', 'Product name is required');
  if (!purchaseDate) return fail('messages.purchase_date_required', 'Purchase date is required');
  if (!isLifetime) {
    if (isDurationMethod && years === 0 && months === 0 && days === 0) {
      durationFields?.classList.add('invalid-duration');
      return fail('messages.warranty_duration_required', 'Warranty duration is required', $('editWarrantyDurationYears'));
    }
    if (!isDurationMethod && !exactDate) return fail('messages.exact_expiration_date_required', 'Exact expiration date is required', exactInput);
    if (!isDurationMethod && exactDate <= purchaseDate) {
      return fail('messages.expiration_date_after_purchase_date', 'Expiration date must be after purchase date', exactInput);
    }
  }
  durationFields?.classList.remove('invalid-duration');

  const formData = new FormData();
  formData.append('product_name', productName);
  formData.append('purchase_date', purchaseDate);

  let productUrl = ($('editProductUrl')?.value || '').trim();
  if (productUrl) {
    if (!/^https?:\/\//i.test(productUrl)) productUrl = `https://${productUrl}`;
    formData.append('product_url', productUrl);
  }
  if ($('editPurchasePrice')?.value) formData.append('purchase_price', $('editPurchasePrice').value);
  if ($('editCurrency')?.value) formData.append('currency', $('editCurrency').value);

  document.querySelectorAll('#editSerialNumbersContainer input[name="serial_numbers[]"]').forEach((inp) => {
    if (inp.value?.trim()) formData.append('serial_numbers[]', inp.value.trim());
  });
  formData.append('tag_ids', JSON.stringify((getEditSelectedTags() || []).map((t) => t.id)));

  formData.append('invoice_url', ((document.getElementById('editInvoiceUrl') || {}).value || '').trim());
  formData.append('manual_url', ((document.getElementById('editManualUrl') || {}).value || '').trim());
  formData.append('other_document_url', ((document.getElementById('editOtherDocumentUrl') || {}).value || '').trim());

  const fileMap = {
    invoice: $('editInvoice')?.files?.[0] || null,
    manual: $('editManual')?.files?.[0] || null,
    other_document: $('editOtherDocument')?.files?.[0] || null,
    product_photo: $('editProductPhoto')?.files?.[0] || null,
  };
  for (const [k, f] of Object.entries(fileMap)) if (f) formData.append(k, f);
  if ($('editProductPhotoUrl')?.value) formData.append('product_photo_url', $('editProductPhotoUrl').value);

  for (const [id, key] of [['selectedEditPaperlessInvoice', 'paperless_invoice_id'], ['selectedEditPaperlessManual', 'paperless_manual_id']]) {
    if ($(id)?.value) formData.append(key, $(id).value);
  }
  for (const [id, key] of [
    ['deleteInvoiceBtn', 'delete_invoice'],
    ['deleteManualBtn', 'delete_manual'],
    ['deleteOtherDocumentBtn', 'delete_other_document'],
    ['deleteProductPhotoBtn', 'delete_product_photo'],
  ]) {
    if ($(id)?.dataset.delete === 'true') formData.append(key, 'true');
  }

  formData.append('is_lifetime', String(isLifetime));
  if (!isLifetime && isDurationMethod) {
    formData.append('warranty_duration_years', years);
    formData.append('warranty_duration_months', months);
    formData.append('warranty_duration_days', days);
  } else {
    if (!isLifetime) formData.append('exact_expiration_date', exactDate);
    formData.append('warranty_duration_years', 0);
    formData.append('warranty_duration_months', 0);
    formData.append('warranty_duration_days', 0);
  }
  const expiryReason = getEditExpiryChangeReason();
  if (expiryReason) formData.append('expiry_change_reason', expiryReason);

  const notesVal = $('editNotes')?.value || '';
  formData.append('notes', notesVal.trim() ? notesVal : '');
  formData.append('model_number', ($('editModelNumber')?.value || '').trim());
  formData.append('vendor', ($('editVendor')?.value || '').trim());
  const typeEl = $('editWarrantyType');
  const customEl = $('editWarrantyTypeCustom');
  formData.append('warranty_type', typeEl ? (typeEl.value === 'other' && customEl?.value.trim() ? customEl.value.trim() : typeEl.value.trim()) : '');

  showLoadingSpinner();
  try {
    const uploads = await processEditPaperlessUploads(formData);
    Object.entries(uploads || {}).forEach(([k, v]) => formData.append(k, v));
    await updateWarranty(currentId, formData);
    hideLoadingSpinner();
    showToast(tr('messages.warranty_updated_successfully', 'Warranty updated successfully'), 'success');
    setCurrentWarrantyId(null);
    if (typeof window !== 'undefined') window.currentWarrantyId = null;
    closeEditModal();
    window.dispatchEvent(new CustomEvent('warrantyUpdated', { detail: { id: currentId } }));

    try {
      if ($('warrantiesList')) await loadWarranties(true);
      setTimeout(() => loadSecureImages(), 200);
      const notesModal = $('notesModal');
      if (notesModal?.style.display === 'block') notesModal.style.display = 'none';
      if ((fileMap.invoice || fileMap.manual || fileMap.other_document) && currentId) {
        setTimeout(() => {
          const info = {};
          if (fileMap.invoice) info.invoice = fileMap.invoice.name;
          if (fileMap.manual) info.manual = fileMap.manual.name;
          if (fileMap.other_document) info.other = fileMap.other_document.name;
          autoLinkRecentDocuments(currentId, ['invoice', 'manual', 'other'], 10, 10000, info);
        }, 3000);
      }
    } catch (e) {
      console.error('Error reloading warranties after edit:', e);
    }
  } catch (error) {
    hideLoadingSpinner();
    console.error('Error updating warranty:', error);
    showToast(apiErrorMessage(error, tr('messages.failed_to_update_warranty', 'Failed to update warranty')), 'error');
  }
}

export const closeEditModal = () => {
  const modal = $('editModal');
  resetModalScroll(modal);
  modal?.classList.remove('active');
};
export const init = () => ensureInitialized();

if (typeof window !== 'undefined') {
  window.components = window.components || {};
  window.components.editModal = {
    renderSerialNumbers, renderCurrentInvoice, renderCurrentManual, renderCurrentPhoto, renderCurrentOther,
    openEditModal, saveWarranty, closeEditModal, init,
  };
  Object.assign(window, { openEditModal, saveWarranty, closeEditModal });
  window.editSelectedTags = window.editSelectedTags || [];
}
