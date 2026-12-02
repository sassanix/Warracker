// Expiry history modal, list renderer, and edit-modal helper (issue #209)
// Builds all user-controlled content via DOM nodes and textContent (XSS-safe).
import { formatDate } from '../lib/dates.js';
import { el } from './ui.js';

function t(key, fallback, options) {
  try {
    const val = window.i18next?.t?.(key, options);
    if (val && val !== key) return val;
  } catch {}
  return options && typeof fallback === 'string'
    ? fallback.replace(/\{\{(\w+)\}\}/g, (_, k) => (options[k] !== undefined ? String(options[k]) : ''))
    : fallback;
}

const getToken = () => window.auth?.getToken?.() || localStorage.getItem('auth_token');
const formatExpiryValue = (dateStr, isLifetime) =>
  isLifetime ? t('warranties.lifetime', 'Lifetime') : dateStr ? formatDate(dateStr) : t('warranties.na', 'N/A');

export async function fetchExpiryHistory(warrantyId) {
  const token = getToken();
  const res = await fetch(`/api/warranties/${encodeURIComponent(warrantyId)}/expiry-history`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    let message = t('warranties.expiry_history_load_error', 'Failed to load expiry history.');
    try {
      const data = await res.json();
      if (data?.error) message = data.error;
    } catch {}
    throw new Error(message);
  }
  return res.json();
}

export function renderExpiryHistoryList(container, entries) {
  if (!container) return;
  container.textContent = '';
  if (!Array.isArray(entries) || !entries.length) {
    container.appendChild(el('p', 'expiry-history-empty', t('warranties.expiry_history_empty', 'No expiration date changes recorded.')));
    return;
  }

  const list = el('ul', 'expiry-history-list');
  for (const entry of entries) {
    const item = el('li', 'expiry-history-item');
    const transition = el('div', 'expiry-history-transition');
    const arrow = el('span', 'expiry-history-arrow', '→');
    arrow.setAttribute('aria-hidden', 'true');
    transition.append(
      el('span', 'expiry-history-date expiry-history-prev', formatExpiryValue(entry.previous_expiration_date, entry.previous_is_lifetime)),
      arrow,
      el('span', 'expiry-history-date expiry-history-new', formatExpiryValue(entry.new_expiration_date, entry.new_is_lifetime)),
    );
    item.appendChild(transition);

    if (entry.reason && String(entry.reason).trim()) {
      const reasonEl = el('div', 'expiry-history-reason');
      reasonEl.textContent = String(entry.reason);
      item.appendChild(reasonEl);
    }

    const metaEl = el('div', 'expiry-history-meta');
    const changedDate = entry.changed_at ? formatDate(entry.changed_at) : t('warranties.na', 'N/A');
    metaEl.textContent = entry.changed_by
      ? t('warranties.expiry_history_changed_on_by', 'Changed on {{date}} by {{user}}', { date: changedDate, user: entry.changed_by })
      : t('warranties.expiry_history_changed_on', 'Changed on {{date}}', { date: changedDate });
    item.appendChild(metaEl);
    list.appendChild(item);
  }
  container.appendChild(list);
}

let modalDom = null;
let modalRequestToken = 0;

function ensureModal() {
  let modal = document.getElementById('expiryHistoryModal');
  if (!modal) {
    modal = el('div', 'modal-backdrop');
    modal.id = 'expiryHistoryModal';
    const dialog = el('div', 'modal expiry-history-modal');
    const header = el('div', 'modal-header');
    const titleWrap = el('div', 'expiry-history-header-titles');
    const title = el('h3', 'modal-title');
    title.id = 'expiryHistoryModalTitle';
    const subtitle = el('div', 'expiry-history-modal-subtitle');
    subtitle.id = 'expiryHistoryModalSubtitle';
    titleWrap.append(title, subtitle);

    const closeBtn = el('button', 'close-btn', '×');
    closeBtn.type = 'button';
    closeBtn.id = 'closeExpiryHistoryModal';
    closeBtn.setAttribute('aria-label', t('actions.close', 'Close'));
    header.append(titleWrap, closeBtn);

    const body = el('div', 'modal-body');
    body.id = 'expiryHistoryModalBody';
    const footer = el('div', 'modal-footer');
    const closeFooterBtn = el('button', 'btn btn-secondary', t('actions.close', 'Close'));
    closeFooterBtn.type = 'button';
    closeFooterBtn.id = 'closeExpiryHistoryFooterBtn';
    footer.appendChild(closeFooterBtn);

    dialog.append(header, body, footer);
    modal.appendChild(dialog);
    document.body.appendChild(modal);
  }

  modalDom = {
    modal,
    title: document.getElementById('expiryHistoryModalTitle'),
    subtitle: document.getElementById('expiryHistoryModalSubtitle'),
    body: document.getElementById('expiryHistoryModalBody'),
    closeBtn: document.getElementById('closeExpiryHistoryModal'),
    closeFooterBtn: document.getElementById('closeExpiryHistoryFooterBtn'),
  };

  if (!modal._expiryHistoryBound) {
    modalDom.closeBtn?.addEventListener('click', closeExpiryHistoryModal);
    modalDom.closeFooterBtn?.addEventListener('click', closeExpiryHistoryModal);
    modal.addEventListener('click', (e) => { if (e.target === modal) closeExpiryHistoryModal(); });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && modal.classList.contains('active')) closeExpiryHistoryModal();
    });
    modal._expiryHistoryBound = true;
  }
  return modalDom;
}

export function closeExpiryHistoryModal() {
  modalDom?.modal?.classList.remove('active');
}

