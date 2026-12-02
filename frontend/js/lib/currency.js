import authService from '../services/authService.js';
import { getUserPreferencePrefix, setUserPreferencePrefix } from '../store.js';

function resolvePreferencePrefix() {
	let prefix = getUserPreferencePrefix();
	if (prefix) return prefix;
	prefix = authService.getCurrentUser()?.is_admin ? 'admin_' : 'user_';
	setUserPreferencePrefix(prefix);
	return prefix;
}

export function getCurrencySymbol() {
	const prefix = resolvePreferencePrefix();
	const explicit = localStorage.getItem(`${prefix}currencySymbol`);
	if (explicit) return explicit;
	try {
		const parsed = JSON.parse(localStorage.getItem(`${prefix}preferences`) || 'null');
		if (parsed?.currency_symbol) return parsed.currency_symbol;
	} catch {}
	return '$';
}

const map = {
	'$': 'USD', '€': 'EUR', '£': 'GBP', '¥': 'JPY',
	'₹': 'INR', '₩': 'KRW', 'CHF': 'CHF', 'C$': 'CAD',
	'A$': 'AUD', 'kr': 'SEK', 'zł': 'PLN', 'Kč': 'CZK',
	'Ft': 'HUF', '₽': 'RUB', 'R$': 'BRL', '₪': 'ILS',
	'₺': 'TRY', 'NZ$': 'NZD', 'лв': 'BGN', 'lei': 'RON',
	'kn': 'HRK', 'S/': 'PEN', 'Bs': 'VES', 'R': 'ZAR',
	'₦': 'NGN', 'KSh': 'KES', '₵': 'GHS', 'DH': 'MAD',
	'DT': 'TND', 'AED': 'AED', 'SR': 'SAR', 'QR': 'QAR',
	'KD': 'KWD', 'BD': 'BHD', 'OR': 'OMR', 'JD': 'JOD',
	'LL': 'LBP', '﷼': 'IRR', '₨': 'PKR', '৳': 'BDT',
	'Nu': 'BTN', '฿': 'THB', '₫': 'VND', '₭': 'LAK',
	'៛': 'KHR', 'RM': 'MYR', 'S$': 'SGD', 'Rp': 'IDR',
	'₱': 'PHP', 'NT$': 'TWD', 'HK$': 'HKD', 'MOP': 'MOP',
	'₮': 'MNT', '₸': 'KZT', 'soʻm': 'UZS', 'SM': 'TJS',
	'с': 'KGS', 'T': 'TMT', '؋': 'AFN', '֏': 'AMD',
	'₼': 'AZN', '₾': 'GEL', '₴': 'UAH', 'Br': 'BYN',
	'дин': 'RSD', 'ден': 'MKD', 'KM': 'BAM', 'FJ$': 'FJD',
	'SI$': 'SBD', 'T$': 'TOP', 'VT': 'VUV', 'WS$': 'WST',
	'₣': 'XPF'
};

const CODE_TO_SYMBOL = Object.assign(
	Object.fromEntries(Object.entries(map).map(([s, c]) => [c, s])),
	{
		CNY: '¥', NOK: 'kr', DKK: 'kr', ISK: 'kr', MXN: '$', ARS: '$', CLP: '$', COP: '$',
		EGP: '£', LKR: 'Rs', NPR: 'Rs', MMK: 'K', PGK: 'K', KPW: '₩', MDL: 'L', ALL: 'L',
	},
);

const CURRENCY_NUMBER_FORMAT = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const HTML_ESCAPE_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

let measureCanvasCtx = null;
function measureTextWidthFast(text, font) {
	if (typeof document !== 'undefined') {
		measureCanvasCtx = measureCanvasCtx || document.createElement('canvas')?.getContext?.('2d') || null;
		if (measureCanvasCtx) {
			measureCanvasCtx.font = font;
			return measureCanvasCtx.measureText(text).width;
		}
	}
	return text.length * 8;
}

export function getCurrencyCode() {
	return localStorage.getItem(`${resolvePreferencePrefix()}currencyCode`) || map[getCurrencySymbol()] || 'USD';
}
export const getCurrencySymbolByCode = (code) => CODE_TO_SYMBOL[code] || code;
export const getCurrencyPosition = () => localStorage.getItem(`${resolvePreferencePrefix()}currencyPosition`) || 'left';

export function formatCurrencyHTML(amount, symbol, position) {
	const num = Number.parseFloat(amount || 0);
	const formatted = CURRENCY_NUMBER_FORMAT.format(Number.isFinite(num) ? num : 0);
	const safeSymbol = String(symbol ?? '').replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
	return position === 'right'
		? `<span>${formatted}</span><span class="currency-symbol currency-right">${safeSymbol}</span>`
		: `<span class="currency-symbol">${safeSymbol}</span><span>${formatted}</span>`;
}

