import { getWarranties, setWarranties, wasLastLoadedArchived, didLastLoadIncludeArchived, areWarrantiesLoaded, getExpiringSoonDays } from '../store.js';
import { calculateDurationFromDates } from './dates.js';
import { tr } from '../components/ui.js';

function parseDate(value) {
  if (!value) return null;
  const s = String(value);
  if (s.length >= 10 && s[4] === '-' && s[7] === '-') {
    const parsed = new Date(Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10)));
    if (!Number.isNaN(parsed.getTime())) return parsed;
  }
  const fallback = new Date(value);
  return Number.isNaN(fallback.getTime()) ? null : fallback;
}

function buildSearchAndSortFields(p) {
  p._purchaseTs = p.purchaseDate ? p.purchaseDate.getTime() : 0;
  p._expTs = p.is_lifetime ? Infinity : (p.expirationDate ? p.expirationDate.getTime() : 0);
  p._productNameLower = (p.product_name || '').toLowerCase();
  p._vendorLower = (p.vendor || '').trim().toLowerCase();
  p._warrantyTypeLower = (p.warranty_type || '').trim().toLowerCase();

  let tagNames = '';
  if (Array.isArray(p.tags) && p.tags.length) {
    const idSet = new Set();
    const names = [];
    for (const tag of p.tags) {
      if (!tag) continue;
      if (tag.id != null) idSet.add(Number(tag.id));
      if (tag.name) names.push(String(tag.name));
    }
    p._tagIdSet = idSet;
    tagNames = names.join(' ');
  } else {
    p._tagIdSet = null;
  }

  const serialText = Array.isArray(p.serial_numbers) ? p.serial_numbers.filter(Boolean).join(' ') : '';
  p._searchText = [p.product_name || '', tagNames, p.notes || '', p.vendor || '', p.model_number || '', serialText].join('\n').toLowerCase();
}

export function processWarrantyData(warranty, sharedToday = null) {
  if (!warranty || typeof warranty !== 'object') return warranty;
  const p = { ...warranty };
  p.is_archived = Boolean(warranty.__isArchived || warranty.is_archived);
  p.is_voided = Boolean(warranty.is_voided || warranty.voided_at);
  p.product_name = p.product_name || 'Unnamed Product';
  const today = sharedToday || (() => { const d = new Date(); d.setHours(0, 0, 0, 0); return d; })();
  p.purchaseDate = parseDate(p.purchase_date);
  p.expirationDate = parseDate(p.expiration_date);

  if (p.is_lifetime) {
    Object.assign(p, {
      status: 'active',
      statusText: tr('warranties.lifetime', 'Lifetime'),
      daysRemaining: Infinity,
      warranty_duration_years: 0, warranty_duration_months: 0, warranty_duration_days: 0,
      display_duration_years: 0, display_duration_months: 0, display_duration_days: 0,
      original_input_method: 'duration',
    });
  } else if (p.expirationDate && !Number.isNaN(p.expirationDate.getTime())) {
    const e = p.expirationDate;
    const expDay = new Date(e.getUTCFullYear(), e.getUTCMonth(), e.getUTCDate());
    const daysRemaining = Math.round((expDay.getTime() - today.getTime()) / 86400000);
    p.daysRemaining = daysRemaining;
    if (daysRemaining < 0) {
      p.status = 'expired';
      p.statusText = tr('warranties.expired', 'Expired');
    } else {
      p.status = daysRemaining < getExpiringSoonDays() ? 'expiring' : 'active';
      p.statusText = tr('warranties.days_remaining', `${daysRemaining} days remaining`, {
        days: daysRemaining,
        dayText: tr('warranties.day', `day${daysRemaining !== 1 ? 's' : ''}`, { count: daysRemaining }),
      });
    }
    const y = p.warranty_duration_years || 0, m = p.warranty_duration_months || 0, d = p.warranty_duration_days || 0;
    const usedExact = y === 0 && m === 0 && d === 0;
    p.original_input_method = usedExact ? 'exact_date' : 'duration';
    if (usedExact && p.purchaseDate) {
      const iso = (raw, dt) => (typeof raw === 'string' && raw.length >= 10 ? raw.slice(0, 10) : dt.toISOString().split('T')[0]);
      const calc = calculateDurationFromDates(iso(p.purchase_date, p.purchaseDate), iso(p.expiration_date, p.expirationDate));
      if (calc) {
        Object.assign(p, {
          display_duration_years: calc.years, display_duration_months: calc.months, display_duration_days: calc.days,
          warranty_duration_years: 0, warranty_duration_months: 0, warranty_duration_days: 0,
        });
      }
    } else {
      p.display_duration_years = y;
      p.display_duration_months = m;
      p.display_duration_days = d;
    }
  } else {
    p.status = 'unknown';
    p.statusText = tr('warranties.unknown_status', 'Unknown Status');
    p.daysRemaining = null;
  }

  if (p.is_voided) {
    p.status = 'void';
    p.statusText = tr('warranties.void', 'Void');
  }
  buildSearchAndSortFields(p);
  return p;
}

export function processAllWarranties() {
  const warranties = getWarranties();
  if (!Array.isArray(warranties) || !warranties.length) return;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  setWarranties(warranties.map((w) => processWarrantyData(w, today)), {
    warrantiesLoaded: areWarrantiesLoaded(),
    lastLoadedArchived: wasLastLoadedArchived(),
    lastLoadedIncludesArchived: didLastLoadIncludeArchived(),
  });
}

if (typeof window !== 'undefined') {
  window.processWarrantyData = processWarrantyData;
  window.processAllWarranties = processAllWarranties;
}