async function loadHistoryInto(container, warrantyId, getTokenVal, setTokenVal) {
  container.textContent = '';
  container.appendChild(el('p', 'expiry-history-loading', t('warranties.expiry_history_loading', 'Loading expiry history...')));
  const token = setTokenVal();
  try {
    const entries = await fetchExpiryHistory(warrantyId);
    if (token !== getTokenVal()) return;
    renderExpiryHistoryList(container, entries);
  } catch (error) {
    if (token !== getTokenVal()) return;
    container.textContent = '';
    container.appendChild(
      el('p', 'expiry-history-error', error?.message || t('warranties.expiry_history_load_error', 'Failed to load expiry history.')),
    );
  }
}

export async function openExpiryHistoryModal(warrantyOrId) {
  const dom = ensureModal();
  const warranty = warrantyOrId && typeof warrantyOrId === 'object' ? warrantyOrId : null;
  const warrantyId = warranty ? warranty.id : parseInt(warrantyOrId, 10);
  if (!Number.isFinite(warrantyId)) return;

  if (dom.title) dom.title.textContent = t('warranties.expiry_history_title', 'Expiry History');
  if (dom.subtitle) {
    dom.subtitle.textContent = warranty?.product_name ? String(warranty.product_name) : '';
    dom.subtitle.style.display = dom.subtitle.textContent ? '' : 'none';
  }
  if (dom.closeFooterBtn) dom.closeFooterBtn.textContent = t('actions.close', 'Close');
  dom.modal.classList.add('active');
  await loadHistoryInto(dom.body, warrantyId, () => modalRequestToken, () => ++modalRequestToken);
}

let editExpiryBaseline = null;
let editHistoryRequestToken = 0;

function readCurrentEditExpiryState() {
  const val = (id) => document.getElementById(id)?.value || '';
  const isLifetime = Boolean(document.getElementById('editIsLifetime')?.checked);
  return {
    purchaseDate: val('editPurchaseDate'),
    isLifetime,
    useExact: !isLifetime && Boolean(document.getElementById('editExactDateMethod')?.checked),
    years: parseInt(val('editWarrantyDurationYears') || '0', 10) || 0,
    months: parseInt(val('editWarrantyDurationMonths') || '0', 10) || 0,
    days: parseInt(val('editWarrantyDurationDays') || '0', 10) || 0,
    exactDate: val('editExactExpirationDate'),
  };
}

export function hasEditExpiryChanged() {
  if (!editExpiryBaseline) return false;
  const cur = readCurrentEditExpiryState();
  if (editExpiryBaseline.isLifetime && cur.isLifetime) return false;
  if (editExpiryBaseline.isLifetime !== cur.isLifetime || editExpiryBaseline.useExact !== cur.useExact) return true;
  if (cur.useExact) return cur.exactDate !== editExpiryBaseline.exactDate;
  return (
    cur.purchaseDate !== editExpiryBaseline.purchaseDate ||
    cur.years !== editExpiryBaseline.years ||
    cur.months !== editExpiryBaseline.months ||
    cur.days !== editExpiryBaseline.days
  );
}

export function updateEditExpiryReasonVisibility() {
  const group = document.getElementById('editExpiryChangeReasonGroup');
  if (group) group.style.display = hasEditExpiryChanged() ? 'block' : 'none';
}

export function bindEditExpiryReasonInputs() {
  for (const id of [
    'editPurchaseDate', 'editIsLifetime', 'editDurationMethod', 'editExactDateMethod',
    'editWarrantyDurationYears', 'editWarrantyDurationMonths', 'editWarrantyDurationDays', 'editExactExpirationDate',
  ]) {
    const node = document.getElementById(id);
    if (!node || node._expiryReasonBound) continue;
    node.addEventListener('change', updateEditExpiryReasonVisibility);
    node.addEventListener('input', updateEditExpiryReasonVisibility);
    node._expiryReasonBound = true;
  }
}

export function initEditExpiryTracking(warranty) {
  bindEditExpiryReasonInputs();
  editExpiryBaseline = readCurrentEditExpiryState();
  const reasonInput = document.getElementById('editExpiryChangeReason');
  if (reasonInput) reasonInput.value = '';
  updateEditExpiryReasonVisibility();
  loadEditModalExpiryHistory(warranty);
}

export function getEditExpiryChangeReason() {
  return hasEditExpiryChanged() ? (document.getElementById('editExpiryChangeReason')?.value || '').trim() : '';
}

export async function loadEditModalExpiryHistory(warranty) {
  const section = document.getElementById('editExpiryHistorySection');
  const details = document.getElementById('editExpiryHistoryDetails');
  const summary = document.getElementById('editExpiryHistorySummary');
  const content = document.getElementById('editExpiryHistoryContent');
  if (!section || !content) return;

  const count = Number(warranty?.expiry_change_count) || 0;
  if (!warranty?.id || count <= 0) {
    editHistoryRequestToken += 1;
    section.style.display = 'none';
    if (details) details.open = false;
    content.textContent = '';
    return;
  }
  section.style.display = 'block';
  if (details) details.open = false;
  if (summary) summary.textContent = t('warranties.expiry_history_count_title', 'Expiry History ({{count}})', { count });
  await loadHistoryInto(content, warranty.id, () => editHistoryRequestToken, () => ++editHistoryRequestToken);
}

export function init() {
  if (typeof window !== 'undefined') {
    Object.assign(window, {
      openExpiryHistoryModal,
      closeExpiryHistoryModal,
      fetchExpiryHistory,
      renderExpiryHistoryList,
      initEditExpiryTracking,
      getEditExpiryChangeReason,
      updateEditExpiryReasonVisibility,
    });
  }
}

init();