export function setupDynamicCurrencyPosition(input, currencySymbol) {
	if (!input || !currencySymbol) return;
	const updatePosition = () => {
		const wrapper = input.closest('.price-input-wrapper');
		if (!wrapper?.classList.contains('currency-right') || wrapper.offsetWidth === 0) return;
		const style = window.getComputedStyle(input);
		const textWidth = measureTextWidthFast(input.value || input.placeholder || '0.00', style.font);
		const paddingLeft = Number.parseInt(style.paddingLeft, 10) || 12;
		currencySymbol.style.right = `${Math.max(8, wrapper.offsetWidth - paddingLeft - textWidth - 24)}px`;
	};
	input._updateDynamicCurrencyPosition = updatePosition;
	if (!input._dynamicCurrencyBound) {
		['input', 'focus', 'blur'].forEach((ev) => input.addEventListener(ev, () => input._updateDynamicCurrencyPosition?.()));
		const wrapper = input.closest('.price-input-wrapper');
		if (wrapper && typeof ResizeObserver !== 'undefined' && !wrapper._currencyResizeObserver) {
			const ro = new ResizeObserver((entries) => { if (entries[0]?.contentRect.width > 0) input._updateDynamicCurrencyPosition?.(); });
			ro.observe(wrapper);
			wrapper._currencyResizeObserver = ro;
		}
		input._dynamicCurrencyBound = true;
	}
	requestAnimationFrame(updatePosition);
}

export function updateFormCurrencyPosition(symbol, position) {
	[['addPriceInputWrapper', 'addCurrencySymbol', 'purchasePrice'], ['editPriceInputWrapper', 'editCurrencySymbol', 'editPurchasePrice']].forEach(([wId, sId, iId]) => {
		const wrapper = document.getElementById(wId);
		const symbolEl = document.getElementById(sId);
		const input = document.getElementById(iId);
		if (!wrapper || !symbolEl) return;
		symbolEl.textContent = symbol;
		wrapper.classList.toggle('currency-right', position === 'right');
		if (position === 'right' && input) setupDynamicCurrencyPosition(input, symbolEl);
		else symbolEl.style.right = '';
	});
}

export function updateCurrencySymbols() {
	const symbol = getCurrencySymbol();
	document.querySelectorAll('.currency-symbol').forEach((el) => { el.textContent = symbol; });
	updateFormCurrencyPosition(symbol, getCurrencyPosition());
}

let currenciesLoadPromise = null;
export async function loadCurrencies() {
	if (currenciesLoadPromise) return currenciesLoadPromise;
	currenciesLoadPromise = (async () => {
		const addSelect = document.getElementById('currency');
		const editSelect = document.getElementById('editCurrency');
		try {
			const token = authService.getToken() || localStorage.getItem('auth_token');
			if (!token) throw new Error('Authentication required');
			const res = await fetch('/api/currencies', { headers: { Authorization: `Bearer ${token}` } });
			if (!res.ok) throw new Error('Failed to fetch currencies');
			const currencies = await res.json();
			const preferred = getCurrencyCode();
			[addSelect, editSelect].forEach((select) => {
				if (!select) return;
				const frag = document.createDocumentFragment();
				currencies.forEach((c) => {
					const opt = document.createElement('option');
					opt.value = c.code;
					opt.textContent = `${c.code} - ${c.name} (${c.symbol})`;
					frag.appendChild(opt);
				});
				select.innerHTML = '';
				select.appendChild(frag);
			});
			if (addSelect && preferred) {
				setTimeout(() => { addSelect.value = preferred; addSelect.dispatchEvent(new Event('change', { bubbles: true })); }, 10);
			}
		} catch (error) {
			console.error('[currency] Failed to load currencies', error);
			[addSelect, editSelect].forEach((s) => { if (s) s.innerHTML = '<option value="USD">USD - US Dollar ($)</option>'; });
		} finally {
			currenciesLoadPromise = null;
		}
	})();
	return currenciesLoadPromise;
}

if (typeof window !== 'undefined') {
	Object.assign(window, { getCurrencySymbol, getCurrencyCode, getCurrencySymbolByCode, getCurrencyPosition, formatCurrencyHTML, updateCurrencySymbols, updateFormCurrencyPosition });
}

export default { getCurrencySymbol, getCurrencyCode, getCurrencySymbolByCode, getCurrencyPosition, formatCurrencyHTML, updateCurrencySymbols, updateFormCurrencyPosition, setupDynamicCurrencyPosition, loadCurrencies };
