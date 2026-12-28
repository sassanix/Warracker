import { el, tr, showToast, showLoadingSpinner, hideLoadingSpinner, apiErrorMessage, resetModalScroll } from './ui.js';
import { createWarranty } from '../services/apiService.js';
import { loadWarranties } from '../controllers/warrantyListController.js';
import { processPaperlessUploads, clearPaperlessSelection, getStorageOption, autoLinkRecentDocuments } from './paperless.js';
import { getCurrencySymbol, getCurrencySymbolByCode, getCurrencyCode, getCurrencyPosition, formatCurrencyHTML, updateFormCurrencyPosition, updatePriceInputCurrency, resolveFormCurrencySymbol } from '../lib/currency.js';
import { getSelectedTags, setSelectedTags, StoreEvents } from '../store.js';
import { renderSelectedTags } from './tagManager.js';
import { setupPhotoCapture } from '../lib/photoCapture.js';
import { ensureSharedModals } from './sharedModals.js';

const $ = (id) => document.getElementById(id);
const val = (id) => ($(id)?.value || '').trim();
const setVal = (id, v) => { const n = $(id); if (n) n.value = v ?? ''; };
const setText = (node, text) => { if (node) node.textContent = text ?? ''; };

const state = {
  modal: null, form: null, tabs: [], tabContents: [], currentTabIndex: 0,
  nextBtn: null, prevBtn: null, submitBtn: null, serialContainer: null,
  isLifetimeCheckbox: null, durationMethodRadio: null, exactDateMethodRadio: null,
  durationFields: null, exactDateField: null, exactDateInput: null,
  fileInputs: {}, summary: {}, initialised: false, tagListenerBound: false,
};

let isSubmitting = false;
let ocrResult = null;
let ocrFile = null;
let ocrTarget = 'add';
let editOcrSerialsHandler = null;

export function registerEditOcrSerialsHandler(handler) {
  editOcrSerialsHandler = typeof handler === 'function' ? handler : null;
}

function bindOnce(node, event, handler, capture = false) {
  const flag = `_awf_${event}`;
  if (!node || node[flag]) return;
  node.addEventListener(event, handler, capture);
  node[flag] = true;
}

export function init() {
  if (state.initialised) return;
  cacheDom();
  if (!state.form) return;
  bindEvents();
  refreshTabs();
  resetAddWarrantyWizard();
  updateSummary();
  state.initialised = true;
}

function cacheDom() {
  Object.assign(state, {
    modal: $('addWarrantyModal'), form: $('warrantyForm'), serialContainer: $('serialNumbersContainer'),
    isLifetimeCheckbox: $('isLifetime'), durationMethodRadio: $('durationMethod'),
    exactDateMethodRadio: $('exactDateMethod'), durationFields: $('warrantyDurationFields'),
    exactDateField: $('exactExpirationField'), exactDateInput: $('exactExpirationDate'),
    nextBtn: $('nextTabBtn'), prevBtn: $('prevTabBtn'), submitBtn: $('submitWarrantyBtn'),
    fileInputs: {
      productPhoto: { input: $('productPhoto'), label: $('productPhotoFileName'), previewWrapper: $('productPhotoPreview'), previewImage: $('productPhotoImg') },
      invoice: { input: $('invoice'), label: $('fileName') },
      manual: { input: $('manual'), label: $('manualFileName') },
      other: { input: $('otherDocument'), label: $('otherDocumentFileName') },
    },
    summary: {
      productName: $('summary-product-name'), productUrl: $('summary-product-url'),
      serialNumbers: $('summary-serial-numbers'), purchaseDate: $('summary-purchase-date'),
      warrantyDuration: $('summary-warranty-duration'), warrantyType: $('summary-warranty-type'),
      purchasePrice: $('summary-purchase-price'), productPhoto: $('summary-product-photo'),
      invoice: $('summary-invoice'), manual: $('summary-manual'),
      otherDocument: $('summary-other-document'), tags: $('summary-tags'), vendor: $('summary-vendor'),
    },
  });
}

function bindEvents() {
  bindOnce(state.form, 'submit', handleFormSubmit);
  bindOnce(state.form, 'input', handleFormInput, true);
  bindOnce(state.form, 'change', handleFormInput, true);
  bindOnce(state.serialContainer, 'click', handleSerialContainerClick);
  bindOnce(state.isLifetimeCheckbox, 'change', handleLifetimeChange);
  bindOnce(state.durationMethodRadio, 'change', handleWarrantyMethodChange);
  bindOnce(state.exactDateMethodRadio, 'change', handleWarrantyMethodChange);
  bindOnce($('showAddWarrantyBtn'), 'click', (e) => { e.preventDefault(); openModal(); });
  state.modal?.querySelectorAll('[data-dismiss="modal"], .close-btn').forEach((btn) => bindOnce(btn, 'click', closeModal));
  setupPhotoCapture('productPhoto');
  bindOnce($('scanInvoiceBtn'), 'click', () => $('scanInvoiceInput')?.click());
  bindOnce($('scanInvoiceFirstBtn'), 'click', () => $('scanInvoiceInput')?.click());
  bindOnce($('scanInvoiceInput'), 'change', (e) => handleScanInvoiceFileForTarget(e, 'add'));
  ensureOcrReviewModalBound();
  bindOnce($('currency'), 'change', syncAddCurrencySymbol);
  bindOnce(state.nextBtn, 'click', () => handleTabClick(state.currentTabIndex + 1));
  bindOnce(state.prevBtn, 'click', () => switchToTab(state.currentTabIndex - 1));

  if (!state.tagListenerBound) {
    window.addEventListener(StoreEvents.SELECTED_TAGS_CHANGED, updateSummary);
    state.tagListenerBound = true;
  }
  Object.values(state.fileInputs).forEach((entry) => bindOnce(entry.input, 'change', () => updateFileDisplay(entry)));
}

