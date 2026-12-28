export function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const escapeHtml = (value = '') => String(value).replace(/[&<>"']/g, (ch) => ESC_MAP[ch]);

export function tr(key, fallback, opts) {
  try {
    if (window.i18next?.t) {
      const val = opts ? window.i18next.t(key, opts) : window.i18next.t(key);
      if (val && val !== key) return val;
    }
    if (window.t) {
      const val = opts ? window.t(key, opts) : window.t(key);
      if (val && val !== key) return val;
    }
  } catch {}
  return fallback !== undefined ? fallback : key;
}

const getLoadingContainer = () => window.loadingContainer || document.getElementById('loadingContainer');
const toggleLoading = (on) => {
  const c = getLoadingContainer();
  if (c) { c.classList.toggle('active', on); window.loadingContainer = c; }
};
export const showLoading = () => toggleLoading(true);
export const hideLoading = () => toggleLoading(false);
export const showLoadingSpinner = () => { const c = getLoadingContainer(); if (c) { c.style.display = 'flex'; window.loadingContainer = c; } };
export const hideLoadingSpinner = () => { const c = getLoadingContainer(); if (c) { c.style.display = 'none'; window.loadingContainer = c; } };

const API_ERROR_KEYS = {
  product_name_too_long: 'messages.product_name_too_long',
  expiry_change_reason_too_long: 'messages.expiry_change_reason_too_long',
  expiration_before_purchase: 'messages.expiration_date_after_purchase_date',
  invalid_claim_status: 'messages.invalid_claim_status',
};

export function apiErrorMessage(error, fallbackMessage) {
  const fallback = error?.message || fallbackMessage || 'An error occurred';
  const key = error?.code && API_ERROR_KEYS[error.code];
  if (key && window.i18next?.t) {
    return window.i18next.t(key, { statuses: error.validStatuses ? error.validStatuses.join(', ') : '', defaultValue: fallback });
  }
  return fallback;
}

const TOAST_ICONS = {
  success: 'fas fa-check-circle',
  error: 'fas fa-exclamation-circle',
  warning: 'fas fa-exclamation-triangle',
};

export function showToast(message, type = 'info', duration = 5000) {
  const container = document.getElementById('toastContainer');
  if (!container) return null;
  for (const existing of container.querySelectorAll(`.toast.toast-${type}`)) {
    if (existing.querySelector('span')?.textContent === message) return existing;
  }
  const toast = el('div', `toast toast-${type}`);
  toast.append(el('i', TOAST_ICONS[type] || 'fas fa-info-circle'), el('span', null, message));
  container.appendChild(toast);
  toast.remove = () => {
    toast.classList.add('toast-fade-out');
    setTimeout(() => toast.parentNode?.removeChild(toast), 300);
  };
  if (duration > 0) setTimeout(() => toast.remove(), duration);
  return toast;
}

export function renderEmptyState(container, message) {
  if (!container) return;
  container.textContent = '';
  const wrap = el('div', 'empty-state');
  wrap.append(
    el('i', 'fas fa-box-open'),
    el('h3', null, tr('messages.no_warranties_found', 'No warranties found')),
    el('p', null, message || tr('messages.no_warranties_found_add_first', 'No warranties yet. Add your first warranty to get started.')),
  );
  container.appendChild(wrap);
}

export function resetModalScroll(modal) {
  if (!modal) return;
  modal.scrollTop = 0;
  modal.querySelectorAll('.modal, .modal-body').forEach((node) => {
    node.scrollTop = 0;
  });
}

if (typeof window !== 'undefined') {
  window.components = window.components || {};
  window.components.ui = { renderEmptyState, showLoading, hideLoading, showLoadingSpinner, hideLoadingSpinner, showToast, apiErrorMessage, resetModalScroll };
  Object.assign(window, { showLoading, hideLoading, showLoadingSpinner, hideLoadingSpinner, showToast });
}
