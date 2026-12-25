const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function safeI18n(key, fallback, options) {
	try {
		const res = window?.i18next?.t?.(key, options);
		if (res && res !== key) return res;
	} catch {}
	return fallback;
}

const ISO_CALENDAR_RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ]00:00:00(?:\.0+)?)?$/;

function parseCalendarDateParts(value) {
	if (!value) return null;
	if (typeof value === 'string') {
		const m = ISO_CALENDAR_RE.exec(value.trim());
		if (m) {
			const year = Number(m[1]);
			const month = Number(m[2]) - 1;
			const day = Number(m[3]);
			const check = new Date(Date.UTC(year, month, day));
			if (
				!Number.isNaN(check.getTime()) &&
				check.getUTCFullYear() === year &&
				check.getUTCMonth() === month &&
				check.getUTCDate() === day
			) {
				return { year, month, day };
			}
		}
	}
	const parsed = value instanceof Date ? value : new Date(value);
	if (Number.isNaN(parsed.getTime())) return null;
	return {
		year: parsed.getUTCFullYear(),
		month: parsed.getUTCMonth(),
		day: parsed.getUTCDate(),
	};
}

function diffYMDParts(start, end) {
	let years = end.year - start.year;
	let months = end.month - start.month;
	let days = end.day - start.day;
	if (days < 0) {
		months -= 1;
		days += new Date(Date.UTC(end.year, end.month, 0)).getUTCDate();
	}
	if (months < 0) {
		years -= 1;
		months += 12;
	}
	return { years, months, days };
}

export function formatDate(value) {
	const parts = parseCalendarDateParts(value);
	if (!parts) return safeI18n('dates.unknown', 'Unknown');
	return `${MONTH_NAMES[parts.month]} ${String(parts.day).padStart(2, '0')}, ${parts.year}`;
}

export function formatDateYYYYMMDD(date) {
	if (!(date instanceof Date) || Number.isNaN(date.getTime())) return 'N/A';
	return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`;
}

export function calculateProductAge(purchaseDate, now = new Date()) {
	const purchase = parseCalendarDateParts(purchaseDate);
	if (!purchase) return safeI18n('warranties.unknown_age', 'Unknown');
	const ref = now instanceof Date ? now : new Date(now);
	if (Number.isNaN(ref.getTime())) return safeI18n('warranties.unknown_age', 'Unknown');
	const today = { year: ref.getFullYear(), month: ref.getMonth(), day: ref.getDate() };
	if (Date.UTC(purchase.year, purchase.month, purchase.day) > Date.UTC(today.year, today.month, today.day)) {
		return safeI18n('warranties.unknown_age', 'Unknown');
	}
	const { years, months, days } = diffYMDParts(purchase, today);
	const parts = [];
	if (years > 0) parts.push(`${years} ${safeI18n('warranties.year', `year${years !== 1 ? 's' : ''}`, { count: years })}`);
	if (months > 0) parts.push(`${months} ${safeI18n('warranties.month', `month${months !== 1 ? 's' : ''}`, { count: months })}`);
	if (days > 0 && years === 0) parts.push(`${days} ${safeI18n('warranties.day', `day${days !== 1 ? 's' : ''}`, { count: days })}`);
	return parts.length ? parts.join(', ') : safeI18n('dates.today', 'Today');
}

export function calculateProductAgeInDays(purchaseDate, now = new Date()) {
	const purchase = parseCalendarDateParts(purchaseDate);
	if (!purchase) return 0;
	const ref = now instanceof Date ? now : new Date(now);
	if (Number.isNaN(ref.getTime())) return 0;
	const purchaseUtc = Date.UTC(purchase.year, purchase.month, purchase.day);
	const todayUtc = Date.UTC(ref.getFullYear(), ref.getMonth(), ref.getDate());
	if (purchaseUtc > todayUtc) return 0;
	return Math.round((todayUtc - purchaseUtc) / 86400000);
}

export function calculateDurationFromDates(startDate, endDate) {
	const start = parseCalendarDateParts(startDate);
	const end = parseCalendarDateParts(endDate);
	if (!start || !end) return null;
	return diffYMDParts(start, end);
}

export default { formatDate, formatDateYYYYMMDD, calculateProductAge, calculateProductAgeInDays, calculateDurationFromDates };
