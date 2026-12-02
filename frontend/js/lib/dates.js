const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function safeI18n(key, fallback, options) {
	try {
		const res = window?.i18next?.t?.(key, options);
		if (res && res !== key) return res;
	} catch {}
	return fallback;
}

function diffYMD(start, end) {
	let years = end.getFullYear() - start.getFullYear();
	let months = end.getMonth() - start.getMonth();
	let days = end.getDate() - start.getDate();
	if (days < 0) {
		months -= 1;
		days += new Date(end.getFullYear(), end.getMonth(), 0).getDate();
	}
	if (months < 0) {
		years -= 1;
		months += 12;
	}
	return { years, months, days };
}

export function formatDate(value) {
	if (!value) return safeI18n('dates.unknown', 'Unknown');
	const d = value instanceof Date ? value : new Date(value);
	if (Number.isNaN(d.getTime())) return safeI18n('dates.unknown', 'Unknown');
	return `${MONTH_NAMES[d.getUTCMonth()]} ${String(d.getUTCDate()).padStart(2, '0')}, ${d.getUTCFullYear()}`;
}

export function formatDateYYYYMMDD(date) {
	if (!(date instanceof Date) || Number.isNaN(date.getTime())) return 'N/A';
	return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`;
}

export function calculateProductAge(purchaseDate) {
	if (!purchaseDate) return safeI18n('warranties.unknown_age', 'Unknown');
	const purchase = new Date(purchaseDate);
	const now = new Date();
	if (Number.isNaN(purchase.getTime()) || purchase > now) return safeI18n('warranties.unknown_age', 'Unknown');
	const { years, months, days } = diffYMD(purchase, now);
	const parts = [];
	if (years > 0) parts.push(`${years} ${safeI18n('warranties.year', `year${years !== 1 ? 's' : ''}`, { count: years })}`);
	if (months > 0) parts.push(`${months} ${safeI18n('warranties.month', `month${months !== 1 ? 's' : ''}`, { count: months })}`);
	if (days > 0 && years === 0) parts.push(`${days} ${safeI18n('warranties.day', `day${days !== 1 ? 's' : ''}`, { count: days })}`);
	return parts.length ? parts.join(', ') : safeI18n('dates.today', 'Today');
}

export function calculateProductAgeInDays(purchaseDate) {
	if (!purchaseDate) return 0;
	const purchase = new Date(purchaseDate);
	const now = new Date();
	if (Number.isNaN(purchase.getTime()) || purchase > now) return 0;
	return Math.floor((now.getTime() - purchase.getTime()) / 86400000);
}

export function calculateDurationFromDates(startDate, endDate) {
	if (!startDate || !endDate) return null;
	const start = new Date(startDate);
	const end = new Date(endDate);
	if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return null;
	return diffYMD(start, end);
}

export default { formatDate, formatDateYYYYMMDD, calculateProductAge, calculateProductAgeInDays, calculateDurationFromDates };
