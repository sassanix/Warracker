import authService from '../services/authService.js';
import { getUserPreferencePrefix, setUserPreferencePrefix } from '../store.js';

function resolvePreferencePrefix() {
	let prefix = getUserPreferencePrefix();
	if (prefix) return prefix;
	const user = authService.getCurrentUser();
	prefix = user?.is_admin ? 'admin_' : 'user_';
	setUserPreferencePrefix(prefix);
	return prefix;
}

export function getCurrencySymbol() {
	const prefix = resolvePreferencePrefix();
	let symbol = '$';
	const explicit = localStorage.getItem(`${prefix}currencySymbol`);
	if (explicit) return explicit;
	try {
		const prefs = localStorage.getItem(`${prefix}preferences`);
		if (prefs) {
			const parsed = JSON.parse(prefs);
			if (parsed?.currency_symbol) symbol = parsed.currency_symbol;
		}
	} catch (error) {
		console.warn('[currency] Failed to parse preferences', error);
	}
	return symbol;
}

// Precomputed currency maps and cached Intl.NumberFormat (symbol->code map kept for test_currency_symbol_maps.py)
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

const CODE_TO_SYMBOL = {
	USD: '$', EUR: '€', GBP: '£', JPY: '¥', CNY: '¥', INR: '₹', KRW: '₩',
	CHF: 'CHF', CAD: 'C$', AUD: 'A$', SEK: 'kr', NOK: 'kr', DKK: 'kr',
	PLN: 'zł', CZK: 'Kč', HUF: 'Ft', BGN: 'лв', RON: 'lei', HRK: 'kn',
	RUB: '₽', BRL: 'R$', MXN: '$', ARS: '$', CLP: '$', COP: '$',
	PEN: 'S/', VES: 'Bs', ZAR: 'R', EGP: '£', NGN: '₦', KES: 'KSh',
	GHS: '₵', MAD: 'DH', TND: 'DT', AED: 'AED', SAR: 'SR', QAR: 'QR',
	KWD: 'KD', BHD: 'BD', OMR: 'OR', JOD: 'JD', LBP: 'LL', ILS: '₪',
	TRY: '₺', IRR: '﷼', PKR: '₨', BDT: '৳', LKR: 'Rs', NPR: 'Rs',
	BTN: 'Nu', MMK: 'K', THB: '฿', VND: '₫', LAK: '₭', KHR: '៛',
	MYR: 'RM', SGD: 'S$', IDR: 'Rp', PHP: '₱', TWD: 'NT$', HKD: 'HK$',
	MOP: 'MOP', KPW: '₩', MNT: '₮', KZT: '₸', UZS: 'soʻm', TJS: 'SM',
	KGS: 'с', TMT: 'T', AFN: '؋', AMD: '֏', AZN: '₼', GEL: '₾',
	MDL: 'L', UAH: '₴', BYN: 'Br', RSD: 'дин', MKD: 'ден', ALL: 'L',
	BAM: 'KM', ISK: 'kr', FJD: 'FJ$', PGK: 'K', SBD: 'SI$', TOP: 'T$',
	VUV: 'VT', WST: 'WS$', XPF: '₣', NZD: 'NZ$',
};

const CURRENCY_NUMBER_FORMAT = new Intl.NumberFormat(undefined, {
	minimumFractionDigits: 2,
	maximumFractionDigits: 2,
});

const HTML_ESCAPE_MAP = {
	'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
};

let measureCanvasCtx = null;
function measureTextWidthFast(text, font) {
	if (typeof document !== 'undefined') {
		if (!measureCanvasCtx) {
			const canvas = document.createElement('canvas');
			if (canvas && typeof canvas.getContext === 'function') {
				measureCanvasCtx = canvas.getContext('2d');
			}
		}
		if (measureCanvasCtx) {
			measureCanvasCtx.font = font;
			return measureCanvasCtx.measureText(text).width;
		}
	}
	return text.length * 8;
}

export function getCurrencyCode() {
	const prefix = resolvePreferencePrefix();
	const explicit = localStorage.getItem(`${prefix}currencyCode`);
	if (explicit) return explicit;
	const symbol = getCurrencySymbol();
	return map[symbol] || 'USD';
}

export function getCurrencySymbolByCode(code) {
	return CODE_TO_SYMBOL[code] || code;
}

export function getCurrencyPosition() {
	const prefix = resolvePreferencePrefix();
	return localStorage.getItem(`${prefix}currencyPosition`) || 'left';
}

export function formatCurrencyHTML(amount, symbol, position) {
	const num = Number.parseFloat(amount || 0);
	const formatted = CURRENCY_NUMBER_FORMAT.format(Number.isFinite(num) ? num : 0);
	const safeSymbol = String(symbol ?? '').replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
	if (position === 'right') {
		return `<span>${formatted}</span><span class="currency-symbol currency-right">${safeSymbol}</span>`;
	}
	return `<span class="currency-symbol">${safeSymbol}</span><span>${formatted}</span>`;
}

