import authService from './services/authService.js';
import { getUserPreferences } from './services/apiService.js';
import { initializeTheme, bindThemeToggle, saveThemePreference } from './lib/theme.js';
import { loadCurrencies, updateCurrencySymbols, updateFormCurrencyPosition, getCurrencySymbol, getCurrencyPosition } from './lib/currency.js';
import { initPaperlessIntegration } from './components/paperless.js';
import { getUserPreferencePrefix, setUserPreferencePrefix, setExpiringSoonDays, getCurrentView } from './store.js';

let paperlessInitialized = false;
let currenciesLoaded = false;
let bootstrapInitialized = false;
let storageSyncBound = false;

function resolvePrefix() {
	const user = authService.getCurrentUser?.();
	if (user && typeof user.is_admin === 'boolean') {
		const prefix = user.is_admin ? 'admin_' : 'user_';
		if (getUserPreferencePrefix() !== prefix) setUserPreferencePrefix(prefix);
		return prefix;
	}
	return getUserPreferencePrefix() || 'user_';
}

export async function loadAndApplyUserPreferences(isAuthenticated) {
	const prefix = resolvePrefix();
	const storedExp = parseInt(localStorage.getItem(`${prefix}expiringSoonDays`), 10);
	if (!Number.isNaN(storedExp)) setExpiringSoonDays(storedExp);

	const ensureDefaults = () => {
		if (!localStorage.getItem('dateFormat')) localStorage.setItem('dateFormat', 'MDY');
		if (!localStorage.getItem(`${prefix}currencySymbol`)) localStorage.setItem(`${prefix}currencySymbol`, '$');
	};

	if (!isAuthenticated || !authService.getToken()) {
		ensureDefaults();
		return;
	}

	try {
		if (!window._warrackerUserPrefsPromise) {
			window._warrackerUserPrefsPromise = getUserPreferences().catch(() => {
				window._warrackerUserPrefsPromise = null;
				return null;
			});
		}
		const apiPrefs = await window._warrackerUserPrefsPromise;
		if (!apiPrefs) {
			ensureDefaults();
			return;
		}
		if (apiPrefs.currency_symbol) localStorage.setItem(`${prefix}currencySymbol`, apiPrefs.currency_symbol);
		if (apiPrefs.currency_position) localStorage.setItem(`${prefix}currencyPosition`, apiPrefs.currency_position);
		if (apiPrefs.default_view) localStorage.setItem(`${prefix}defaultView`, apiPrefs.default_view);
		if (apiPrefs.theme) await saveThemePreference(apiPrefs.theme === 'dark', false);
		if (apiPrefs.saved_filters) localStorage.setItem(`${prefix}warrantyFilters`, JSON.stringify(apiPrefs.saved_filters));
		if (apiPrefs.expiring_soon_days !== undefined) {
			localStorage.setItem(`${prefix}expiringSoonDays`, String(apiPrefs.expiring_soon_days));
			setExpiringSoonDays(apiPrefs.expiring_soon_days);
		}
		if (apiPrefs.date_format) localStorage.setItem('dateFormat', apiPrefs.date_format);
	} catch {
		ensureDefaults();
	}
}

function bindStorageSync() {
	if (storageSyncBound) return;
	storageSyncBound = true;
	window.addEventListener('storage', (e) => {
		const prefix = resolvePrefix();
		const viewKeys = [`${prefix}defaultView`, 'viewPreference', `${prefix}warrantyView`, `${prefix}viewPreference`];
		if (viewKeys.includes(e.key) && e.newValue && e.newValue !== getCurrentView()) {
			window.warrantyListController?.switchView?.(e.newValue, false);
		} else if (e.key === 'dateFormat' && e.newValue && document.getElementById('warrantiesList')) {
			window.warrantyListController?.applyFilters?.();
		} else if ((e.key === `${prefix}currencySymbol` || e.key === `${prefix}preferences`) && e.newValue) {
			updateCurrencySymbols();
			if (document.getElementById('warrantiesList')) window.warrantyListController?.applyFilters?.();
		} else if (e.key === `${prefix}currencyPosition`) {
			updateFormCurrencyPosition(getCurrencySymbol(), getCurrencyPosition());
			if (document.getElementById('warrantiesList')) window.warrantyListController?.applyFilters?.();
		} else if (e.key === `${prefix}expiringSoonDays`) {
			const days = parseInt(e.newValue, 10);
			if (!Number.isNaN(days)) setExpiringSoonDays(days);
		}
	});
}

function registerServiceWorker() {
	if (!('serviceWorker' in navigator)) return;
	const register = () => {
		navigator.serviceWorker.register('./sw.js').catch((err) => console.error('[bootstrap] SW failed:', err));
	};
	if (document.readyState === 'complete') register();
	else window.addEventListener('load', register, { once: true });
}

function handleAuthState(event) {
	const isAuthenticated = Boolean(event.detail?.isAuthenticated);
	loadAndApplyUserPreferences(isAuthenticated);
	if (isAuthenticated) {
		if (!currenciesLoaded) {
			currenciesLoaded = true;
			loadCurrencies().catch((err) => console.error('[bootstrap] Failed to load currencies', err));
		}
		if (!paperlessInitialized) {
			paperlessInitialized = true;
			initPaperlessIntegration().catch((err) => console.error('[bootstrap] Failed to init paperless', err));
		}
	}
}

export function initBootstrap() {
	if (bootstrapInitialized) return;
	bootstrapInitialized = true;
	bindStorageSync();
	window.addEventListener('authStateReady', handleAuthState);
	authService.initAuth();
	const initDom = () => {
		initializeTheme();
		bindThemeToggle();
		registerServiceWorker();
	};
	if (!document.readyState || document.readyState === 'loading') {
		document.addEventListener('DOMContentLoaded', initDom, { once: true });
	} else {
		initDom();
	}
}

export default { initBootstrap };