function refreshTabs() {
  if (!state.modal) return;
  state.tabs = Array.from(state.modal.querySelectorAll('.form-tab'));
  state.tabContents = Array.from(state.modal.querySelectorAll('.tab-content'));
  state.tabs.forEach((tab, idx) => bindOnce(tab, 'click', () => handleTabClick(idx)));
  updateCompletedTabs();
  updateNavigationButtons();
}

function handleTabClick(targetIndex) {
  if (targetIndex === state.currentTabIndex) return;
  if (targetIndex < state.currentTabIndex) return switchToTab(targetIndex);
  if (validateTab(state.currentTabIndex)) {
    state.tabs[state.currentTabIndex]?.classList.add('completed');
    switchToTab(targetIndex);
  } else {
    showValidationErrors(state.currentTabIndex);
  }
}

export function switchToTab(index) {
  if (!state.tabs.length || index < 0 || index >= state.tabs.length) return;
  state.tabs.forEach((t, i) => t.classList.toggle('active', i === index));
  state.tabContents.forEach((c, i) => c.classList.toggle('active', i === index));
  state.currentTabIndex = index;
  state.modal?.querySelector('.form-tabs')?.setAttribute('data-step', String(index));
  updateCompletedTabs();
  updateNavigationButtons();
  if (index === state.tabs.length - 1) updateSummary();
  resetModalScroll(state.modal);
}

export function updateNavigationButtons() {
  if (!state.nextBtn || !state.prevBtn || !state.submitBtn) return;
  const isLast = state.currentTabIndex === state.tabs.length - 1;
  state.prevBtn.style.display = state.currentTabIndex === 0 ? 'none' : 'block';
  state.nextBtn.style.display = isLast ? 'none' : 'block';
  state.submitBtn.style.display = isLast ? 'block' : 'none';
}

export const updateCompletedTabs = () => state.tabs.forEach((t, i) => t.classList.toggle('completed', i < state.currentTabIndex));

export function validateTab(index) {
  const content = state.tabContents[index];
  if (!content) return true;
  let isValid = true;
  content.querySelectorAll('input, textarea, select').forEach((control) => {
    removeValidationMessage(control);
    control.classList.remove('invalid');
    if (control.disabled || control.type === 'hidden') return;
    if (control.hasAttribute('required') && !(control.value || '').trim()) {
      isValid = false;
      markInvalid(control, tr('messages.please_fill_out_this_field', 'Please fill out this field.'));
    } else if (!control.checkValidity()) {
      isValid = false;
      markInvalid(control, control.validationMessage || tr('messages.field_is_invalid', 'This field is invalid.'));
    }
  });
  return isValid;
}

export function showValidationErrors(index) {
  state.tabContents[index]?.querySelector('.invalid')?.focus();
  showToast(tr('messages.correct_errors_in_tab', 'Please correct the errors on this tab.'), 'error', 4000);
}

function handleFormInput(event) {
  const target = event.target;
  if (!target || !state.form.contains(target)) return;
  if (target.classList.contains('invalid') && target.value.trim()) {
    target.classList.remove('invalid');
    removeValidationMessage(target);
  }
  if (!state.tabs.length || state.currentTabIndex === state.tabs.length - 1) updateSummary();
}

function handleSerialContainerClick(event) {
  if (event.target.closest('.add-serial-number')) {
    event.preventDefault();
    return addSerialNumberInput('');
  }
  const removeBtn = event.target.closest('.remove-serial');
  if (removeBtn) {
    event.preventDefault();
    const row = removeBtn.closest('.serial-number-input');
    if (row && state.serialContainer?.children.length > 1) row.remove();
  }
}

function addSerialNumberInput(value = '') {
  if (!state.serialContainer) return;
  const isFirst = state.serialContainer.querySelectorAll('.serial-number-input').length === 0;
  const row = el('div', 'serial-number-input d-flex mb-2');
  const input = el('input', 'form-control');
  input.type = 'text';
  input.name = 'serial_numbers[]';
  input.placeholder = tr('warranties.enter_serial_number', 'Enter serial number');
  input.value = value || '';
  const btn = el('button', isFirst ? 'btn btn-sm btn-primary add-serial-number' : 'btn btn-sm btn-danger remove-serial');
  btn.type = 'button';
  if (isFirst) btn.append(el('i', 'fas fa-plus'), document.createTextNode(' ' + tr('warranties.add_serial_number', 'Add Serial Number')));
  else btn.appendChild(el('i', 'fas fa-times'));
  row.append(input, btn);
  state.serialContainer.appendChild(row);
}

export function handleLifetimeChange() {
  if (!state.isLifetimeCheckbox || !state.durationFields) return;
  const isLifetime = state.isLifetimeCheckbox.checked;
  const methodWrap = $('warrantyEntryMethod');
  if (isLifetime) {
    if (methodWrap) methodWrap.style.display = 'none';
    state.durationFields.style.display = 'none';
    if (state.exactDateField) state.exactDateField.style.display = 'none';
    clearDurationFields();
    if (state.exactDateInput) state.exactDateInput.value = '';
  } else {
    if (methodWrap) methodWrap.style.display = 'block';
    handleWarrantyMethodChange();
  }
  updateSummary();
}

