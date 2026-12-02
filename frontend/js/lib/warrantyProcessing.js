import {
  getWarranties,
  setWarranties,
  wasLastLoadedArchived,
  didLastLoadIncludeArchived,
  areWarrantiesLoaded,
  getExpiringSoonDays,
} from '../store.js';
import { calculateDurationFromDates } from './dates.js';

function buildSearchAndSortFields(processed) {
  processed._purchaseTs = processed.purchaseDate ? processed.purchaseDate.getTime() : 0;
  processed._expTs = processed.is_lifetime
    ? Number.POSITIVE_INFINITY
    : (processed.expirationDate ? processed.expirationDate.getTime() : 0);
  processed._productNameLower = (processed.product_name || '').toLowerCase();
  processed._vendorLower = (processed.vendor || '').trim().toLowerCase();
  processed._warrantyTypeLower = (processed.warranty_type || '').trim().toLowerCase();

  let tagNames = '';
  if (Array.isArray(processed.tags) && processed.tags.length) {
    const idSet = new Set();
    const names = [];
    for (let i = 0; i < processed.tags.length; i += 1) {
      const tag = processed.tags[i];
      if (!tag) continue;
      if (tag.id !== undefined && tag.id !== null) idSet.add(Number(tag.id));
      if (tag.name) names.push(String(tag.name));
    }
    processed._tagIdSet = idSet;
    tagNames = names.join(' ');
  } else {
    processed._tagIdSet = null;
  }

  let serialText = '';
  if (Array.isArray(processed.serial_numbers) && processed.serial_numbers.length) {
    serialText = processed.serial_numbers.filter(Boolean).join(' ');
  }

  processed._searchText = [
    processed.product_name || '',
    tagNames,
    processed.notes || '',
    processed.vendor || '',
    processed.model_number || '',
    serialText,
  ].join('\n').toLowerCase();
}

export function processWarrantyData(warranty, sharedToday = null) {
  if (!warranty || typeof warranty !== 'object') return warranty;
  const processed = { ...warranty };
  processed.is_archived = Boolean(warranty.__isArchived || warranty.is_archived);
  processed.is_voided = Boolean(warranty.is_voided || warranty.voided_at);
  processed.product_name = processed.product_name || 'Unnamed Product';

  const today = sharedToday || (() => {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    return d;
  })();

  processed.purchaseDate = parseDate(processed.purchase_date);
  processed.expirationDate = parseDate(processed.expiration_date);

  if (processed.is_lifetime) {
    processed.status = 'active';
    processed.statusText = translate('warranties.lifetime', 'Lifetime');
    processed.daysRemaining = Infinity;
    processed.warranty_duration_years = 0;
    processed.warranty_duration_months = 0;
    processed.warranty_duration_days = 0;
    processed.display_duration_years = 0;
    processed.display_duration_months = 0;
    processed.display_duration_days = 0;
    processed.original_input_method = 'duration';
    if (processed.is_voided) {
      processed.status = 'void';
      processed.statusText = translate('warranties.void', 'Void');
    }
    buildSearchAndSortFields(processed);
    return processed;
  }

  if (processed.expirationDate && !Number.isNaN(processed.expirationDate.getTime())) {
    const expirationOnly = new Date(processed.expirationDate.getTime());
    expirationOnly.setHours(0, 0, 0, 0);
    const timeDiff = expirationOnly.getTime() - today.getTime();
    const daysRemaining = Math.ceil(timeDiff / (1000 * 60 * 60 * 24));
    processed.daysRemaining = daysRemaining;
    const soonThreshold = getExpiringSoonDays();
    if (daysRemaining < 0) {
      processed.status = 'expired';
      processed.statusText = translate('warranties.expired', 'Expired');
    } else if (daysRemaining < soonThreshold) {
      processed.status = 'expiring';
      processed.statusText = translate(
        'warranties.days_remaining',
        `${daysRemaining} days remaining`,
        { days: daysRemaining, dayText: translate('warranties.day', `day${daysRemaining !== 1 ? 's' : ''}`, { count: daysRemaining }) },
      );
    } else {
      processed.status = 'active';
      processed.statusText = translate(
        'warranties.days_remaining',
        `${daysRemaining} days remaining`,
        { days: daysRemaining, dayText: translate('warranties.day', `day${daysRemaining !== 1 ? 's' : ''}`, { count: daysRemaining }) },
      );
    }

    const originalYears = processed.warranty_duration_years || 0;
    const originalMonths = processed.warranty_duration_months || 0;
    const originalDays = processed.warranty_duration_days || 0;
    const usedExactDate = originalYears === 0 && originalMonths === 0 && originalDays === 0;
    processed.original_input_method = usedExactDate ? 'exact_date' : 'duration';

    if (usedExactDate && processed.purchaseDate) {
      const pStr = typeof processed.purchase_date === 'string' && processed.purchase_date.length >= 10
        ? processed.purchase_date.slice(0, 10)
        : processed.purchaseDate.toISOString().split('T')[0];
      const eStr = typeof processed.expiration_date === 'string' && processed.expiration_date.length >= 10
        ? processed.expiration_date.slice(0, 10)
        : processed.expirationDate.toISOString().split('T')[0];
      const calculated = calculateDurationFromDates(pStr, eStr);
      if (calculated) {
        processed.display_duration_years = calculated.years;
        processed.display_duration_months = calculated.months;
        processed.display_duration_days = calculated.days;
        processed.warranty_duration_years = 0;
        processed.warranty_duration_months = 0;
        processed.warranty_duration_days = 0;
      }
    } else {
      processed.display_duration_years = originalYears;
      processed.display_duration_months = originalMonths;
      processed.display_duration_days = originalDays;
    }
  } else {
    processed.status = 'unknown';
    processed.statusText = translate('warranties.unknown_status', 'Unknown Status');
    processed.daysRemaining = null;
  }

  // Void (issue #250) takes precedence over the date-derived status
  if (processed.is_voided) {
    processed.status = 'void';
    processed.statusText = translate('warranties.void', 'Void');
  }

  buildSearchAndSortFields(processed);
  return processed;
}

export function processAllWarranties() {
  const warranties = getWarranties();
  if (!Array.isArray(warranties) || !warranties.length) return;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const processed = warranties.map((warranty) => processWarrantyData(warranty, today));
  setWarranties(processed, {
    warrantiesLoaded: areWarrantiesLoaded(),
    lastLoadedArchived: wasLastLoadedArchived(),
    lastLoadedIncludesArchived: didLastLoadIncludeArchived(),
  });
}

function parseDate(value) {
  if (!value) return null;
  const str = String(value);
  if (str.length >= 10 && str[4] === '-' && str[7] === '-') {
    const year = Number.parseInt(str.slice(0, 4), 10);
    const month = Number.parseInt(str.slice(5, 7), 10) - 1;
    const day = Number.parseInt(str.slice(8, 10), 10);
    const parsed = new Date(Date.UTC(year, month, day));
    if (!Number.isNaN(parsed.getTime())) return parsed;
  }
  const fallback = new Date(value);
  return Number.isNaN(fallback.getTime()) ? null : fallback;
}

function translate(key, fallback, options) {
  try {
    if (window.i18next?.t) {
      const result = window.i18next.t(key, options);
      if (result && result !== key) return result;
    }
  } catch (error) {
    console.warn('[warrantyProcessing] translation failed', key, error);
  }
  return fallback;
}

if (typeof window !== 'undefined') {
  window.processWarrantyData = processWarrantyData;
  window.processAllWarranties = processAllWarranties;
}