export function setupDynamicCurrencyPosition(input, currencySymbol) {
	if (!input || !currencySymbol) return;
	const updatePosition = () => {
		const wrapper = input.closest('.price-input-wrapper');
		if (!wrapper || !wrapper.classList.contains('currency-right')) return;

		const wrapperWidth = wrapper.offsetWidth;
		if (wrapperWidth === 0) {
			// Modal is hidden: do NOT poll with setTimeout; ResizeObserver/focus
			// will run updatePosition automatically as soon as it becomes visible.
			return;
		}

		const style = window.getComputedStyle(input);
		const text = input.value || input.placeholder || '0.00';
		const textWidth = measureTextWidthFast(text, style.font);
		const paddingLeft = Number.parseInt(style.paddingLeft, 10) || 12;
		const gap = 4;
		const right = Math.max(8, wrapperWidth - paddingLeft - textWidth - gap - 20);
		currencySymbol.style.right = `${right}px`;
	};

	input._updateDynamicCurrencyPosition = updatePosition;
	if (!input._dynamicCurrencyBound) {
		input.addEventListener('input', () => input._updateDynamicCurrencyPosition?.());
		input.addEventListener('focus', () => input._updateDynamicCurrencyPosition?.());
		input.addEventListener('blur', () => input._updateDynamicCurrencyPosition?.());
		const wrapper = input.closest('.price-input-wrapper');
		if (wrapper && typeof ResizeObserver !== 'undefined' && !wrapper._currencyResizeObserver) {
			const ro = new ResizeObserver((entries) => {
				if (entries[0] && entries[0].contentRect.width > 0) {
					input._updateDynamicCurrencyPosition?.();
				}
			});
			ro.observe(wrapper);
			wrapper._currencyResizeObserver = ro;
		}
		input._dynamicCurrencyBound = true;
	}
	requestAnimationFrame(updatePosition);
}

export function updateFormCurrencyPosition(symbol, position) {
	const apply = (wrapperId, symbolId, inputId) => {
		const wrapper = document.getElementById(wrapperId);
		const symbolEl = document.getElementById(symbolId);
		const input = document.getElementById(inputId);
		if (!wrapper || !symbolEl) return;
		symbolEl.textContent = symbol;
		if (position === 'right') {
			wrapper.classList.add('currency-right');
			if (input) setupDynamicCurrencyPosition(input, symbolEl);
		} else {
			wrapper.classList.remove('currency-right');
			symbolEl.style.right = '';
		}
	};
	apply('addPriceInputWrapper', 'addCurrencySymbol', 'purchasePrice');
	apply('editPriceInputWrapper', 'editCurrencySymbol', 'editPurchasePrice');
}

export function updateCurrencySymbols() {
	const symbol = getCurrencySymbol();
	const position = getCurrencyPosition();
	document.querySelectorAll('.currency-symbol').forEach((el) => {
		el.textContent = symbol;
	});
	updateFormCurrencyPosition(symbol, position);
}

let currenciesLoadPromise = null;

export async function loadCurrencies() {
	if (currenciesLoadPromise) {
		return currenciesLoadPromise;
	}
	currenciesLoadPromise = (async () => {
		try {
			const token = authService.getToken() || localStorage.getItem('auth_token');
			if (!token) throw new Error('Authentication required');
			const response = await fetch('/api/currencies', { headers: { Authorization: `Bearer ${token}` } });
			if (!response.ok) throw new Error('Failed to fetch currencies');
			const currencies = await response.json();
			const preferred = getCurrencyCode();

			const applyOptions = (select) => {
				if (!select) return;
				const frag = document.createDocumentFragment();
				for (let i = 0; i < currencies.length; i += 1) {
					const currency = currencies[i];
					const option = document.createElement('option');
					option.value = currency.code;
					option.textContent = `${currency.code} - ${currency.name} (${currency.symbol})`;
					frag.appendChild(option);
				}
				select.innerHTML = '';
				select.appendChild(frag);
			};

			const addSelect = document.getElementById('currency');
			const editSelect = document.getElementById('editCurrency');
			applyOptions(addSelect);
			applyOptions(editSelect);

			if (addSelect && preferred) {
				setTimeout(() => {
					addSelect.value = preferred;
					addSelect.dispatchEvent(new Event('change', { bubbles: true }));
				}, 10);
			}
		} catch (error) {
			console.error('[currency] Failed to load currencies', error);
			const fallback = (select, label) => {
				if (select) {
					select.innerHTML = `<option value="USD">${label}</option>`;
				}
			};
			fallback(document.getElementById('currency'), 'USD - US Dollar ($)');
			fallback(document.getElementById('editCurrency'), 'USD - US Dollar ($)');
		} finally {
			currenciesLoadPromise = null;
		}
	})();
	return currenciesLoadPromise;
}

export default {
	getCurrencySymbol,
	getCurrencyCode,
	getCurrencySymbolByCode,
	getCurrencyPosition,
	formatCurrencyHTML,
	updateCurrencySymbols,
	updateFormCurrencyPosition,
	setupDynamicCurrencyPosition,
	loadCurrencies,
};