export function handleWarrantyMethodChange() {
  const isLifetime = state.isLifetimeCheckbox?.checked;
  const useDuration = state.durationMethodRadio?.checked;
  if (isLifetime) {
    if (state.durationFields) state.durationFields.style.display = 'none';
    if (state.exactDateField) state.exactDateField.style.display = 'none';
    return;
  }
  if (state.durationFields) state.durationFields.style.display = useDuration ? 'block' : 'none';
  if (state.exactDateField) state.exactDateField.style.display = useDuration ? 'none' : 'block';
  if (useDuration) { if (state.exactDateInput) state.exactDateInput.value = ''; }
  else clearDurationFields();
  updateSummary();
}

const getDurationParts = () => ({
  years: Number.parseInt(val('warrantyDurationYears'), 10) || 0,
  months: Number.parseInt(val('warrantyDurationMonths'), 10) || 0,
  days: Number.parseInt(val('warrantyDurationDays'), 10) || 0,
});

const getSerialValues = () =>
  Array.from(state.serialContainer?.querySelectorAll('input[name="serial_numbers[]"]') || []).map((i) => i.value.trim()).filter(Boolean);

function getWarrantyTypeValue() {
  const sel = $('warrantyType');
  const custom = $('warrantyTypeCustom');
  if (!sel) return '';
  return sel.value === 'other' && custom?.value.trim() ? custom.value.trim() : (sel.value || '');
}

export function updateSummary() {
  if (!state.summary) return;
  setText(state.summary.productName, val('productName') || '-');
  setText(state.summary.productUrl, val('productUrl') || '-');

  const serialValues = getSerialValues();
  if (state.summary.serialNumbers) {
    if (serialValues.length) {
      // Build with DOM APIs + textContent to keep unsaved user input inert (XSS-09).
      state.summary.serialNumbers.innerHTML = '';
      const list = document.createElement('ul');
      serialValues.forEach((sn) => {
        const item = document.createElement('li');
        item.textContent = sn;
        list.appendChild(item);
      });
      state.summary.serialNumbers.appendChild(list);
    } else {
      state.summary.serialNumbers.textContent = tr('warranties.none', 'None');
    }
  }

  setText(state.summary.purchaseDate, formatDisplayDate(val('purchaseDate')));

  if (state.summary.warrantyDuration) {
    if (state.isLifetimeCheckbox?.checked) {
      setText(state.summary.warrantyDuration, tr('warranties.lifetime', 'Lifetime'));
    } else if (state.durationMethodRadio?.checked) {
      const { years, months, days } = getDurationParts();
      const parts = [];
      if (years) parts.push(`${years} ${pluralize('warranties.year', 'year', years)}`);
      if (months) parts.push(`${months} ${pluralize('warranties.month', 'month', months)}`);
      if (days) parts.push(`${days} ${pluralize('warranties.day', 'day', days)}`);
      setText(state.summary.warrantyDuration, parts.length ? parts.join(', ') : '-');
    } else {
      setText(state.summary.warrantyDuration, state.exactDateInput?.value ? formatDisplayDate(state.exactDateInput.value) : '-');
    }
  }

  setText(state.summary.warrantyType, getWarrantyTypeValue() || tr('warranties.not_specified', 'Not specified'));

  const price = val('purchasePrice');
  if (state.summary.purchasePrice) {
    if (price) {
      const code = $('currency')?.value || getCurrencyCode();
      state.summary.purchasePrice.innerHTML = formatCurrencyHTML(price, code ? getCurrencySymbolByCode(code) : getCurrencySymbol(), getCurrencyPosition());
    } else {
      state.summary.purchasePrice.textContent = tr('warranties.not_specified', 'Not specified');
    }
  }

  updateFileSummary(state.summary.productPhoto, state.fileInputs.productPhoto, '', 'selectedPaperlessProductPhoto');
  updateFileSummary(state.summary.invoice, state.fileInputs.invoice, val('invoiceUrl'), 'selectedPaperlessInvoice');
  updateFileSummary(state.summary.manual, state.fileInputs.manual, val('manualUrl'), 'selectedPaperlessManual');
  updateFileSummary(state.summary.otherDocument, state.fileInputs.other, val('otherDocumentUrl'), 'selectedPaperlessOtherDocument');

  if (state.summary.tags) {
    const tags = getSelectedTags();
    state.summary.tags.textContent = '';
    if (!tags.length) state.summary.tags.textContent = tr('tags.no_selected', 'No tags selected');
    else tags.forEach((tag) => {
      const span = el('span', 'tag', tag.name);
      span.style.backgroundColor = tag.color;
      state.summary.tags.appendChild(span);
    });
  }
  setText(state.summary.vendor, val('vendor') || '-');
}

