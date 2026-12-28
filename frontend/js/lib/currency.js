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

export function setupDynamicCurrencyPosition(_input, currencySymbol) {
	// Layout is handled in-flow by .price-input-wrapper CSS flex rules;
	// clear any stale inline offsets so left/right positioning never overlaps digits.
	if (currencySymbol?.style) {
		currencySymbol.style.right = '';
		currencySymbol.style.left = '';
	}
}

export function resolveFormCurrencySymbol(selectEl) {
	const code = selectEl?.value || '';
	const preferredCode = getCurrencyCode();
	if (!code || code === preferredCode) return getCurrencySymbol();
	const selectedOpt = selectEl?.selectedOptions?.[0];
	return selectedOpt?.dataset?.symbol || getCurrencySymbolByCode(code) || getCurrencySymbol();
}

export function updatePriceInputCurrency(wrapperId, symbolId, symbol, position = getCurrencyPosition()) {
	const wrapper = document.getElementById(wrapperId);
	const symbolEl = document.getElementById(symbolId);
	if (!wrapper || !symbolEl) return;
	symbolEl.textContent = symbol;
	symbolEl.style.right = '';
	symbolEl.style.left = '';
	wrapper.classList.toggle('currency-right', position === 'right');
}

export function updateFormCurrencyPosition(symbol, position) {
	updatePriceInputCurrency('addPriceInputWrapper', 'addCurrencySymbol', symbol, position);
	updatePriceInputCurrency('editPriceInputWrapper', 'editCurrencySymbol', symbol, position);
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
					opt.dataset.symbol = c.symbol || c.code;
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
			[addSelect, editSelect].forEach((s) => { if (s) s.innerHTML = '<option value="USD" data-symbol="$">USD - US Dollar ($)</option>'; });
		} finally {
			currenciesLoadPromise = null;
		}
	})();
	return currenciesLoadPromise;
}

if (typeof window !== 'undefined') {
	Object.assign(window, { getCurrencySymbol, getCurrencyCode, getCurrencySymbolByCode, getCurrencyPosition, formatCurrencyHTML, updateCurrencySymbols, updateFormCurrencyPosition, updatePriceInputCurrency, resolveFormCurrencySymbol });
}

export default { getCurrencySymbol, getCurrencyCode, getCurrencySymbolByCode, getCurrencyPosition, formatCurrencyHTML, updateCurrencySymbols, updateFormCurrencyPosition, updatePriceInputCurrency, resolveFormCurrencySymbol, setupDynamicCurrencyPosition, loadCurrencies };