export async function handleFormSubmit(event) {
  event.preventDefault();
  if (isSubmitting || !state.form) return;

  for (let i = 0; i < state.tabContents.length; i += 1) {
    if (!validateTab(i)) { switchToTab(i); showValidationErrors(i); return; }
  }
  if (!validateWarrantySelection()) return;

  isSubmitting = true;
  const invoiceStorage = getStorageOption('invoice');
  const manualStorage = getStorageOption('manual');
  const formData = buildSubmissionFormData(invoiceStorage, manualStorage);
  const invoiceFile = state.fileInputs.invoice.input?.files?.[0] || null;
  const manualFile = state.fileInputs.manual.input?.files?.[0] || null;

  try {
    showLoadingSpinner();
    const uploads = await processPaperlessUploads(formData);
    Object.entries(uploads || {}).forEach(([k, v]) => formData.append(k, v));
    const created = await createWarranty(formData);
    hideLoadingSpinner();
    showToast(tr('messages.warranty_added_successfully', 'Warranty added successfully'), 'success');
    resetModalScroll(state.modal);
    state.modal?.classList.remove('active');
    resetAddWarrantyWizard();
    await loadWarranties(true);
    if (created?.id) {
      const docTypes = [], fileInfo = {};
      if (invoiceStorage === 'paperless' && invoiceFile) { docTypes.push('invoice'); fileInfo.invoice = invoiceFile.name; }
      if (manualStorage === 'paperless' && manualFile) { docTypes.push('manual'); fileInfo.manual = manualFile.name; }
      if (docTypes.length) autoLinkRecentDocuments(created.id, docTypes, 10, 10000, fileInfo);
    }
  } catch (error) {
    hideLoadingSpinner();
    console.error('[addWarrantyForm] Failed to save warranty', error);
    showToast(apiErrorMessage(error, tr('messages.failed_to_add_warranty', 'Failed to add warranty')), 'error');
  } finally {
    isSubmitting = false;
  }
}

function buildSubmissionFormData(invoiceStorage, manualStorage) {
  const fd = new FormData();
  const productName = val('productName');
  const purchaseDate = val('purchaseDate');
  if (!productName) throw new Error(tr('messages.product_name_required', 'Product name is required'));
  if (!purchaseDate) throw new Error(tr('messages.purchase_date_required', 'Purchase date is required'));

  let productUrl = val('productUrl');
  if (productUrl && !/^https?:\/\//i.test(productUrl)) productUrl = `https://${productUrl}`;
  fd.append('product_name', productName);
  fd.append('purchase_date', purchaseDate);
  fd.append('product_url', productUrl);
  fd.append('model_number', val('modelNumber'));
  fd.append('vendor', val('vendor'));
  fd.append('warranty_type', getWarrantyTypeValue());
  fd.append('currency', $('currency')?.value || '');
  fd.append('purchase_price', val('purchasePrice'));
  fd.append('notes', val('notes'));

  getSerialValues().forEach((sn) => fd.append('serial_numbers[]', sn));
  fd.append('tag_ids', JSON.stringify((getSelectedTags() || []).map((t) => t.id)));

  fd.append('invoice_url', $('invoiceUrl')?.value || '');
  fd.append('manual_url', $('manualUrl')?.value || '');
  fd.append('other_document_url', $('otherDocumentUrl')?.value || '');
  fd.append('product_photo_url', $('productPhotoUrl')?.value || '');

  const addFile = (entry, key) => { if (entry?.input?.files?.[0]) fd.append(key, entry.input.files[0]); };
  addFile(state.fileInputs.productPhoto, 'product_photo');
  if (invoiceStorage !== 'paperless') addFile(state.fileInputs.invoice, 'invoice');
  if (manualStorage !== 'paperless') addFile(state.fileInputs.manual, 'manual');
  addFile(state.fileInputs.other, 'other_document');

  for (const [id, key] of [
    ['selectedPaperlessInvoice', 'paperless_invoice_id'],
    ['selectedPaperlessManual', 'paperless_manual_id'],
    ['selectedPaperlessProductPhoto', 'paperless_photo_id'],
    ['selectedPaperlessOtherDocument', 'paperless_other_id'],
  ]) {
    if ($(id)?.value) fd.append(key, $(id).value);
  }
  fd.set('invoiceStorage', invoiceStorage || 'local');
  fd.set('manualStorage', manualStorage || 'local');

  const isLifetime = Boolean(state.isLifetimeCheckbox?.checked);
  fd.append('is_lifetime', String(isLifetime));
  if (isLifetime) {
    ['warranty_duration_years', 'warranty_duration_months', 'warranty_duration_days'].forEach((k) => fd.append(k, 0));
  } else if (state.durationMethodRadio?.checked) {
    const { years, months, days } = getDurationParts();
    if (!years && !months && !days) throw new Error(tr('messages.warranty_duration_required', 'Warranty duration is required'));
    fd.append('warranty_duration_years', years);
    fd.append('warranty_duration_months', months);
    fd.append('warranty_duration_days', days);
  } else if (state.exactDateInput?.value) {
    if (purchaseDate && state.exactDateInput.value <= purchaseDate) {
      throw new Error(tr('messages.expiration_date_after_purchase_date', 'Expiration date must be after purchase date'));
    }
    fd.append('exact_expiration_date', state.exactDateInput.value);
    ['warranty_duration_years', 'warranty_duration_months', 'warranty_duration_days'].forEach((k) => fd.append(k, 0));
  } else {
    throw new Error(tr('messages.exact_expiration_date_required', 'Exact expiration date is required'));
  }
  return fd;
}

export function resetAddWarrantyWizard() {
  if (!state.form) return;
  state.form.reset();
  setSelectedTags([]);
  if (Array.isArray(window.selectedTags)) window.selectedTags = [];
  renderSelectedTags();
  if (state.serialContainer) { state.serialContainer.innerHTML = ''; addSerialNumberInput(''); }
  Object.values(state.fileInputs).forEach((entry) => {
    if (entry.input) entry.input.value = '';
    if (entry.label) entry.label.textContent = '';
    entry.previewImage?.removeAttribute('src');
    if (entry.previewWrapper) entry.previewWrapper.style.display = 'none';
  });
  ['invoice', 'manual', 'productPhoto', 'otherDocument'].forEach(clearPaperlessSelection);
  ['invoiceStorage', 'manualStorage'].forEach((name) => {
    const localRadio = document.querySelector(`input[name="${name}"][value="local"]`);
    if (localRadio) localRadio.checked = true;
  });
  if (state.isLifetimeCheckbox) state.isLifetimeCheckbox.checked = false;
  if (state.durationMethodRadio) state.durationMethodRadio.checked = true;
  if (state.exactDateMethodRadio) state.exactDateMethodRadio.checked = false;
  clearDurationFields();
  if (state.exactDateInput) state.exactDateInput.value = '';
  state.form.querySelectorAll('.invalid').forEach((n) => n.classList.remove('invalid'));
  state.form.querySelectorAll('.validation-message').forEach((n) => n.remove());
  state.durationFields?.classList.remove('invalid-duration');
  state.currentTabIndex = 0;
  ocrResult = null;
  ocrFile = null;
  refreshTabs();
  switchToTab(0);
  updateCurrencyDefaults();
  updateSummary();
}

const UI_LANG_TO_TESSERACT = {
  en: 'eng', fr: 'fra', es: 'spa', de: 'deu', it: 'ita', cs: 'ces', nl: 'nld',
  hi: 'hin', fa: 'fas', ar: 'ara', ru: 'rus', uk: 'ukr', zh_CN: 'chi_sim',
  zh_HK: 'chi_tra', ja: 'jpn', pt: 'por', ko: 'kor', tr: 'tur', pl: 'pol',
  he: 'heb', da: 'dan',
};

let ocrStatusResult = null;
let ocrStatusPromise = null;

function ensureOcrReviewModalBound() {
  ensureSharedModals();
  const modal = $('ocrReviewModal');
  if (!modal) return;
  bindOnce($('ocrUseValuesBtn'), 'click', applyOcrValues);
  modal.querySelectorAll('[data-dismiss="modal"]').forEach((btn) => bindOnce(btn, 'click', closeOcrReviewModal));
  bindOnce(modal, 'click', (e) => { if (e.target === modal) closeOcrReviewModal(); });
  bindOnce(modal.querySelector('.modal'), 'click', (e) => e.stopPropagation());
}

function resolveOcrRequestLang() {
  const uiLang = window.i18n?.getCurrentLanguage?.() || '';
  if (!uiLang || uiLang === 'en') return null;
  const uiTess = UI_LANG_TO_TESSERACT[uiLang];
  if (!uiTess) return null;
  const installed = Array.isArray(ocrStatusResult?.installed_languages) ? ocrStatusResult.installed_languages : [];
  if (!installed.includes(uiTess)) return null;
  const configured = Array.isArray(ocrStatusResult?.languages) ? ocrStatusResult.languages : [];
  if (configured.includes(uiTess)) return null;
  return [...configured.filter((code) => code !== uiTess).slice(0, 3), uiTess].join('+');
}

export async function syncOcrButtonAvailability() {
  const buttons = [$('scanInvoiceBtn'), $('scanInvoiceFirstBtn'), $('editScanInvoiceBtn')].filter(Boolean);
  const inputs = [$('scanInvoiceInput'), $('editScanInvoiceInput')].filter(Boolean);
  if (!buttons.length) return;
  const applyStatus = (data) => {
    if (!data) return;
    if (data.available === false) {
      buttons.forEach((btn) => { btn.style.display = 'none'; });
      const banner = $('scanFirstBanner');
      if (banner) banner.style.display = 'none';
    } else if (data.pdf_supported === false) {
      inputs.forEach((input) => input.setAttribute('accept', '.png,.jpg,.jpeg,.webp,.gif'));
    }
  };
  if (ocrStatusResult) {
    applyStatus(ocrStatusResult);
    return;
  }
  const token = localStorage.getItem('auth_token');
  if (!token) return;
  if (!ocrStatusPromise) {
    ocrStatusPromise = fetch('/api/warranties/ocr/status', { headers: { Authorization: `Bearer ${token}` } })
      .then((res) => (res.ok ? res.json().catch(() => null) : null))
      .then((data) => {
        if (data) ocrStatusResult = data;
        return data;
      })
      .catch(() => null)
      .finally(() => { ocrStatusPromise = null; });
  }
  const data = await ocrStatusPromise;
  applyStatus(data);
}

function openModal() {
  resetAddWarrantyWizard();
  updateCurrencyDefaults();
  syncOcrButtonAvailability();
  state.modal?.classList.add('active');
  resetModalScroll(state.modal);
}

function closeModal() {
  resetModalScroll(state.modal);
  state.modal?.classList.remove('active');
  resetAddWarrantyWizard();
}

export function openDuplicateForm(warranty) {
  if (!warranty) return;
  resetAddWarrantyWizard();
  updateCurrencyDefaults();
  syncOcrButtonAvailability();
  setVal('productName', warranty.product_name || '');
  setVal('productUrl', warranty.product_url || '');
  setVal('modelNumber', warranty.model_number || '');
  setVal('vendor', warranty.vendor || '');
  setVal('purchasePrice', warranty.purchase_price || '');
  if (warranty.currency) setVal('currency', warranty.currency);
  syncAddCurrencySymbol();
  setVal('purchaseDate', warranty.purchase_date ? String(warranty.purchase_date).split('T')[0] : '');

  const serials = Array.isArray(warranty.serial_numbers)
    ? warranty.serial_numbers.map((sn) => (sn && typeof sn === 'object' && sn.serial_number ? sn.serial_number : sn ? String(sn) : '')).filter((s) => s.trim())
    : [];
  if (state.serialContainer && serials.length) {
    state.serialContainer.innerHTML = '';
    serials.forEach(addSerialNumberInput);
  }
  const typeSelect = $('warrantyType');
  const customInput = $('warrantyTypeCustom');
  if (typeSelect) {
    const wType = warranty.warranty_type || '';
    const exists = Array.from(typeSelect.options).some((o) => o.value === wType);
    typeSelect.value = exists ? wType : 'other';
    if (customInput) { customInput.style.display = exists ? 'none' : 'block'; customInput.value = exists ? '' : wType; }
  }
  if (state.isLifetimeCheckbox) state.isLifetimeCheckbox.checked = Boolean(warranty.is_lifetime);
  const years = warranty.warranty_duration_years || 0;
  const months = warranty.warranty_duration_months || 0;
  const days = warranty.warranty_duration_days || 0;
  const useExact = !warranty.is_lifetime && (warranty.original_input_method === 'exact_date' || (!years && !months && !days && Boolean(warranty.expiration_date)));
  if (state.durationMethodRadio) state.durationMethodRadio.checked = !useExact;
  if (state.exactDateMethodRadio) state.exactDateMethodRadio.checked = useExact;
  if (useExact && state.exactDateInput) state.exactDateInput.value = warranty.expiration_date ? String(warranty.expiration_date).split('T')[0] : '';
  else {
    setVal('warrantyDurationYears', years || '');
    setVal('warrantyDurationMonths', months || '');
    setVal('warrantyDurationDays', days || '');
  }
  handleLifetimeChange();
  handleWarrantyMethodChange();
  setVal('notes', warranty.notes || '');
  const tags = Array.isArray(warranty.tags) ? warranty.tags.map(({ id, name, color }) => ({ id, name, color })) : [];
  setSelectedTags(tags);
  if (Array.isArray(window.selectedTags)) window.selectedTags = tags;
  renderSelectedTags();
  updateSummary();
  state.modal?.classList.add('active');
  resetModalScroll(state.modal);
  showToast(tr('messages.details_copied', 'Details copied. Adjust anything that differs, then save.'), 'success');
}

function syncAddCurrencySymbol() {
  updatePriceInputCurrency('addPriceInputWrapper', 'addCurrencySymbol', resolveFormCurrencySymbol($('currency')), getCurrencyPosition());
}

function updateCurrencyDefaults() {
  const select = $('currency');
  const preferred = getCurrencyCode();
  if (select && preferred) select.value = preferred;
  updateFormCurrencyPosition(getCurrencySymbol(), getCurrencyPosition());
  syncAddCurrencySymbol();
}

function validateWarrantySelection() {
  if (state.isLifetimeCheckbox?.checked) return true;
  if (state.durationMethodRadio?.checked) {
    const { years, months, days } = getDurationParts();
    if (!years && !months && !days) {
      showToast(tr('messages.warranty_duration_required', 'Warranty duration is required'), 'error');
      state.durationFields?.classList.add('invalid-duration');
      switchToTab(1);
      return false;
    }
    state.durationFields?.classList.remove('invalid-duration');
    return true;
  }
  if (state.exactDateInput?.value) {
    const purchase = $('purchaseDate')?.value;
    if (purchase && state.exactDateInput.value <= purchase) {
      showToast(tr('messages.expiration_date_after_purchase_date', 'Expiration date must be after purchase date'), 'error');
      switchToTab(1);
      state.exactDateInput.focus();
      return false;
    }
    return true;
  }
  showToast(tr('messages.exact_expiration_date_required', 'Exact expiration date is required'), 'error');
  switchToTab(1);
  return false;
}

export async function handleScanInvoiceFileForTarget(event, target = 'add') {
  const file = event.target.files?.[0];
  if (!file) return;
  ocrTarget = target === 'edit' ? 'edit' : 'add';
  ocrFile = file;
  showLoadingSpinner();
  showToast(tr('messages.ocr_scanning', 'Scanning invoice...'), 'info');
  try {
    const token = localStorage.getItem('auth_token');
    if (!token) throw new Error('Authentication required');
    if (!ocrStatusResult) await syncOcrButtonAvailability();
    // Rebuild the file as a Blob from its bytes: some browsers send an
    // empty part for a File object whose contents are lazily backed.
    const blob = new Blob([await file.arrayBuffer()], { type: file.type });
    const formData = new FormData();
    formData.append('invoice', blob, file.name);
    const ocrLang = resolveOcrRequestLang();
    if (ocrLang) formData.append('lang', ocrLang);
    const res = await fetch('/api/warranties/ocr/invoice', { method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: formData });
    const result = await res.json().catch(() => ({}));
    if (res.status === 503) {
      attachScannedInvoice();
      $('scanInvoiceBtn')?.remove();
      $('scanFirstBanner')?.remove();
      $('editScanInvoiceBtn')?.remove();
      return showToast(tr('messages.ocr_unavailable', 'Invoice scanning is unavailable on this server'), 'warning');
    }
    if (res.status === 413) {
      ocrFile = null;
      return showToast(result.error || tr('messages.file_too_large', 'File is too large'), 'error');
    }
    if (res.status === 400) {
      ocrFile = null;
      return showToast(result.error || tr('messages.invalid_file_type', 'Invalid file type'), 'error');
    }
    if (res.status === 429) {
      attachScannedInvoice();
      return showToast(result.error || tr('messages.ocr_failed', 'Invoice scan failed. The file was attached as the invoice.'), 'warning');
    }
    if (!res.ok) throw new Error(result.error || `HTTP ${res.status}`);
    if ((result.warnings || []).includes('no_fields_found')) {
      attachScannedInvoice();
      return showToast(tr('messages.ocr_no_fields_found', 'No readable fields found. The file was attached as the invoice.'), 'warning');
    }
    ocrResult = result;
    showOcrReview(result);
  } catch (error) {
    console.error('[addWarrantyForm] Invoice scan error', error);
    attachScannedInvoice();
    showToast(tr('messages.ocr_failed', 'Invoice scan failed. The file was attached as the invoice.'), 'error');
  } finally {
    hideLoadingSpinner();
    event.target.value = '';
  }
}

function attachScannedInvoice() {
  if (!ocrFile) return;
  if (ocrTarget === 'edit') {
    const editInput = $('editInvoice');
    if (!editInput) return;
    try {
      clearPaperlessSelection('edit_invoice');
      const deleteBtn = $('deleteInvoiceBtn');
      if (deleteBtn) deleteBtn.dataset.delete = 'false';
      const dt = new DataTransfer();
      dt.items.add(ocrFile);
      editInput.files = dt.files;
      const label = $('editFileName');
      if (label) label.textContent = ocrFile.name;
    } catch { /* file stays unattached; user can pick it manually */ }
    return;
  }
  if (!state.fileInputs.invoice?.input) return;
  try {
    clearPaperlessSelection('invoice');
    const dt = new DataTransfer();
    dt.items.add(ocrFile);
    state.fileInputs.invoice.input.files = dt.files;
    updateFileDisplay(state.fileInputs.invoice);
  } catch { /* file stays unattached; user can pick it manually */ }
}

function ocrFieldRow(label, value, confidence, fieldKey = '') {
  const row = el('div', 'ocr-field-row');
  if (fieldKey) row.dataset.ocrField = fieldKey;
  const labelEl = el('strong', '', `${label}: `);
  const valueEl = el('span', 'ocr-field-value', value || '-');
  const confCls = confidence ? `ocr-confidence ocr-confidence-${confidence}` : 'ocr-confidence';
  const confEl = el('small', confCls, confidence ? `(${confidence})` : '');
  row.append(labelEl, valueEl, confEl);
  return row;
}

function showOcrReview(result) {
  ensureOcrReviewModalBound();
  const modal = $('ocrReviewModal');
  const fieldsEl = $('ocrReviewFields');
  const itemsEl = $('ocrLineItems');
  const warningsEl = $('ocrReviewWarnings');
  const rawEl = $('ocrRawText');
  if (!modal || !fieldsEl || !itemsEl) return;
  fieldsEl.innerHTML = '';
  const fields = result.fields || {};
  const labels = {
    product_name: tr('warranties.product_name', 'Product name'),
    vendor: tr('warranties.vendor', 'Vendor'),
    purchase_date: tr('warranties.purchase_date', 'Purchase date'),
    purchase_price: tr('warranties.purchase_price', 'Purchase price'),
    model_number: tr('warranties.model_number', 'Model number'),
  };
  for (const [key, label] of Object.entries(labels)) {
    let value = fields[key] ?? '';
    if (key === 'purchase_price' && value !== '' && value != null) value = `${value} ${fields.currency || ''}`.trim();
    fieldsEl.appendChild(ocrFieldRow(label, String(value), result.confidence?.[key], key));
  }
  if (Array.isArray(fields.serial_numbers) && fields.serial_numbers.length) {
    fieldsEl.appendChild(ocrFieldRow(tr('warranties.serial_numbers', 'Serial numbers'), fields.serial_numbers.join(', '), result.confidence?.serial_numbers, 'serial_numbers'));
  }
  itemsEl.innerHTML = '';
  const items = Array.isArray(result.line_items) ? result.line_items : [];
  $('ocrLineItemsSection').style.display = items.length ? '' : 'none';
  let defaultIdx = items.findIndex((item) => item.description === fields.product_name && item.price === fields.purchase_price);
  if (defaultIdx < 0 && items.length) defaultIdx = 0;
  items.forEach((item, index) => {
    const label = el('label', 'ocr-line-item');
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'ocrLineItem';
    radio.value = String(index);
    radio.checked = index === defaultIdx;
    radio.addEventListener('change', () => {
      const prodVal = fieldsEl.querySelector('[data-ocr-field="product_name"] .ocr-field-value');
      const priceVal = fieldsEl.querySelector('[data-ocr-field="purchase_price"] .ocr-field-value');
      if (prodVal) prodVal.textContent = item.description || '-';
      if (priceVal) priceVal.textContent = `${item.price} ${item.currency || fields.currency || ''}`.trim();
    });
    const text = el('span', '', `${item.description} — ${item.price}${item.currency ? ` ${item.currency}` : ''}`);
    label.append(radio, text);
    itemsEl.appendChild(label);
  });
  if (warningsEl) {
    const notes = [];
    if ((result.warnings || []).includes('date_ambiguous')) notes.push(tr('messages.ocr_date_ambiguous', 'The purchase date could be read two ways; please check it.'));
    warningsEl.textContent = notes.join(' ');
  }
  if (rawEl) rawEl.textContent = result.text || '';
  modal.classList.add('active');
  resetModalScroll(modal);
}

function closeOcrReviewModal() {
  const modal = $('ocrReviewModal');
  resetModalScroll(modal);
  modal?.classList.remove('active');
}

function applyOcrValues() {
  if (!ocrResult) return closeOcrReviewModal();
  const fields = { ...(ocrResult.fields || {}) };
  const selected = document.querySelector('input[name="ocrLineItem"]:checked');
  if (selected) {
    const item = (ocrResult.line_items || [])[Number.parseInt(selected.value, 10)];
    if (item) {
      fields.product_name = item.description;
      fields.purchase_price = item.price;
      if (item.currency) fields.currency = item.currency;
    }
  }
  if (ocrTarget === 'edit') {
    if (fields.product_name) setVal('editProductName', fields.product_name);
    if (fields.vendor) setVal('editVendor', fields.vendor);
    if (fields.purchase_date) {
      setVal('editPurchaseDate', fields.purchase_date);
      $('editPurchaseDate')?.dispatchEvent(new Event('change', { bubbles: true }));
    }
    if (fields.purchase_price != null && fields.purchase_price !== '') setVal('editPurchasePrice', String(fields.purchase_price));
    if (fields.currency) {
      const currencySelect = $('editCurrency');
      if (currencySelect && Array.from(currencySelect.options).some((o) => o.value === fields.currency)) {
        currencySelect.value = fields.currency;
        currencySelect.dispatchEvent(new Event('change', { bubbles: true }));
      }
    }
    if (fields.model_number) setVal('editModelNumber', fields.model_number);
    if (Array.isArray(fields.serial_numbers) && fields.serial_numbers.length) {
      const cleanSerials = fields.serial_numbers.map((sn) => String(sn || '').trim()).filter(Boolean);
      if (cleanSerials.length && editOcrSerialsHandler) {
        editOcrSerialsHandler(cleanSerials);
      }
    }
    attachScannedInvoice();
    closeOcrReviewModal();
    return;
  }
  if (fields.product_name) setVal('productName', fields.product_name);
  if (fields.vendor) setVal('vendor', fields.vendor);
  if (fields.purchase_date) setVal('purchaseDate', fields.purchase_date);
  if (fields.purchase_price != null && fields.purchase_price !== '') setVal('purchasePrice', String(fields.purchase_price));
  if (fields.currency) {
    const currencySelect = $('currency');
    if (currencySelect && Array.from(currencySelect.options).some((o) => o.value === fields.currency)) {
      currencySelect.value = fields.currency;
      currencySelect.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }
  if (fields.model_number) setVal('modelNumber', fields.model_number);
  if (Array.isArray(fields.serial_numbers) && fields.serial_numbers.length && state.serialContainer) {
    const cleanSerials = fields.serial_numbers.map((sn) => String(sn || '').trim()).filter(Boolean);
    if (cleanSerials.length) {
      state.serialContainer.innerHTML = '';
      cleanSerials.forEach(addSerialNumberInput);
    }
  }
  attachScannedInvoice();
  closeOcrReviewModal();
  updateSummary();
  switchToTab(0);
}

function updateFileDisplay(entry) {
  const file = entry?.input?.files?.[0];
  if (entry.label) entry.label.textContent = file ? file.name : '';
  if (entry.previewWrapper && entry.previewImage) {
    if (file?.type.startsWith('image/')) {
      const reader = new FileReader();
      reader.onload = (e) => { entry.previewImage.src = e.target.result; entry.previewWrapper.style.display = 'block'; };
      reader.readAsDataURL(file);
    } else {
      entry.previewWrapper.style.display = 'none';
    }
  }
  updateSummary();
}

function markInvalid(control, message) {
  control.classList.add('invalid');
  const anchor = control.closest('.price-input-wrapper') || control;
  let msgEl = anchor.nextElementSibling;
  if (!msgEl?.classList.contains('validation-message')) {
    msgEl = el('div', 'validation-message');
    anchor.parentNode.insertBefore(msgEl, anchor.nextSibling);
  }
  msgEl.textContent = message;
}

const removeValidationMessage = (control) => {
  const anchor = control?.closest?.('.price-input-wrapper') || control;
  if (anchor?.nextElementSibling?.classList.contains('validation-message')) anchor.nextElementSibling.remove();
};

const clearDurationFields = () => ['warrantyDurationYears', 'warrantyDurationMonths', 'warrantyDurationDays'].forEach((id) => setVal(id, ''));

function formatDisplayDate(value) {
  if (!value) return '-';
  const [y, m, d] = value.split('-').map((p) => Number.parseInt(p, 10));
  if ([y, m, d].some(Number.isNaN)) return value;
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return `${months[new Date(Date.UTC(y, m - 1, d)).getUTCMonth()]} ${d}, ${y}`;
}

const pluralize = (key, fallback, count) => (window.i18next ? window.i18next.t(key, { count }) : `${fallback}${count !== 1 ? 's' : ''}`);

function updateFileSummary(summaryEl, entry, urlValue = '', paperlessInputId = '') {
  if (!summaryEl) return;
  if (entry?.input?.files?.[0]) summaryEl.textContent = entry.input.files[0].name;
  else if (paperlessInputId && $(paperlessInputId)?.value) summaryEl.textContent = `Paperless-ngx #${$(paperlessInputId).value}`;
  else if (urlValue) summaryEl.textContent = `URL: ${urlValue}`;
  else summaryEl.textContent = tr('warranties.not_specified', 'Not specified');
}

if (typeof window !== 'undefined') {
  Object.assign(window, { openDuplicateForm, updateSummary, resetAddWarrantyWizard });
  window.addWarrantyForm = {
    init, switchToTab, updateNavigationButtons, updateCompletedTabs, validateTab,
    showValidationErrors, updateSummary, handleFormSubmit, resetAddWarrantyWizard,
    handleLifetimeChange, handleWarrantyMethodChange,
  };
}
