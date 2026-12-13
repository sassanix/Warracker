const $ = (id) => document.getElementById(id);

function tSettings(key, fallback, opts) {
    try {
        if (window.i18next && typeof window.i18next.t === 'function' && window.i18next.isInitialized) {
            const translated = opts ? window.i18next.t(key, opts) : window.i18next.t(key);
            if (translated && translated !== key) return translated;
        }
        if (window.i18n && typeof window.i18n.t === 'function') {
            const translated = opts ? window.i18n.t(key, opts) : window.i18n.t(key);
            if (translated && translated !== key) return translated;
        }
    } catch (_) {}
    return fallback;
}

function setDynamicText(element, text) {
    if (!element) return;
    element.removeAttribute('data-i18n');
    element.textContent = text;
}

function escapeHtmlSafe(text) {
    if (typeof text !== 'string') return text;
    const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
    return text.replace(/[&<>"']/g, m => map[m]);
}

function getAuthToken() {
    return (window.auth && typeof window.auth.getToken === 'function' && window.auth.getToken())
        || localStorage.getItem('auth_token');
}

async function apiFetch(url, opts = {}) {
    const token = getAuthToken();
    const isFormData = typeof FormData !== 'undefined' && opts.body instanceof FormData;
    const headers = {
        'Authorization': `Bearer ${token}`,
        ...(isFormData || opts.skipJsonHeader ? {} : { 'Content-Type': 'application/json' }),
        ...(opts.headers || {})
    };
    const body = (opts.body !== undefined && !isFormData && typeof opts.body !== 'string')
        ? JSON.stringify(opts.body)
        : opts.body;
    const response = await fetch(url, { method: opts.method || 'GET', headers, body });
    const data = await response.json().catch(() => null);
    return { ok: response.ok, status: response.status, statusText: response.statusText, data };
}

// Coalesced GET request caches to prevent redundant API storms on settings load
const _SETTINGS_CACHE_TTL_MS = 2000;
function createTimedCache(fetcher, shouldCache) {
    let state = { promise: null, data: null, expiresAt: 0 };
    return {
        invalidate() { state = { promise: null, data: null, expiresAt: 0 }; },
        get(force = false) {
            if (!force && state.data !== null && Date.now() < state.expiresAt) return Promise.resolve(state.data);
            if (!force && state.promise) return state.promise;
            const promise = fetcher().then((result) => {
                if (shouldCache(result)) {
                    state = { promise: null, data: result, expiresAt: Date.now() + _SETTINGS_CACHE_TTL_MS };
                } else {
                    state.promise = null;
                }
                return result;
            }).catch((err) => {
                state.promise = null;
                throw err;
            });
            state.promise = promise;
            return promise;
        }
    };
}

const _adminSettingsStore = createTimedCache(
    () => apiFetch('/api/admin/settings'),
    (res) => res.ok || res.status === 403
);
const _userPrefsStore = createTimedCache(
    async () => {
        const res = await apiFetch('/api/auth/preferences');
        return res.ok ? res.data : null;
    },
    (data) => data !== null
);
const _appriseStatusStore = createTimedCache(
    () => apiFetch('/api/admin/apprise/status'),
    (res) => res.ok || res.status === 403 || res.status === 503
);
let _timezonesPromise = null;

function invalidateAdminSettingsCache() { _adminSettingsStore.invalidate(); }
function invalidateAppriseStatusCache() { _appriseStatusStore.invalidate(); }
function fetchAdminSettingsCached(force = false) { return _adminSettingsStore.get(force); }
function fetchUserPreferencesCached(force = false) { return _userPrefsStore.get(force); }
function fetchAppriseStatusCached(force = false) { return _appriseStatusStore.get(force); }

function fetchTimezonesCached() {
    if (_timezonesPromise) return _timezonesPromise;
    _timezonesPromise = apiFetch('/api/timezones')
        .then((res) => {
            if (!res.ok) throw new Error('Failed to load timezones');
            return res.data;
        })
        .catch((err) => {
            _timezonesPromise = null;
            throw err;
        });
    return _timezonesPromise;
}

// DOM Elements
const darkModeToggle = $('darkModeToggle');
const darkModeToggleSetting = $('darkModeToggleSetting');
const languageSelect = $('languageSelect');
const defaultViewSelect = $('defaultView');
const expiringSoonDaysInput = $('expiringSoonDays');
const notificationChannel = $('notificationChannel');
const notificationFrequencySelect = $('notificationFrequency');
const notificationTimeInput = $('notificationTime');
const timezoneSelect = $('timezone');
const saveProfileBtn = $('saveProfileBtn');
const savePreferencesBtn = $('savePreferencesBtn');
const saveNotificationSettingsBtn = $('saveNotificationSettingsBtn');
const changePasswordBtn = $('changePasswordBtn');
const emailSettingsContainer = $('emailSettingsContainer');
const userAppriseSettingsContainer = $('userAppriseSettingsContainer');
const passwordChangeForm = $('passwordChangeForm');
const savePasswordBtn = $('savePasswordBtn');
const cancelPasswordBtn = $('cancelPasswordBtn');
const deleteAccountBtn = $('deleteAccountBtn');
const deleteAccountModal = $('deleteAccountModal');
const deleteConfirmInput = $('deleteConfirmInput');
const confirmDeleteAccountBtn = $('confirmDeleteAccountBtn');
const passwordSuccessModal = $('passwordSuccessModal');
const loadingContainer = $('loadingContainer');
const toastContainer = $('toastContainer');
const usersTableBody = $('usersTableBody');

const editUserModal = $('editUserModal');
const editUserId = $('editUserId');
const editUsername = $('editUsername');
const editEmail = $('editEmail');
const editUserActive = $('editUserActive');
const editUserAdmin = $('editUserAdmin');

const firstNameInput = $('firstName');
const lastNameInput = $('lastName');
const emailInput = $('email');
const profilePasswordGroup = $('profilePasswordGroup');
const profileCurrentPasswordInput = $('profileCurrentPassword');
const currentPasswordInput = $('currentPassword');
const newPasswordInput = $('newPassword');
const confirmPasswordInput = $('confirmPassword');

const adminSection = $('adminSection');
const oidcEnabledToggle = $('oidcEnabled');
const oidcOnlyModeToggle = $('oidcOnlyMode');
const oidcSkipLoginToggle = $('oidcSkipLoginScreen');
const oidcProviderNameInput = $('oidcProviderName');
const oidcClientIdInput = $('oidcClientId');
const oidcClientSecretInput = $('oidcClientSecret');
const oidcIssuerUrlInput = $('oidcIssuerUrl');
const oidcScopeInput = $('oidcScope');
const oidcAdminGroupInput = $('oidcAdminGroup');
const oidcRestartMessage = $('oidcRestartMessage');

const appriseEnabledToggle = $('appriseEnabled');
const appriseNotificationModeSelect = $('appriseNotificationMode');
const appriseModeDescription = $('appriseModeDescription');
const appriseWarrantyScopeSelect = $('appriseWarrantyScope');
const appriseScopeDescription = $('appriseScopeDescription');
const appriseUrlsTextarea = $('appriseUrls');
const appriseExpirationDaysInput = $('appriseExpirationDays');
const appriseNotificationFrequency = $('appriseNotificationFrequency');
const userAppriseNotificationTimeInput = $('userAppriseNotificationTime');
const userAppriseTimezoneSelect = $('userAppriseTimezone');
const userAppriseNotificationFrequency = $('userAppriseNotificationFrequency');
const appriseTitlePrefixInput = $('appriseTitlePrefix');
const appriseTestUrlInput = $('appriseTestUrl');
const appriseStatusBadge = $('appriseStatusBadge');
const appriseUrlsCount = $('appriseUrlsCount');
const currentAppriseExpirationDays = $('currentAppriseExpirationDays');
const appriseNotAvailable = $('appriseNotAvailable');

const currencySymbolSelect = $('currencySymbolSelect');
const currencySymbolCustom = $('currencySymbolCustom');
const currencyPositionSelect = $('currencyPositionSelect');
const dateFormatSelect = $('dateFormat');

const paperlessEnabledToggle = $('paperlessEnabled');
const paperlessUrlInput = $('paperlessUrl');
const paperlessApiTokenInput = $('paperlessApiToken');
const paperlessViewInAppToggle = $('paperlessViewInApp');
const paperlessStrictOwnershipToggle = $('paperlessStrictOwnership');
const paperlessSettingsContainer = $('paperlessSettingsContainer');
const paperlessConnectionStatus = $('paperlessConnectionStatus');
const deleteAccountPasswordGroup = $('deleteAccountPasswordGroup');
const deleteAccountPasswordInput = $('deleteAccountPassword');

let globalCurrenciesData = [];
let isLoadingPreferences = false;
let isDeletingUser = false;
let _appriseListenersBound = false;

function showLoading() {
    if (loadingContainer) loadingContainer.style.display = 'flex';
}

function hideLoading() {
    if (loadingContainer) loadingContainer.style.display = 'none';
}

function showToast(message, type = 'info', duration = 5000) {
    if (!toastContainer) return null;
    const iconMap = {
        success: 'fas fa-check-circle',
        error: 'fas fa-exclamation-circle',
        warning: 'fas fa-exclamation-triangle'
    };
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    const icon = document.createElement('i');
    icon.className = iconMap[type] || 'fas fa-info-circle';
    const messageSpan = document.createElement('span');
    messageSpan.textContent = message;
    toast.append(icon, messageSpan);
    toastContainer.appendChild(toast);

    toast.remove = () => {
        toast.classList.add('toast-fade-out');
        setTimeout(() => { if (toast.parentNode) toast.parentNode.removeChild(toast); }, 300);
    };
    if (duration > 0) setTimeout(() => toast.remove(), duration);
    return toast;
}

function getUserType() {
    try {
        const userInfo = JSON.parse(localStorage.getItem('user_info') || '{}');
        return userInfo.is_admin === true ? 'admin' : 'user';
    } catch (e) {
        console.error('Error determining user type:', e);
        return 'user';
    }
}

function getPreferenceKeyPrefix() {
    return getUserType() === 'admin' ? 'admin_' : 'user_';
}

// Resolve either a currency code (e.g. 'USD') or symbol (e.g. '$') to an <option> value.
const resolveCurrencyOptionValue = (codeOrSymbol) => {
    if (!codeOrSymbol || !currencySymbolSelect) return null;
    const raw = String(codeOrSymbol).trim();
    if (!raw) return null;
    const options = Array.from(currencySymbolSelect.options);
    const byCode = options.find(opt => opt.value !== 'other' && opt.value === raw);
    if (byCode) return byCode.value;
    const sharedDefaults = { '$': 'USD', '£': 'GBP', '¥': 'JPY', '₩': 'KRW', 'kr': 'SEK' };
    const sharedCode = sharedDefaults[raw];
    if (sharedCode && options.some(opt => opt.value === sharedCode)) return sharedCode;
    const bySymbol = globalCurrenciesData.find(c => c.symbol === raw);
    if (bySymbol && options.some(opt => opt.value === bySymbol.code)) return bySymbol.code;
    return null;
};

async function loadCurrenciesForSettings() {
    try {
        const res = await apiFetch('/api/currencies');
        if (!res.ok || !Array.isArray(res.data)) throw new Error('Failed to fetch currencies');
        globalCurrenciesData = res.data;
        if (!currencySymbolSelect) return;

        const frag = document.createDocumentFragment();
        res.data.forEach(currency => {
            const option = document.createElement('option');
            option.value = currency.code;
            option.textContent = `${currency.symbol} (${currency.code} - ${currency.name})`;
            frag.appendChild(option);
        });
        const otherOpt = document.createElement('option');
        otherOpt.value = 'other';
        otherOpt.textContent = 'Other...';
        frag.appendChild(otherOpt);
        currencySymbolSelect.innerHTML = '';
        currencySymbolSelect.appendChild(frag);
    } catch (error) {
        console.error('Error loading currencies for settings:', error);
        if (currencySymbolSelect) {
            currencySymbolSelect.innerHTML = '<option value="$">$ (USD - US Dollar)</option>'
                + '<option value="€">€ (EUR - Euro)</option>'
                + '<option value="£">£ (GBP - British Pound)</option>'
                + '<option value="¥">¥ (JPY - Japanese Yen)</option>'
                + '<option value="other">Other...</option>';
        }
    }
}

function initLanguageSelector() {
    if (!languageSelect || languageSelect.hasAttribute('data-initialized')) return;
    languageSelect.value = window.i18n?.getCurrentLanguage?.() || 'en';
    languageSelect.setAttribute('data-initialized', 'true');
    languageSelect.addEventListener('change', async function() {
        if (!window.i18n?.changeLanguage) {
            showToast(tSettings('messages.language_system_not_ready', 'Language system not ready. Please try again.'), 'error');
            return;
        }
        try {
            showToast(tSettings('messages.changing_language', 'Changing language...'), 'info');
            await window.i18n.changeLanguage(this.value);
            showToast(window.t?.('messages.saved') || 'Language changed successfully', 'success');
            setTimeout(() => window.location.reload(), 1000);
        } catch (error) {
            console.error('Failed to change language:', error);
            showToast(window.t?.('messages.error') || 'Failed to change language', 'error');
        }
    });
}

function initLanguageSelectorWhenReady() {
    if (window.i18n?.getCurrentLanguage) {
        initLanguageSelector();
        return;
    }
    window.addEventListener('i18nReady', () => setTimeout(initLanguageSelector, 100), { once: true });
    setTimeout(() => {
        if (window.i18n?.getCurrentLanguage) initLanguageSelector();
    }, 2000);
}

function setTheme(isDark) {
    const theme = isDark ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', theme);
    document.body.classList.toggle('dark-mode', isDark);
    localStorage.setItem('darkMode', isDark);
    if (darkModeToggle) darkModeToggle.checked = isDark;
    if (darkModeToggleSetting) darkModeToggleSetting.checked = isDark;
    try {
        const userPrefs = JSON.parse(localStorage.getItem('user_preferences') || '{}');
        userPrefs.theme = theme;
        localStorage.setItem('user_preferences', JSON.stringify(userPrefs));
    } catch (e) {
        console.error('Error updating theme in user_preferences:', e);
    }
}

function initDarkModeToggle() {
    const isDarkMode = localStorage.getItem('darkMode') === 'true';
    document.documentElement.setAttribute('data-theme', isDarkMode ? 'dark' : 'light');
    document.body.classList.toggle('dark-mode', isDarkMode);
    if (darkModeToggle) darkModeToggle.checked = isDarkMode;
    if (darkModeToggleSetting) darkModeToggleSetting.checked = isDarkMode;

    const handleToggle = async (checked) => {
        setTheme(checked);
        if (!window.auth?.isAuthenticated?.()) return;
        try {
            const prefs = JSON.parse(localStorage.getItem('user_preferences') || '{}');
            prefs.theme = checked ? 'dark' : 'light';
            await apiFetch('/api/auth/preferences', { method: 'PUT', body: prefs });
        } catch (e) {
            console.warn('Failed to save dark mode to backend:', e);
        }
    };
    if (darkModeToggle) darkModeToggle.onchange = function() { handleToggle(this.checked); };
    if (darkModeToggleSetting) darkModeToggleSetting.onchange = function() { handleToggle(this.checked); };
}

document.addEventListener('DOMContentLoaded', () => {
    initLanguageSelectorWhenReady();
    setupEventListeners();
    window.deleteUser = deleteUser;
    initDarkModeToggle();
    if (window.auth?.onLogout) window.auth.onLogout(() => localStorage.removeItem('darkMode'));

    loadUserData();
    loadTimezones().then(() => loadPreferences()).catch(err => {
        console.error('Error loading timezones/prefs:', err);
        loadPreferences();
    });
    initModals();
    initCollapsibleCards();
    setupAppriseEventListeners();

    const currentUser = window.auth?.getCurrentUser?.();
    if (currentUser?.is_admin) {
        loadSiteSettings();
        loadAppriseSettings();
        loadPaperlessSettings();
        if (currentUser.is_owner) {
            setTimeout(() => {
                const ownershipSection = $('ownershipSection');
                if (ownershipSection) ownershipSection.style.display = 'block';
            }, 500);
        }
    }
});

// ============================
// Audit Trail
// ============================

async function loadAndDisplayAuditTrail() {
    const displayArea = $('auditTrailDisplay');
    const loadingIndicator = $('auditTrailLoading');
    const table = $('auditTrailTable');
    const tableBody = $('auditTrailTableBody');
    if (!displayArea || !loadingIndicator || !table || !tableBody) return;

    displayArea.style.display = 'block';
    loadingIndicator.style.display = 'block';
    table.style.display = 'none';
    tableBody.innerHTML = '';

    try {
        const res = await apiFetch('/api/admin/audit-trail?limit=200');
        if (!res.ok) throw new Error('Failed to fetch audit log');
        renderAuditTrail(res.data);
    } catch (error) {
        console.error('Error loading audit trail:', error);
        loadingIndicator.textContent = 'Error loading audit trail.';
    }
}

function renderAuditTrail(logs) {
    const loadingIndicator = $('auditTrailLoading');
    const table = $('auditTrailTable');
    const tableBody = $('auditTrailTableBody');
    loadingIndicator.style.display = 'none';

    if (!Array.isArray(logs) || logs.length === 0) {
        tableBody.innerHTML = '<tr><td colspan="4" style="text-align: center;">No audit records found.</td></tr>';
    } else {
        logs.forEach(log => {
            const row = tableBody.insertRow();
            const timestamp = log.timestamp ? new Date(log.timestamp).toLocaleString() : '';
            const details = log.details ? escapeHtmlSafe(log.details) : 'N/A';
            row.innerHTML = `
                <td title='${escapeHtmlSafe(log.ip_address || '')}'>${escapeHtmlSafe(timestamp)}</td>
                <td>${escapeHtmlSafe(log.username || 'System')}</td>
                <td><span class='badge'>${escapeHtmlSafe(log.action || '')}</span></td>
                <td style='white-space: pre-wrap; word-break: break-word;'>${details}</td>
            `;
        });
    }
    table.style.display = 'table';
}

// ============================
// User Profile & Preferences
// ============================

async function loadUserData() {
    showLoading();
    const userNameDisplay = $('currentUserNameDisplay');
    const userEmailDisplay = $('currentUserEmailDisplay');

    const applyOidcProfileUi = (user) => {
        if (!user?.oidc_managed) return;
        if (firstNameInput) firstNameInput.disabled = true;
        if (lastNameInput) lastNameInput.disabled = true;
        if (emailInput) emailInput.disabled = true;
        if (saveProfileBtn) saveProfileBtn.style.display = 'none';
        const desc = document.querySelector('#currentUserInfoDisplay > p > strong');
        if (desc) {
            desc.setAttribute('data-i18n', 'settings.current_user_oidc');
            desc.textContent = 'OIDC managed profile for:';
        }
        const securitySection = $('securitySection');
        if (securitySection) securitySection.style.display = 'none';
    };

    const formatDisplayName = (u) => (u.first_name && u.last_name ? `${u.first_name} ${u.last_name}` : (u.username || 'User'));

    try {
        const currentUser = window.auth.getCurrentUser();
        if (currentUser) {
            if (firstNameInput) firstNameInput.value = currentUser.first_name || '';
            if (lastNameInput) lastNameInput.value = currentUser.last_name || '';
            if (emailInput) emailInput.value = currentUser.email || '';
            const displayName = formatDisplayName(currentUser);
            setDynamicText(userNameDisplay, displayName);
            setDynamicText(userEmailDisplay, currentUser.email || 'N/A');
            applyOidcProfileUi(currentUser);
        }

        try {
            const res = await apiFetch('/api/auth/user');
            if (res.ok && res.data) {
                const userData = res.data;
                if (firstNameInput) firstNameInput.value = userData.first_name || '';
                if (lastNameInput) lastNameInput.value = userData.last_name || '';
                if (emailInput) emailInput.value = userData.email || '';
                const displayName = formatDisplayName(userData);
                setDynamicText(userNameDisplay, displayName);
                setDynamicText(userEmailDisplay, userData.email || 'N/A');
                applyOidcProfileUi(userData);

                if (userData.is_admin) {
                    if (adminSection) {
                        adminSection.style.display = 'block';
                        if (usersTableBody) loadUsers();
                        if ($('registrationEnabled') || $('oidcEnabled')) {
                            loadSiteSettings();
                            loadPaperlessSettings();
                        }
                    }
                } else if (adminSection) {
                    adminSection.style.display = 'none';
                }

                const existing = window.auth.getCurrentUser();
                const last_name = userData.last_name;
                const first_name = last_name ? userData.first_name : '';
                const updatedUser = {
                    ...(existing || {}),
                    first_name,
                    last_name,
                    email: existing ? existing.email : userData.email,
                    username: existing ? existing.username : userData.username,
                    is_admin: existing ? existing.is_admin : userData.is_admin,
                    id: existing ? existing.id : userData.id,
                    ...(typeof userData.oidc_managed === 'boolean' ? { oidc_managed: userData.oidc_managed } : {})
                };
                const updatedJson = JSON.stringify(updatedUser);
                if (JSON.stringify(existing) !== updatedJson) localStorage.setItem('user_info', updatedJson);
            } else if (!currentUser) {
                showToast(res.data?.message || tSettings('messages.failed_to_load_fresh_user_data', 'Failed to load fresh user data'), 'warning');
            }
        } catch (apiError) {
            console.warn('API error, using localStorage data:', apiError);
            if (!currentUser) {
                showToast(tSettings('messages.could_not_connect_fetch_user_data', 'Could not connect to fetch user data. Displaying cached info.'), 'warning');
            }
        }
    } catch (error) {
        console.error('Error loading user data:', error);
        showToast(tSettings('messages.failed_load_user_data', 'Failed to load user data. Please try again.'), 'error');
        setDynamicText(userNameDisplay, 'Error');
        setDynamicText(userEmailDisplay, 'Error');
    } finally {
        hideLoading();
    }
}

function syncLanguageFromPreference(lang) {
    if (!languageSelect || !lang) return;
    if (!Array.from(languageSelect.options).some(opt => opt.value === lang)) return;
    languageSelect.value = lang;
    if (window.i18n?.changeLanguage && window.i18n?.getCurrentLanguage && lang !== window.i18n.getCurrentLanguage()) {
        window.i18n.changeLanguage(lang).catch(err => console.error('Failed to change language from preference:', err));
    }
}

async function loadPreferences() {
    if (isLoadingPreferences) return;
    isLoadingPreferences = true;
    const prefix = getPreferenceKeyPrefix();
    let apiPrefs = null;

    try {
        if (window.auth?.isAuthenticated?.()) {
            try {
                apiPrefs = await fetchUserPreferencesCached();
            } catch (e) {
                console.warn('Failed to load preferences from backend:', e);
            }
        }

        const isDark = apiPrefs?.theme ? apiPrefs.theme === 'dark' : localStorage.getItem('darkMode') === 'true';
        setTheme(isDark);

        if (dateFormatSelect) dateFormatSelect.value = localStorage.getItem('dateFormat') || 'MDY';
        if (defaultViewSelect) defaultViewSelect.value = localStorage.getItem(`${prefix}defaultView`) || 'grid';
        if (currencyPositionSelect) currencyPositionSelect.value = localStorage.getItem(`${prefix}currencyPosition`) || 'left';
        if (expiringSoonDaysInput) expiringSoonDaysInput.value = localStorage.getItem(`${prefix}expiringSoonDays`) || 30;
        if (paperlessViewInAppToggle) paperlessViewInAppToggle.checked = localStorage.getItem(`${prefix}paperlessViewInApp`) === 'true';

        await loadCurrenciesForSettings();

        const storedCurrency = localStorage.getItem(`${prefix}currencyCode`) || localStorage.getItem(`${prefix}currencySymbol`);
        if (currencySymbolSelect) {
            if (storedCurrency) {
                const resolvedCode = resolveCurrencyOptionValue(storedCurrency);
                if (resolvedCode) {
                    currencySymbolSelect.value = resolvedCode;
                    if (currencySymbolCustom) currencySymbolCustom.style.display = 'none';
                } else {
                    currencySymbolSelect.value = 'other';
                    if (currencySymbolCustom) {
                        currencySymbolCustom.value = storedCurrency;
                        currencySymbolCustom.style.display = 'inline-block';
                    }
                }
            } else {
                currencySymbolSelect.value = 'USD';
                if (currencySymbolCustom) currencySymbolCustom.style.display = 'none';
            }
        }

        if (apiPrefs) {
            if (apiPrefs.default_view && defaultViewSelect) defaultViewSelect.value = apiPrefs.default_view;
            if (apiPrefs.currency_symbol && currencySymbolSelect) {
                const storedSym = localStorage.getItem(`${prefix}currencySymbol`);
                if (!storedSym || apiPrefs.currency_symbol !== storedSym) {
                    const resolvedApiCode = resolveCurrencyOptionValue(apiPrefs.currency_symbol);
                    if (resolvedApiCode) {
                        currencySymbolSelect.value = resolvedApiCode;
                        if (currencySymbolCustom) currencySymbolCustom.style.display = 'none';
                    } else {
                        currencySymbolSelect.value = 'other';
                        if (currencySymbolCustom) {
                            currencySymbolCustom.value = apiPrefs.currency_symbol;
                            currencySymbolCustom.style.display = 'inline-block';
                        }
                    }
                }
            }
            if (apiPrefs.currency_position && currencyPositionSelect) currencyPositionSelect.value = apiPrefs.currency_position;
            if (apiPrefs.expiring_soon_days && expiringSoonDaysInput) expiringSoonDaysInput.value = apiPrefs.expiring_soon_days;
            if (apiPrefs.date_format && dateFormatSelect) dateFormatSelect.value = apiPrefs.date_format;
            if (apiPrefs.paperless_view_in_app !== undefined && paperlessViewInAppToggle) {
                paperlessViewInAppToggle.checked = apiPrefs.paperless_view_in_app;
            }
            if (notificationChannel) {
                const channelVal = apiPrefs.notification_channel || 'email';
                notificationChannel.value = channelVal;
                toggleNotificationSettings(channelVal);
            }
            if (notificationFrequencySelect && apiPrefs.notification_frequency) notificationFrequencySelect.value = apiPrefs.notification_frequency;
            if (notificationTimeInput && apiPrefs.notification_time) notificationTimeInput.value = apiPrefs.notification_time.substring(0, 5);
            if (appriseNotificationFrequency && apiPrefs.apprise_notification_frequency) {
                appriseNotificationFrequency.value = apiPrefs.apprise_notification_frequency;
            }
            if (userAppriseNotificationTimeInput && apiPrefs.apprise_notification_time) {
                userAppriseNotificationTimeInput.value = apiPrefs.apprise_notification_time.substring(0, 5);
            }
            if (userAppriseNotificationFrequency && apiPrefs.apprise_notification_frequency) {
                userAppriseNotificationFrequency.value = apiPrefs.apprise_notification_frequency;
            }
            const setSelectIfPresent = (sel, val) => {
                if (sel && val && Array.from(sel.options).some(opt => opt.value === val)) sel.value = val;
            };
            setSelectIfPresent(userAppriseTimezoneSelect, apiPrefs.apprise_timezone);
            setSelectIfPresent(timezoneSelect, apiPrefs.timezone);
        }

        syncLanguageFromPreference(apiPrefs?.preferred_language || localStorage.getItem('preferred_language') || 'en');
    } finally {
        isLoadingPreferences = false;
    }
}

async function savePreferences() {
    const prefix = getPreferenceKeyPrefix();
    const isDark = darkModeToggleSetting ? darkModeToggleSetting.checked : false;

    let currencySymbol = '$';
    let currencyCode = 'USD';
    if (currencySymbolSelect) {
        if (currencySymbolSelect.value === 'other' && currencySymbolCustom) {
            currencySymbol = currencySymbolCustom.value.trim() || '$';
        } else {
            currencyCode = currencySymbolSelect.value;
            const match = globalCurrenciesData.find(c => c.code === currencyCode);
            currencySymbol = match ? match.symbol : currencyCode;
        }
    }

    const preferencesToSave = {
        default_view: defaultViewSelect ? defaultViewSelect.value : 'grid',
        expiring_soon_days: expiringSoonDaysInput ? parseInt(expiringSoonDaysInput.value, 10) : 30,
        date_format: dateFormatSelect ? dateFormatSelect.value : 'MDY',
        theme: isDark ? 'dark' : 'light',
        paperless_view_in_app: paperlessViewInAppToggle ? paperlessViewInAppToggle.checked : false,
        preferred_language: languageSelect ? languageSelect.value : 'en',
        currency_symbol: currencySymbol,
        currency_position: currencyPositionSelect ? currencyPositionSelect.value : 'left'
    };

    setTheme(isDark);
    localStorage.setItem('dateFormat', preferencesToSave.date_format);
    localStorage.setItem(`${prefix}defaultView`, preferencesToSave.default_view);
    localStorage.setItem(`${prefix}currencySymbol`, preferencesToSave.currency_symbol);
    localStorage.setItem(`${prefix}currencyCode`, currencyCode);
    localStorage.setItem(`${prefix}currencyPosition`, preferencesToSave.currency_position);
    localStorage.setItem(`${prefix}expiringSoonDays`, preferencesToSave.expiring_soon_days);
    localStorage.setItem(`${prefix}paperlessViewInApp`, preferencesToSave.paperless_view_in_app);
    localStorage.setItem('preferred_language', preferencesToSave.preferred_language);

    if (!window.auth?.isAuthenticated?.()) {
        showToast(tSettings('messages.preferences_saved_locally', 'Preferences saved locally.'), 'success');
        return;
    }

    showLoading();
    try {
        const res = await apiFetch('/api/auth/preferences', { method: 'PUT', body: preferencesToSave });
        hideLoading();
        if (!res.ok) throw new Error(res.data?.message || `Failed to save preferences to API: ${res.status}`);

        showToast(tSettings('messages.preferences_saved_successfully', 'Preferences saved successfully.'), 'success');
        if (preferencesToSave.preferred_language && window.i18n?.changeLanguage) {
            const currentLang = window.i18n.getCurrentLanguage ? window.i18n.getCurrentLanguage() : 'en';
            if (preferencesToSave.preferred_language !== currentLang) {
                try {
                    await window.i18n.changeLanguage(preferencesToSave.preferred_language);
                    setTimeout(() => window.location.reload(), 1000);
                } catch (error) {
                    console.error('Failed to change language after saving preferences:', error);
                    showToast(tSettings('messages.failed_to_change_language', 'Failed to change language. Please try again.'), 'error');
                }
            }
        } else if (preferencesToSave.preferred_language) {
            showToast(tSettings('messages.language_not_changed_refresh', 'Language system not ready. Settings saved but language not changed. Please refresh and try again.'), 'warning');
        }
    } catch (error) {
        hideLoading();
        console.error('Error saving preferences to API:', error);
        showToast(tSettings('messages.preferences_saved_locally_failed_to_sync', `Preferences saved locally, but failed to sync with server: ${error.message}`, { error: error.message }), 'warning');
    }
}

// ============================
// Event Listeners & Modals
// ============================

function setupEventListeners() {
    saveProfileBtn?.addEventListener('click', saveProfile);

    // AUTH-09: reveal current-password input when changing email address.
    if (emailInput && profilePasswordGroup) {
        emailInput.addEventListener('input', () => {
            const currentUser = window.auth?.getCurrentUser?.();
            const changed = Boolean(currentUser?.email && emailInput.value.trim().toLowerCase() !== currentUser.email.toLowerCase());
            profilePasswordGroup.style.display = changed ? 'block' : 'none';
        });
    }

    savePreferencesBtn?.addEventListener('click', savePreferences);
    changePasswordBtn?.addEventListener('click', function() {
        if (passwordChangeForm) passwordChangeForm.style.display = 'block';
        this.style.display = 'none';
    });
    savePasswordBtn?.addEventListener('click', changePassword);
    cancelPasswordBtn?.addEventListener('click', () => {
        resetPasswordForm();
        if (passwordChangeForm) passwordChangeForm.style.display = 'none';
        if (changePasswordBtn) changePasswordBtn.style.display = 'block';
    });

    const requiresDeletePassword = () => {
        const user = window.auth?.getCurrentUser?.();
        if (!user) return true;
        return typeof user.has_password === 'boolean' ? user.has_password : !user.oidc_managed;
    };
    const updateDeleteAccountButtonState = () => {
        if (!confirmDeleteAccountBtn || !deleteConfirmInput) return;
        const confirmed = deleteConfirmInput.value === 'DELETE';
        const hasPassword = !requiresDeletePassword() || Boolean(deleteAccountPasswordInput?.value);
        confirmDeleteAccountBtn.disabled = !(confirmed && hasPassword);
    };

    deleteAccountBtn?.addEventListener('click', () => {
        if (deleteAccountPasswordGroup) deleteAccountPasswordGroup.style.display = requiresDeletePassword() ? '' : 'none';
        if (deleteAccountPasswordInput) deleteAccountPasswordInput.value = '';
        if (deleteConfirmInput) deleteConfirmInput.value = '';
        updateDeleteAccountButtonState();
        openModal(deleteAccountModal);
    });
    deleteConfirmInput?.addEventListener('input', updateDeleteAccountButtonState);
    deleteAccountPasswordInput?.addEventListener('input', updateDeleteAccountButtonState);
    confirmDeleteAccountBtn?.addEventListener('click', deleteAccount);

    $('logoutMenuItem')?.addEventListener('click', () => window.auth?.logout?.());
    $('refreshUsersBtn')?.addEventListener('click', () => loadUsers());
    $('showUsersBtn')?.addEventListener('click', () => {
        const usersModal = $('usersModal');
        if (usersModal) {
            openModal(usersModal);
            loadUsers();
        }
    });
    $('checkAdminBtn')?.addEventListener('click', async () => {
        if (!getAuthToken()) {
            alert(tSettings('messages.auth_token_missing', 'Error: Authentication token is missing'));
            return;
        }
        try {
            const res = await apiFetch('/api/admin/users');
            alert(res.ok
                ? tSettings('messages.admin_endpoint_accessible', 'You have access to the admin endpoint')
                : tSettings('messages.admin_endpoint_denied', 'You do not have access to the admin endpoint'));
        } catch (error) {
            alert(tSettings('messages.error_checking_admin_permissions', `Error checking admin permissions: ${error.message}`, { error: error.message }));
        }
    });
    $('testApiBtn')?.addEventListener('click', async () => {
        try {
            const res = await apiFetch('/api/auth/validate-token');
            showToast(res.ok
                ? tSettings('messages.api_endpoint_accessible', 'API endpoint is accessible')
                : tSettings('messages.api_endpoint_not_accessible', 'API endpoint is not accessible. Status: ') + res.status,
                res.ok ? 'success' : 'error');
        } catch (error) {
            showToast(tSettings('messages.error_checking_api_endpoint', `Error checking API endpoint: ${error.message}`, { error: error.message }), 'error');
        }
    });
    $('triggerNotificationsBtn')?.addEventListener('click', triggerWarrantyNotifications);
    $('schedulerStatusBtn')?.addEventListener('click', checkSchedulerStatus);
    $('viewAuditTrailBtn')?.addEventListener('click', loadAndDisplayAuditTrail);
    $('saveSiteSettingsBtn')?.addEventListener('click', saveSiteSettings);
    $('saveOidcSettingsBtn')?.addEventListener('click', saveOidcSettings);
    saveNotificationSettingsBtn?.addEventListener('click', saveNotificationSettings);

    $('saveUserBtn')?.addEventListener('click', (e) => {
        e.preventDefault();
        saveUserChanges();
    });
    $('deleteUserForm')?.addEventListener('submit', (e) => {
        e.preventDefault();
        deleteUser();
    });
    document.querySelectorAll('.close-modal').forEach(btn => btn.addEventListener('click', closeAllModals));

    notificationChannel?.addEventListener('change', (e) => toggleNotificationSettings(e.target.value));
    paperlessEnabledToggle?.addEventListener('change', function() { togglePaperlessSettings(this.checked); });
    $('testPaperlessConnectionBtn')?.addEventListener('click', testPaperlessConnection);
    $('savePaperlessSettingsBtn')?.addEventListener('click', savePaperlessSettings);
    $('debugPaperlessBtn')?.addEventListener('click', debugPaperlessConfiguration);
    $('testFileUploadBtn')?.addEventListener('click', testFileUpload);

    const clearPaperlessStatus = () => {
        if (!paperlessConnectionStatus) return;
        paperlessConnectionStatus.className = 'paperless-status-message';
        paperlessConnectionStatus.innerHTML = '';
    };
    paperlessUrlInput?.addEventListener('input', clearPaperlessStatus);
    paperlessApiTokenInput?.addEventListener('input', clearPaperlessStatus);

    if (currencySymbolSelect && currencySymbolCustom) {
        currencySymbolSelect.addEventListener('change', function() {
            if (this.value === 'other') {
                currencySymbolCustom.style.display = '';
                currencySymbolCustom.focus();
            } else {
                currencySymbolCustom.style.display = 'none';
                currencySymbolCustom.value = '';
            }
        });
    }
}

function resetPasswordForm() {
    if (currentPasswordInput) currentPasswordInput.value = '';
    if (newPasswordInput) newPasswordInput.value = '';
    if (confirmPasswordInput) confirmPasswordInput.value = '';
}

function closeAllModals() {
    document.querySelectorAll('.modal-backdrop').forEach(m => { m.style.display = 'none'; });
    if (deleteConfirmInput) {
        deleteConfirmInput.value = '';
        if (confirmDeleteAccountBtn) confirmDeleteAccountBtn.disabled = true;
    }
    resetPasswordForm();
}

function openModal(modal) {
    if (!modal) return;
    closeAllModals();
    modal.style.display = 'flex';
}

function initModals() {
    const closeHandler = (e) => {
        if (e) e.preventDefault();
        closeAllModals();
    };
    document.querySelectorAll('.close-btn, [data-dismiss="modal"]').forEach(btn => {
        btn.addEventListener('click', closeHandler);
        btn.addEventListener('touchend', closeHandler);
    });
    const backdropHandler = (event) => {
        document.querySelectorAll('.modal-backdrop').forEach(modal => {
            if (event.target === modal) closeHandler(event);
        });
    };
    window.addEventListener('click', backdropHandler);
    window.addEventListener('touchend', backdropHandler);

    const transferConfirmInput = $('transferConfirmInput');
    const confirmTransferBtn = $('confirmTransferOwnershipBtn');
    if (transferConfirmInput && confirmTransferBtn) {
        transferConfirmInput.addEventListener('input', function() {
            confirmTransferBtn.disabled = this.value.toUpperCase() !== 'TRANSFER';
        });
    }
}

function initCollapsibleCards() {
    const savedStates = JSON.parse(localStorage.getItem('collapsibleStates') || '{}');
    document.querySelectorAll('.collapsible-header').forEach(header => {
        const targetId = header.getAttribute('data-target');
        const card = header.closest('.collapsible-card');
        if (!card) return;
        if (savedStates[targetId] === true) card.classList.add('collapsed');
        header.addEventListener('click', () => {
            card.classList.toggle('collapsed');
            const states = JSON.parse(localStorage.getItem('collapsibleStates') || '{}');
            states[targetId] = card.classList.contains('collapsed');
            localStorage.setItem('collapsibleStates', JSON.stringify(states));
        });
    });
}

// ============================
// Profile / Password / Delete Account
// ============================

async function saveProfile() {
    if (!firstNameInput?.value.trim() || !lastNameInput?.value.trim()) {
        showToast(tSettings('messages.fill_first_last_name', 'Please fill in First Name and Last Name'), 'error');
        return;
    }
    const newEmail = emailInput.value.trim();
    if (!newEmail) {
        showToast(tSettings('messages.email_address_cannot_be_empty', 'Email address cannot be empty.'), 'error');
        return;
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(newEmail)) {
        showToast(tSettings('messages.enter_valid_email_address', 'Please enter a valid email address.'), 'error');
        return;
    }

    const currentUser = window.auth.getCurrentUser();
    const emailChanged = currentUser?.email && newEmail.toLowerCase() !== currentUser.email.toLowerCase();
    let currentPassword = '';
    if (emailChanged) {
        currentPassword = profileCurrentPasswordInput ? profileCurrentPasswordInput.value : '';
        if (!currentPassword) {
            if (profilePasswordGroup) profilePasswordGroup.style.display = 'block';
            showToast(tSettings('messages.enter_current_password_for_email', 'Enter your current password to change your email address.'), 'error');
            return;
        }
    }

    showLoading();
    const userNameDisplay = $('currentUserNameDisplay');
    const userEmailDisplay = $('currentUserEmailDisplay');

    try {
        const res = await apiFetch('/api/auth/profile', {
            method: 'PUT',
            body: {
                first_name: firstNameInput.value.trim(),
                last_name: lastNameInput.value.trim(),
                email: newEmail,
                current_password: currentPassword || undefined
            }
        });
        if (!res.ok) throw new Error(res.data?.message || 'Failed to update profile');

        const userData = res.data;
        const last_name = userData.last_name;
        const first_name = last_name ? userData.first_name : '';
        const updatedUser = {
            ...(currentUser || {}),
            first_name,
            last_name,
            email: userData.email,
            username: currentUser ? currentUser.username : userData.username,
            is_admin: currentUser ? currentUser.is_admin : userData.is_admin,
            id: currentUser ? currentUser.id : userData.id
        };
        if (emailInput) emailInput.value = userData.email || '';
        localStorage.setItem('user_info', JSON.stringify(updatedUser));

        const displayName = (userData.first_name && userData.last_name)
            ? `${userData.first_name} ${userData.last_name}`
            : (updatedUser.username || 'User');
        setDynamicText(userNameDisplay, displayName);
        setDynamicText(userEmailDisplay, userData.email || 'N/A');

        window.auth?.checkAuthState?.();
        showToast(tSettings('messages.profile_updated_successfully', 'Profile updated successfully'), 'success');
        if (profileCurrentPasswordInput) profileCurrentPasswordInput.value = '';
        if (profilePasswordGroup) profilePasswordGroup.style.display = 'none';
    } catch (error) {
        console.error('Error updating profile:', error);
        showToast(tSettings('messages.failed_to_update_profile', `Failed to update profile: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function changePassword() {
    if (!currentPasswordInput.value || !newPasswordInput.value || !confirmPasswordInput.value) {
        showToast(tSettings('messages.fill_in_all_password_fields', 'Please fill in all password fields'), 'error');
        return;
    }
    if (newPasswordInput.value !== confirmPasswordInput.value) {
        showToast(tSettings('messages.new_passwords_do_not_match', 'New passwords do not match'), 'error');
        return;
    }
    if (newPasswordInput.value.length < 8) {
        showToast(tSettings('messages.password_at_least_8_characters', 'Password must be at least 8 characters long'), 'error');
        return;
    }

    showLoading();
    try {
        const res = await apiFetch('/api/auth/password/change', {
            method: 'POST',
            body: { current_password: currentPasswordInput.value, new_password: newPasswordInput.value }
        });
        if (!res.ok) throw new Error(res.data?.message || 'Failed to change password');
        resetPasswordForm();
        if (passwordChangeForm) passwordChangeForm.style.display = 'none';
        if (changePasswordBtn) changePasswordBtn.style.display = 'block';
        openModal(passwordSuccessModal);
    } catch (error) {
        console.error('Error changing password:', error);
        showToast(tSettings('messages.failed_to_change_password', `Failed to change password: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function deleteAccount() {
    if (deleteConfirmInput.value !== 'DELETE') {
        showToast(tSettings('messages.type_delete_to_confirm', 'Please type DELETE to confirm'), 'error');
        return;
    }
    const passwordVisible = deleteAccountPasswordGroup && deleteAccountPasswordGroup.style.display !== 'none';
    const password = deleteAccountPasswordInput ? deleteAccountPasswordInput.value : '';
    if (passwordVisible && !password) {
        showToast(tSettings('messages.enter_current_password_to_confirm', 'Please enter your current password to confirm'), 'error');
        return;
    }

    showLoading();
    try {
        const opts = passwordVisible
            ? { method: 'DELETE', body: { password } }
            : { method: 'DELETE', skipJsonHeader: true };
        const res = await apiFetch('/api/auth/account', opts);
        if (res.ok) {
            if (window.auth?.logout) {
                window.auth.logout();
            } else {
                localStorage.removeItem('auth_token');
                localStorage.removeItem('user_info');
            }
            showToast(tSettings('messages.account_deleted_successfully', 'Account deleted successfully'), 'success');
            setTimeout(() => { window.location.href = 'index.html'; }, 2000);
        } else {
            showToast(res.data?.message || 'Failed to delete account', 'error');
        }
    } catch (error) {
        console.error('Network error deleting account:', error);
        if (error.name === 'TypeError' && error.message.includes('fetch')) {
            showToast(tSettings('messages.account_cannot_delete_offline', 'Account cannot be deleted in offline mode'), 'warning');
        } else {
            showToast(tSettings('messages.failed_delete_account', 'Failed to delete account. Please try again.'), 'error');
        }
    } finally {
        hideLoading();
        if (deleteAccountModal) deleteAccountModal.style.display = 'none';
        if (deleteConfirmInput) deleteConfirmInput.value = '';
        if (deleteAccountPasswordInput) deleteAccountPasswordInput.value = '';
        if (confirmDeleteAccountBtn) confirmDeleteAccountBtn.disabled = true;
    }
}

// ============================
// Admin Users & Ownership Management
// ============================

function buildUserActionButton(iconClass, title, colorVar, fallbackHex, shadowRgba, disabled, onClick) {
    const btn = document.createElement('button');
    btn.className = 'btn btn-sm';
    btn.innerHTML = `<i class="${iconClass}"></i>`;
    btn.title = title;
    const color = `var(${colorVar}, ${fallbackHex})`;
    btn.style.cssText = `padding: 8px 10px; border-radius: 6px; border: 1px solid ${color}; background-color: transparent; color: ${color}; transition: all 0.2s ease; cursor: pointer; min-width: 36px; height: 36px; display: flex; align-items: center; justify-content: center;`;
    if (disabled) {
        btn.disabled = true;
        btn.style.opacity = '0.4';
        btn.style.cursor = 'not-allowed';
        btn.style.border = '1px solid var(--text-muted, #6c757d)';
        btn.style.color = 'var(--text-muted, #6c757d)';
    } else {
        btn.addEventListener('mouseenter', () => {
            btn.style.backgroundColor = color;
            btn.style.color = 'white';
            btn.style.transform = 'translateY(-1px)';
            btn.style.boxShadow = `0 2px 4px ${shadowRgba}`;
        });
        btn.addEventListener('mouseleave', () => {
            btn.style.backgroundColor = 'transparent';
            btn.style.color = color;
            btn.style.transform = 'translateY(0)';
            btn.style.boxShadow = 'none';
        });
        btn.addEventListener('click', onClick);
    }
    return btn;
}

async function loadUsers() {
    if (!usersTableBody) return;
    showLoading();
    try {
        const res = await apiFetch('/api/admin/users');
        if (!res.ok) {
            showToast(tSettings('messages.failed_load_users', 'Failed to load users'), 'error');
            return;
        }
        const users = res.data;
        const currentUser = window.auth.getCurrentUser();
        usersTableBody.innerHTML = '';

        const cellBase = 'padding: 12px 8px; color: var(--text-color); border-right: 1px solid var(--border-color);';
        const makeTextCell = (text, extraCss = '') => {
            const td = document.createElement('td');
            td.textContent = text;
            td.style.cssText = cellBase + extraCss;
            return td;
        };
        const makeBadgeCell = (text, badgeClass) => {
            const td = document.createElement('td');
            td.style.cssText = 'padding: 12px 8px; text-align: center; border-right: 1px solid var(--border-color);';
            const badge = document.createElement('span');
            badge.className = `badge ${badgeClass}`;
            badge.textContent = text;
            badge.style.cssText = 'padding: 4px 8px; border-radius: 12px; font-size: 0.75em; font-weight: 600;';
            td.appendChild(badge);
            return td;
        };

        users.forEach(user => {
            const row = document.createElement('tr');
            row.style.cssText = 'border-bottom: 1px solid var(--border-color); transition: background-color 0.2s ease;';
            row.addEventListener('mouseenter', () => { row.style.backgroundColor = 'var(--hover-bg, rgba(0,0,0,0.05))'; });
            row.addEventListener('mouseleave', () => { row.style.backgroundColor = 'transparent'; });

            // Username rendered via textContent (never innerHTML) with owner crown as DOM node.
            const usernameCell = document.createElement('td');
            usernameCell.textContent = user.username;
            if (user.is_owner) {
                const crownIcon = document.createElement('i');
                crownIcon.className = 'fas fa-crown';
                crownIcon.title = 'Application Owner';
                crownIcon.style.cssText = 'color: #f39c12; margin-left: 5px;';
                usernameCell.appendChild(crownIcon);
            }
            usernameCell.style.cssText = cellBase + ' font-weight: 500;';

            const isOidc = user.auth_provider === 'oidc';
            const fullName = `${user.first_name || ''} ${user.last_name || ''}`.trim() || '-';
            const locked = Boolean(user.is_owner || (currentUser && user.id === currentUser.id));

            const actionsCell = document.createElement('td');
            actionsCell.style.cssText = 'padding: 12px 8px; text-align: center;';
            const btnGroup = document.createElement('div');
            btnGroup.style.cssText = 'display: flex; gap: 6px; justify-content: center; align-items: center;';
            btnGroup.append(
                buildUserActionButton(
                    'fas fa-edit',
                    locked ? (user.is_owner ? 'Cannot edit the application owner' : 'Cannot edit yourself') : 'Edit User',
                    '--primary-color', '#007bff', 'rgba(0,123,255,0.3)', locked,
                    () => openEditUserModal(user)
                ),
                buildUserActionButton(
                    'fas fa-trash-alt',
                    locked ? (user.is_owner ? 'Cannot delete the application owner' : 'Cannot delete yourself') : 'Delete User',
                    '--danger-color', '#dc3545', 'rgba(220,53,69,0.3)', locked,
                    (e) => { e.preventDefault(); e.stopPropagation(); openDeleteUserModal(user); }
                )
            );
            actionsCell.appendChild(btnGroup);

            row.append(
                makeTextCell(user.id, ' font-weight: 500;'),
                usernameCell,
                makeTextCell(user.email, ' font-size: 0.9em;'),
                makeBadgeCell(isOidc ? 'OIDC' : 'Local', isOidc ? 'badge-primary' : 'badge-secondary'),
                makeTextCell(fullName),
                makeBadgeCell(user.is_admin ? 'Yes' : 'No', user.is_admin ? 'badge-success' : 'badge-secondary'),
                makeBadgeCell(user.is_active ? 'Yes' : 'No', user.is_active ? 'badge-success' : 'badge-danger'),
                actionsCell
            );
            usersTableBody.appendChild(row);
        });

        setupOwnershipManagement(users);
    } catch (error) {
        console.error('Error loading users:', error);
        showToast(tSettings('messages.error_loading_users', 'Error loading users'), 'error');
    } finally {
        hideLoading();
    }
}

function openEditUserModal(user) {
    editUserId.value = user.id;
    editUsername.value = user.username;
    editEmail.value = user.email;
    editUserActive.checked = user.is_active;
    editUserAdmin.checked = user.is_admin;
    openModal(editUserModal);
}

async function saveUserChanges() {
    const userId = editUserId.value;
    if (!userId) {
        showToast(tSettings('messages.user_id_missing', 'User ID is missing'), 'error');
        return;
    }
    showLoading();
    try {
        const res = await apiFetch(`/api/admin/users/${userId}`, {
            method: 'PUT',
            body: {
                is_active: editUserActive.checked,
                is_admin: editUserAdmin.checked,
                email: editEmail.value.trim()
            }
        });
        if (res.ok) {
            showToast(tSettings('messages.user_updated_successfully', 'User updated successfully'), 'success');
            closeAllModals();
            loadUsers();
        } else {
            showToast(res.data?.message || tSettings('messages.failed_to_update_user', 'Failed to update user'), 'error');
        }
    } catch (error) {
        console.error('Error updating user:', error);
        showToast(tSettings('messages.failed_to_update_user_try_again', 'Failed to update user. Please try again.'), 'error');
    } finally {
        hideLoading();
    }
}

function openDeleteUserModal(user) {
    window.currentDeleteUserId = user.id;
    const deleteUserIdField = $('deleteUserId');
    const displayUserIdField = $('displayUserId');
    const deleteUserNameEl = $('deleteUserName');
    if (deleteUserIdField) deleteUserIdField.value = user.id;
    if (displayUserIdField) displayUserIdField.textContent = user.id;
    if (editUserId) editUserId.value = user.id;
    if (deleteUserNameEl) deleteUserNameEl.textContent = user.username;
    openModal($('deleteUserModal'));
}

async function deleteUser() {
    if (isDeletingUser) return;
    const userId = window.currentDeleteUserId
        || $('deleteUserId')?.value
        || $('editUserId')?.value
        || $('displayUserId')?.textContent;
    if (!userId) {
        showToast(tSettings('messages.user_id_missing', 'User ID is missing'), 'error');
        return;
    }
    isDeletingUser = true;
    showLoading();
    try {
        const res = await apiFetch(`/api/admin/users/${userId}`, { method: 'DELETE' });
        if (res.ok) {
            showToast(tSettings('messages.user_deleted_successfully', 'User deleted successfully'), 'success');
            closeAllModals();
            loadUsers();
        } else {
            showToast(res.data?.message || tSettings('messages.failed_delete_user_try_again', 'Failed to delete user. Please try again.'), 'error');
        }
    } catch (error) {
        console.error('Error deleting user:', error);
        showToast(tSettings('messages.failed_delete_user_try_again', 'Failed to delete user. Please try again.'), 'error');
    } finally {
        isDeletingUser = false;
        hideLoading();
    }
}

function setupOwnershipManagement(users) {
    const currentUser = window.auth.getCurrentUser();
    const ownershipSection = $('ownershipSection');
    const newOwnerSelect = $('newOwnerSelect');
    const transferOwnershipBtn = $('transferOwnershipBtn');

    if (!currentUser?.is_owner) {
        if (ownershipSection) ownershipSection.style.display = 'none';
        return;
    }
    if (ownershipSection) ownershipSection.style.display = 'block';

    if (newOwnerSelect) {
        newOwnerSelect.innerHTML = '<option value="">Select an admin user...</option>';
        users.forEach(user => {
            if (user.is_admin && user.id !== currentUser.id && user.is_active && !user.is_owner) {
                const opt = document.createElement('option');
                opt.value = user.id;
                opt.textContent = `${user.username} (${user.email})`;
                newOwnerSelect.appendChild(opt);
            }
        });
        newOwnerSelect.onchange = function() {
            if (transferOwnershipBtn) transferOwnershipBtn.disabled = !this.value;
        };
    }

    if (transferOwnershipBtn) {
        transferOwnershipBtn.onclick = () => {
            const selectedUserId = newOwnerSelect?.value;
            if (!selectedUserId) {
                showToast(tSettings('messages.select_user_to_transfer_ownership', 'Please select a user to transfer ownership to'), 'error');
                return;
            }
            const selectedUser = users.find(u => u.id == selectedUserId);
            if (selectedUser) openTransferOwnershipModal(selectedUser);
        };
    }
}

function openTransferOwnershipModal(targetUser) {
    const modal = $('transferOwnershipModal');
    const targetSpan = $('transferTargetUsername');
    const confirmInput = $('transferConfirmInput');
    const confirmBtn = $('confirmTransferOwnershipBtn');
    if (!modal || !targetSpan || !confirmInput || !confirmBtn) {
        showToast(tSettings('messages.transfer_ownership_modal_elements_not_found', 'Error: Transfer ownership modal elements not found'), 'error');
        return;
    }
    targetSpan.textContent = targetUser.username;
    confirmInput.value = '';
    confirmBtn.disabled = true;
    confirmBtn.onclick = () => {
        if (confirmInput.value.toUpperCase() === 'TRANSFER') performOwnershipTransfer(targetUser.id);
    };
    modal.style.display = 'flex';
}

async function performOwnershipTransfer(newOwnerId) {
    const modal = $('transferOwnershipModal');
    showLoading();
    try {
        const res = await apiFetch('/api/admin/transfer-ownership', {
            method: 'POST',
            body: { new_owner_id: newOwnerId }
        });
        if (res.ok) {
            showToast(tSettings('messages.ownership_transferred_successfully', 'Ownership transferred successfully! Refreshing page...'), 'success');
            if (modal) modal.style.display = 'none';
            setTimeout(() => window.location.reload(), 2000);
        } else {
            showToast(res.data?.message || tSettings('messages.failed_to_transfer_ownership', 'Failed to transfer ownership'), 'error');
        }
    } catch (error) {
        console.error('Error transferring ownership:', error);
        showToast(tSettings('messages.failed_to_transfer_ownership_try_again', 'Failed to transfer ownership. Please try again.'), 'error');
    } finally {
        hideLoading();
    }
}

// ============================
// Site Settings & OIDC
// ============================

async function loadSiteSettings(force = false) {
    showLoading();
    try {
        const result = await fetchAdminSettingsCached(force);
        if (result.status === 403) {
            if (adminSection) adminSection.style.display = 'none';
            return;
        }
        if (!result.ok) throw new Error(`Failed to load site settings: ${result.status} ${result.statusText || ''}`);

        const s = result.data;
        const boolFields = [
            ['registrationEnabled', 'registration_enabled'],
            ['globalViewEnabled', 'global_view_enabled'],
            ['globalViewAdminOnly', 'global_view_admin_only'],
            ['oidcEnabled', 'oidc_enabled'],
            ['oidcOnlyMode', 'oidc_only_mode'],
            ['oidcSkipLoginScreen', 'oidc_skip_login_screen']
        ];
        boolFields.forEach(([id, key]) => {
            const el = $(id);
            if (el) el.checked = s[key] === 'true';
        });

        const textFields = [
            ['emailBaseUrl', 'email_base_url', 'http://localhost:8080'],
            ['oidcProviderName', 'oidc_provider_name', 'oidc'],
            ['oidcClientId', 'oidc_client_id', ''],
            ['oidcIssuerUrl', 'oidc_issuer_url', ''],
            ['oidcScope', 'oidc_scope', 'openid email profile'],
            ['oidcAdminGroup', 'oidc_admin_group', '']
        ];
        textFields.forEach(([id, key, fallback]) => {
            const el = $(id);
            if (el) el.value = s[key] || fallback;
        });

        const secretEl = $('oidcClientSecret');
        if (secretEl) {
            secretEl.value = '';
            secretEl.placeholder = s.oidc_client_secret_set
                ? '******** (Set - Enter new to change)'
                : 'Enter OIDC Client Secret';
        }

        applyOidcEnvOverrides(s.oidc_env_overrides, s.oidc_env_values);
    } catch (error) {
        console.error('Error loading site settings:', error);
        showToast(tSettings('messages.failed_load_site_settings', 'Failed to load site settings. Please try again.'), 'error');
    } finally {
        hideLoading();
    }
}

async function saveSiteSettings() {
    const registrationToggle = $('registrationEnabled');
    const emailBaseUrlField = $('emailBaseUrl');
    const globalViewToggle = $('globalViewEnabled');
    const globalViewAdminOnlyToggle = $('globalViewAdminOnly');
    const settingsToSave = {};

    if (registrationToggle) settingsToSave.registration_enabled = registrationToggle.checked;
    if (globalViewToggle) settingsToSave.global_view_enabled = globalViewToggle.checked;
    if (globalViewAdminOnlyToggle) settingsToSave.global_view_admin_only = globalViewAdminOnlyToggle.checked;

    if (emailBaseUrlField) {
        let baseUrl = emailBaseUrlField.value.trim();
        if (baseUrl && (baseUrl.startsWith('http://') || baseUrl.startsWith('https://'))) {
            settingsToSave.email_base_url = baseUrl.endsWith('/') ? baseUrl.slice(0, -1) : baseUrl;
        } else if (baseUrl) {
            showToast(tSettings('messages.invalid_email_base_url', 'Invalid Email Base URL format. It should start with http:// or https://'), 'error');
            return;
        } else {
            settingsToSave.email_base_url = 'http://localhost:8080';
            emailBaseUrlField.value = settingsToSave.email_base_url;
        }
    }

    if (Object.keys(settingsToSave).length === 0) {
        showToast(tSettings('messages.no_site_settings_to_save', 'No site settings to save.'), 'info');
        return;
    }

    showLoading();
    try {
        const res = await apiFetch('/api/admin/settings', { method: 'PUT', body: settingsToSave });
        if (res.ok) {
            invalidateAdminSettingsCache();
            showToast(res.data?.message || tSettings('messages.site_settings_saved_successfully', 'Site settings saved successfully'), 'success');
        } else {
            showToast(res.data?.message || window.t?.('messages.failed_to_save_site_settings'), 'error');
        }
    } catch (error) {
        console.error('Error saving site settings:', error);
        showToast(tSettings('messages.failed_to_save_site_settings_try_again', 'Failed to save site settings. Please try again.'), 'error');
    } finally {
        hideLoading();
    }
}

// OIDC settings overridden by environment variables (#314): locked in UI,
// display the active env value (never the secret), and omitted on save.
let oidcEnvOverrides = {};
let oidcEnvValues = {};

const OIDC_SETTING_FIELD_IDS = {
    oidc_enabled: 'oidcEnabled',
    oidc_only_mode: 'oidcOnlyMode',
    oidc_skip_login_screen: 'oidcSkipLoginScreen',
    oidc_provider_name: 'oidcProviderName',
    oidc_client_id: 'oidcClientId',
    oidc_client_secret: 'oidcClientSecret',
    oidc_issuer_url: 'oidcIssuerUrl',
    oidc_scope: 'oidcScope',
    oidc_admin_group: 'oidcAdminGroup'
};

function applyOidcEnvOverrides(overrides, values) {
    const asMap = (obj) => (obj && typeof obj === 'object' && !Array.isArray(obj)) ? obj : {};
    oidcEnvOverrides = asMap(overrides);
    oidcEnvValues = asMap(values);
    Object.entries(OIDC_SETTING_FIELD_IDS).forEach(([key, fieldId]) => {
        const field = document.getElementById(fieldId);
        if (!field) return;
        const group = field.closest('.form-group') || field.parentElement;
        const preferenceItem = field.closest('.preference-item');
        const noteContainer = (preferenceItem && preferenceItem.firstElementChild) || group;
        let note = group ? group.querySelector(`.oidc-env-note[data-setting="${key}"]`) : null;
        const variable = oidcEnvOverrides[key];
        field.disabled = Boolean(variable);
        if (!variable) {
            if (note) note.remove();
            return;
        }
        if (key === 'oidc_client_secret') {
            field.value = '';
            field.placeholder = '********';
        } else if (Object.prototype.hasOwnProperty.call(oidcEnvValues, key)) {
            const value = oidcEnvValues[key];
            if (field.type === 'checkbox') field.checked = value === true;
            else field.value = value == null ? '' : String(value);
        }
        if (!note && noteContainer) {
            note = document.createElement('small');
            note.className = 'text-muted oidc-env-note';
            note.dataset.setting = key;
            note.style.display = 'block';
            noteContainer.appendChild(note);
        }
        if (note) {
            note.textContent = tSettings(
                'settings.oidc_env_override_note',
                `Set by the environment variable ${variable}. Change it there.`,
                { variable }
            );
        }
    });

    const saveOidcBtn = document.getElementById('saveOidcSettingsBtn');
    if (saveOidcBtn) {
        saveOidcBtn.disabled = Object.keys(OIDC_SETTING_FIELD_IDS).every((key) => Boolean(oidcEnvOverrides[key]));
    }
}

window.addEventListener('i18nReady', () => applyOidcEnvOverrides(oidcEnvOverrides, oidcEnvValues));
window.addEventListener('languageChanged', () => applyOidcEnvOverrides(oidcEnvOverrides, oidcEnvValues));

async function saveOidcSettings() {
    const payload = {
        oidc_enabled: oidcEnabledToggle ? oidcEnabledToggle.checked : false,
        oidc_only_mode: oidcOnlyModeToggle ? oidcOnlyModeToggle.checked : false,
        oidc_skip_login_screen: oidcSkipLoginToggle ? oidcSkipLoginToggle.checked : false,
        oidc_provider_name: oidcProviderNameInput ? oidcProviderNameInput.value.trim() : 'oidc',
        oidc_client_id: oidcClientIdInput ? oidcClientIdInput.value.trim() : '',
        oidc_issuer_url: oidcIssuerUrlInput ? oidcIssuerUrlInput.value.trim() : '',
        oidc_scope: oidcScopeInput ? oidcScopeInput.value.trim() : 'openid email profile',
        oidc_admin_group: oidcAdminGroupInput ? oidcAdminGroupInput.value.trim() : ''
    };
    if (oidcClientSecretInput && oidcClientSecretInput.value) {
        payload.oidc_client_secret = oidcClientSecretInput.value;
    }
    Object.keys(oidcEnvOverrides).forEach((key) => { delete payload[key]; });

    if (Object.keys(payload).length === 0) {
        showToast(tSettings('messages.no_site_settings_to_save', 'No site settings to save.'), 'info');
        return;
    }

    try {
        showLoading();
        const token = window.auth ? window.auth.getToken() : localStorage.getItem('auth_token');
        const response = await fetch('/api/admin/settings', {
            method: 'PUT',
            headers: { 'Authorization': `Bearer ${token}`, 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const result = await response.json();
        if (response.ok) {
            if (typeof invalidateAdminSettingsCache === 'function') invalidateAdminSettingsCache();
            showToast(result.message || tSettings('messages.oidc_settings_saved_successfully', 'OIDC settings saved successfully.'), 'success');
            if (oidcRestartMessage) {
                oidcRestartMessage.style.display = (result.message && result.message.includes('restart is required')) ? 'block' : 'none';
            }
            if (oidcClientSecretInput) oidcClientSecretInput.value = '';
            loadSiteSettings(true);
        } else {
            showToast(result.message || tSettings('messages.failed_save_oidc_settings', 'Failed to save OIDC settings.'), 'error');
        }
    } catch (error) {
        console.error('Error saving OIDC settings:', error);
        showToast(tSettings('messages.failed_to_save_oidc_settings_try_again', 'Failed to save OIDC settings. Please try again.'), 'error');
    } finally {
        hideLoading();
    }
}

// ============================
// Admin Notifications & Scheduler
// ============================

async function triggerWarrantyNotifications() {
    try {
        const userRes = await apiFetch('/api/auth/user');
        if (!userRes.ok) throw new Error('Failed to check user status');
        if (!userRes.data?.is_admin) {
            showToast(tSettings('messages.only_admins_send_notifications', 'Only administrators can send warranty notifications'), 'error');
            return;
        }
        if (!confirm(tSettings('messages.confirm_send_notifications_all', 'Are you sure you want to send warranty expiration notifications to all eligible users? This will immediately email users with warranties expiring soon.'))) {
            return;
        }
        showLoading();
        const res = await apiFetch('/api/admin/send-notifications', { method: 'POST' });
        if (!res.ok) throw new Error(res.data?.message || 'Failed to send notifications');
        showToast(res.data?.message || tSettings('messages.notifications_triggered_successfully', 'Notifications triggered successfully'), 'success');
    } catch (error) {
        console.error('Error triggering notifications:', error);
        showToast(tSettings('messages.error_colon', 'Error: ' + error.message, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function checkSchedulerStatus() {
    showLoading();
    try {
        const res = await apiFetch('/api/admin/scheduler-status');
        if (!res.ok) throw new Error(res.data?.message || `HTTP ${res.status}: ${res.statusText}`);

        const status = res.data;
        const lines = [
            '📊 Scheduler Status Report\n',
            `🚀 Initialized: ${status.scheduler_initialized ? '✅ Yes' : '❌ No'}`,
            `🔄 Running: ${status.scheduler_running ? '✅ Yes' : '❌ No'}`,
            `📋 Active Jobs: ${status.scheduler_jobs.length}`
        ];
        if (status.scheduler_jobs.length > 0) {
            lines.push('\n📅 Scheduled Jobs:');
            status.scheduler_jobs.forEach(job => {
                const nextRun = job.next_run_time ? new Date(job.next_run_time).toLocaleString() : 'Not scheduled';
                lines.push(`• ${job.id}: ${nextRun}`, `  Trigger: ${job.trigger}`);
            });
        }
        lines.push(
            '\n🔧 Worker Information:',
            `• Worker ID: ${status.worker_info.worker_id}`,
            `• Worker Name: ${status.worker_info.worker_name}`,
            `• Worker Class: ${status.worker_info.worker_class}`,
            `• Should Run Scheduler: ${status.worker_info.should_run_scheduler ? '✅ Yes' : '❌ No'}`
        );
        if (status.environment_vars && Object.keys(status.environment_vars).length > 0) {
            lines.push('\n🌍 Environment Variables:');
            Object.entries(status.environment_vars).forEach(([k, v]) => lines.push(`• ${k}: ${v}`));
        }
        alert(lines.join('\n'));
        showToast(
            status.scheduler_running
                ? '✅ Scheduler is running normally'
                : '⚠️ Scheduler is not running - notifications may not be sent automatically',
            status.scheduler_running ? 'success' : 'warning',
            8000
        );
    } catch (error) {
        console.error('Error checking scheduler status:', error);
        showToast(tSettings('messages.error_checking_scheduler_status', `Error checking scheduler status: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

// ============================
// Timezones & Notification Settings
// ============================

function loadTimezones() {
    const tasks = [];
    if (timezoneSelect) tasks.push(loadTimezonesIntoSelect(timezoneSelect));
    if (userAppriseTimezoneSelect) {
        tasks.push(loadTimezonesIntoSelect(userAppriseTimezoneSelect));
    }
    return tasks.length ? Promise.allSettled(tasks) : Promise.resolve();
}

function loadTimezonesIntoSelect(selectElement) {
    if (!selectElement) return Promise.reject('Select element not provided to loadTimezonesIntoSelect');
    return fetchTimezonesCached()
        .then(timezoneGroups => {
            const fragment = document.createDocumentFragment();
            const optionValues = new Set();
            timezoneGroups.forEach(group => {
                const optgroup = document.createElement('optgroup');
                optgroup.label = group.region;
                group.timezones.forEach(tz => {
                    const opt = document.createElement('option');
                    opt.value = tz.value;
                    opt.textContent = tz.label;
                    optgroup.appendChild(opt);
                    optionValues.add(tz.value);
                });
                fragment.appendChild(optgroup);
            });
            selectElement.innerHTML = '';
            selectElement.appendChild(fragment);

            const applyTz = (tz) => {
                if (tz && optionValues.has(tz)) selectElement.value = tz;
                else if (optionValues.has('UTC')) selectElement.value = 'UTC';
            };
            const savedPrefs = JSON.parse(localStorage.getItem(`${getPreferenceKeyPrefix()}preferences`) || '{}');
            const isApprise = selectElement === userAppriseTimezoneSelect;
            const localTz = isApprise ? (savedPrefs.apprise_timezone || savedPrefs.timezone) : savedPrefs.timezone;
            if (localTz) {
                applyTz(localTz);
                return;
            }
            return fetchUserPreferencesCached()
                .then(data => applyTz((data && (isApprise ? (data.apprise_timezone || data.timezone) : data.timezone)) || 'UTC'))
                .catch(err => {
                    console.error('Error loading preferences from API:', err);
                    applyTz('UTC');
                });
        })
        .catch(error => {
            console.error('Error loading timezones:', error);
            selectElement.innerHTML = '<option value="UTC">UTC (Coordinated Universal Time)</option>';
            throw error;
        });
}

function toggleNotificationSettings(channel) {
    if (emailSettingsContainer) {
        emailSettingsContainer.style.display = (channel === 'email' || channel === 'both') ? 'block' : 'none';
    }
    if (userAppriseSettingsContainer) {
        userAppriseSettingsContainer.style.display = (channel === 'apprise' || channel === 'both') ? 'block' : 'none';
    }
}

async function saveNotificationSettings() {
    showLoading();
    try {
        const res = await apiFetch('/api/auth/preferences', {
            method: 'PUT',
            body: {
                notification_channel: notificationChannel.value,
                notification_frequency: notificationFrequencySelect.value,
                notification_time: notificationTimeInput.value,
                apprise_notification_time: userAppriseNotificationTimeInput ? userAppriseNotificationTimeInput.value : '09:00',
                apprise_notification_frequency: userAppriseNotificationFrequency ? userAppriseNotificationFrequency.value : 'daily',
                timezone: timezoneSelect.value,
                apprise_timezone: userAppriseTimezoneSelect ? userAppriseTimezoneSelect.value : 'UTC'
            }
        });
        if (!res.ok) throw new Error(res.data?.message || 'Failed to save notification settings');
        showToast(tSettings('messages.notification_settings_saved_successfully', 'Notification settings saved successfully'), 'success');
    } catch (error) {
        console.error('Error saving notification settings:', error);
        showToast(tSettings('messages.error_saving_notification_settings', `Error saving notification settings: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

// Cross-tab preference sync
window.addEventListener('storage', (event) => {
    if (!event.newValue) return;
    const prefix = getPreferenceKeyPrefix();
    const syncSelect = (sel) => {
        if (sel && sel.value !== event.newValue && Array.from(sel.options).some(o => o.value === event.newValue)) {
            sel.value = event.newValue;
        }
    };
    if (event.key === `${prefix}defaultView`) syncSelect(defaultViewSelect);
    else if (event.key === 'dateFormat') syncSelect(dateFormatSelect);
    else if (event.key === `${prefix}currencyPosition`) syncSelect(currencyPositionSelect);
    else if (event.key === `${prefix}expiringSoonDays` && expiringSoonDaysInput && expiringSoonDaysInput.value !== event.newValue) {
        expiringSoonDaysInput.value = event.newValue;
    } else if ((event.key === `${prefix}currencySymbol` || event.key === `${prefix}currencyCode`) && currencySymbolSelect) {
        const resolved = resolveCurrencyOptionValue(event.newValue);
        if (resolved) {
            if (currencySymbolSelect.value !== resolved) currencySymbolSelect.value = resolved;
            if (currencySymbolCustom) currencySymbolCustom.style.display = 'none';
        } else if (currencySymbolSelect.value !== 'other' || (currencySymbolCustom && currencySymbolCustom.value !== event.newValue)) {
            currencySymbolSelect.value = 'other';
            if (currencySymbolCustom) {
                currencySymbolCustom.value = event.newValue;
                currencySymbolCustom.style.display = 'inline-block';
            }
        }
    }
});

// ============================
// Apprise Notifications
// ============================

async function loadAppriseSettings(force = false) {
    try {
        const statusResult = await fetchAppriseStatusCached(force);
        if (statusResult.status === 403) {
            const card = document.querySelector('.card:has(#appriseStatusBadge)');
            if (card) card.style.display = 'none';
            return;
        }
        if (statusResult.status === 503) {
            if (appriseNotAvailable) appriseNotAvailable.style.display = 'block';
            setDynamicText(appriseStatusBadge, 'Not Available');
            if (appriseStatusBadge) appriseStatusBadge.className = 'badge badge-danger';
            return;
        }
        const statusData = statusResult.data || {};
        if (appriseStatusBadge) {
            if (statusData.available && statusData.enabled) {
                setDynamicText(appriseStatusBadge, 'Active');
                appriseStatusBadge.className = 'badge badge-success';
            } else if (statusData.available) {
                setDynamicText(appriseStatusBadge, 'Disabled');
                appriseStatusBadge.className = 'badge badge-warning';
            } else {
                setDynamicText(appriseStatusBadge, 'Not Available');
                appriseStatusBadge.className = 'badge badge-danger';
            }
        }
        if (appriseUrlsCount) appriseUrlsCount.textContent = statusData.urls_configured || 0;
        if (currentAppriseExpirationDays) {
            currentAppriseExpirationDays.textContent = statusData.expiration_days ? statusData.expiration_days.join(', ') : '-';
        }
        await loadAppriseSiteSettings(force);
    } catch (error) {
        console.error('Error loading Apprise settings:', error);
        if (appriseStatusBadge) {
            setDynamicText(appriseStatusBadge, 'Error');
            appriseStatusBadge.className = 'badge badge-danger';
        }
    }
}

async function loadAppriseSiteSettings(force = false) {
    try {
        const result = await fetchAdminSettingsCached(force);
        if (!result?.ok) return;
        const data = result.data;

        if (appriseEnabledToggle && data.apprise_enabled !== undefined) {
            const enabled = data.apprise_enabled === 'true';
            appriseEnabledToggle.checked = enabled;
            const container = $('appriseSettingsContainer');
            if (container) container.style.display = enabled ? 'block' : 'none';
        }
        if (appriseUrlsTextarea && data.apprise_urls) appriseUrlsTextarea.value = data.apprise_urls.replace(/,/g, '\n');
        if (appriseExpirationDaysInput && data.apprise_expiration_days) appriseExpirationDaysInput.value = data.apprise_expiration_days;
        if (appriseTitlePrefixInput && data.apprise_title_prefix) appriseTitlePrefixInput.value = data.apprise_title_prefix;

        const mode = data.apprise_notification_mode || 'global';
        if (appriseNotificationModeSelect) {
            appriseNotificationModeSelect.value = mode;
            updateAppriseModeDescription(mode);
        }
        const scope = data.apprise_warranty_scope || 'all';
        if (appriseWarrantyScopeSelect) {
            appriseWarrantyScopeSelect.value = scope;
            updateAppriseScopeDescription(scope);
        }
    } catch (error) {
        console.error('Error loading Apprise site settings:', error);
    }
}

async function saveAppriseSettings() {
    showLoading();
    try {
        const urls = (appriseUrlsTextarea ? appriseUrlsTextarea.value : '')
            .split(/[\n,]/).map(u => u.trim()).filter(Boolean).join(',');
        const res = await apiFetch('/api/admin/settings', {
            method: 'PUT',
            body: {
                apprise_enabled: appriseEnabledToggle ? appriseEnabledToggle.checked.toString() : 'false',
                apprise_notification_mode: appriseNotificationModeSelect ? appriseNotificationModeSelect.value : 'global',
                apprise_warranty_scope: appriseWarrantyScopeSelect ? appriseWarrantyScopeSelect.value : 'all',
                apprise_urls: urls,
                apprise_expiration_days: appriseExpirationDaysInput ? appriseExpirationDaysInput.value : '7,30',
                apprise_title_prefix: appriseTitlePrefixInput ? appriseTitlePrefixInput.value : '[Warracker]'
            }
        });
        if (!res.ok) throw new Error(res.data?.message || 'Failed to save Apprise settings');

        await apiFetch('/api/admin/apprise/reload-config', { method: 'POST' });
        invalidateAdminSettingsCache();
        invalidateAppriseStatusCache();
        showToast(tSettings('messages.apprise_settings_saved_successfully', 'Apprise settings saved successfully'), 'success');
        await loadAppriseSettings(true);
    } catch (error) {
        console.error('Error saving Apprise settings:', error);
        showToast(tSettings('messages.error_saving_apprise_settings', `Error saving Apprise settings: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function sendTestAppriseNotification() {
    showLoading();
    try {
        const testUrl = appriseTestUrlInput ? appriseTestUrlInput.value.trim() : '';
        const res = await apiFetch('/api/admin/apprise/test', {
            method: 'POST',
            body: testUrl ? { test_url: testUrl } : {}
        });
        const data = res.data || {};
        if (data.success) {
            showToast(tSettings('messages.test_notification_sent_successfully', 'Test notification sent successfully'), 'success');
        } else {
            showToast(tSettings('messages.failed_to_send_test_notification', `Failed to send test notification: ${data.message}`, { message: data.message }), 'error');
        }
    } catch (error) {
        console.error('Error sending test notification:', error);
        showToast(tSettings('messages.error_sending_test_notification', `Error sending test notification: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function validateAppriseUrls() {
    showLoading();
    try {
        const urls = (appriseUrlsTextarea ? appriseUrlsTextarea.value : '')
            .split(/[\n,]/).map(u => u.trim()).filter(Boolean);
        if (urls.length === 0) {
            showToast(tSettings('messages.no_urls_to_validate', 'No URLs to validate'), 'warning');
            return;
        }
        let validCount = 0;
        const invalidUrls = [];
        for (const url of urls) {
            try {
                const res = await apiFetch('/api/admin/apprise/validate-url', { method: 'POST', body: { url } });
                if (res.data?.valid) validCount++;
                else invalidUrls.push(url);
            } catch (_) {
                invalidUrls.push(url);
            }
        }
        const msg = `Validation complete: ${validCount}/${urls.length} URLs are valid`
            + (invalidUrls.length ? `\nInvalid URLs: ${invalidUrls.join(', ')}` : '');
        showToast(msg, invalidUrls.length ? 'warning' : 'success');
    } catch (error) {
        console.error('Error validating URLs:', error);
        showToast(tSettings('messages.error_validating_urls', `Error validating URLs: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function triggerAppriseExpirationNotifications() {
    showLoading();
    try {
        const res = await apiFetch('/api/admin/apprise/send-expiration', { method: 'POST' });
        const data = res.data || {};
        if (data.success) {
            showToast(data.message, 'success');
        } else {
            showToast(tSettings('messages.failed_to_trigger_notifications', `Failed to trigger notifications: ${data.message}`, { message: data.message }), 'error');
        }
    } catch (error) {
        console.error('Error triggering Apprise notifications:', error);
        showToast(tSettings('messages.error_triggering_notifications', `Error triggering notifications: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function saveAppriseEnabledState(enabled) {
    try {
        const res = await apiFetch('/api/admin/settings', {
            method: 'PUT',
            body: { apprise_enabled: enabled.toString() }
        });
        if (!res.ok) throw new Error(res.data?.message || 'Failed to save Apprise enabled state');
        await apiFetch('/api/admin/apprise/reload-config', { method: 'POST' });
        invalidateAdminSettingsCache();
        invalidateAppriseStatusCache();
        await loadAppriseSettings(true);
    } catch (error) {
        console.error('Error saving Apprise enabled state:', error);
        showToast(tSettings('messages.error_updating_apprise_setting', `Error updating Apprise setting: ${error.message}`, { error: error.message }), 'error');
        if (appriseEnabledToggle) appriseEnabledToggle.checked = !enabled;
    }
}

function updateAppriseModeDescription(mode) {
    if (!appriseModeDescription) return;
    const descriptions = {
        global: 'A single, consolidated notification will be sent to the global Apprise channels defined below.',
        individual: 'A separate notification will be sent for each user with expiring warranties. (Note: This currently uses the global channels. Per-user channels can be a future enhancement.)'
    };
    if (descriptions[mode]) appriseModeDescription.textContent = descriptions[mode];
}

function updateAppriseScopeDescription(scope) {
    if (!appriseScopeDescription) return;
    const descriptions = {
        all: 'Notifications will include expiring warranties from all users in the system.',
        admin: 'Notifications will only include expiring warranties belonging to the admin/owner user.'
    };
    if (descriptions[scope]) appriseScopeDescription.textContent = descriptions[scope];
}

function setupAppriseEventListeners() {
    if (_appriseListenersBound) return;
    _appriseListenersBound = true;
    appriseEnabledToggle?.addEventListener('change', async function() {
        const container = $('appriseSettingsContainer');
        if (container) container.style.display = this.checked ? 'block' : 'none';
        await saveAppriseEnabledState(this.checked);
    });
    appriseNotificationModeSelect?.addEventListener('change', (e) => updateAppriseModeDescription(e.target.value));
    appriseWarrantyScopeSelect?.addEventListener('change', (e) => updateAppriseScopeDescription(e.target.value));
    $('saveAppriseSettingsBtn')?.addEventListener('click', saveAppriseSettings);
    $('testAppriseBtn')?.addEventListener('click', sendTestAppriseNotification);
    $('validateAppriseUrlBtn')?.addEventListener('click', validateAppriseUrls);
    $('triggerAppriseNotificationsBtn')?.addEventListener('click', triggerAppriseExpirationNotifications);
    $('viewSupportedServicesBtn')?.addEventListener('click', () => {
        window.open('https://github.com/caronc/apprise/wiki', '_blank', 'noopener,noreferrer');
    });
}

// ============================
// Paperless-ngx Integration
// ============================

function togglePaperlessSettings(enabled) {
    if (paperlessSettingsContainer) {
        paperlessSettingsContainer.style.display = enabled ? 'block' : 'none';
    }
}

async function loadPaperlessSettings(force = false) {
    try {
        const result = await fetchAdminSettingsCached(force);
        if (result?.status === 403) return;
        if (!result?.ok) throw new Error('Failed to load settings');

        const s = result.data;
        if (paperlessEnabledToggle) {
            const isEnabled = s.paperless_enabled === 'true';
            paperlessEnabledToggle.checked = isEnabled;
            togglePaperlessSettings(isEnabled);
        }
        if (paperlessUrlInput && s.paperless_url) paperlessUrlInput.value = s.paperless_url;
        if (paperlessStrictOwnershipToggle) {
            paperlessStrictOwnershipToggle.checked = String(s.paperless_strict_ownership ?? '').trim().toLowerCase() !== 'false';
        }
        if (paperlessApiTokenInput) {
            paperlessApiTokenInput.placeholder = s.paperless_api_token_set === 'true'
                ? 'API token saved (hidden for security) - Leave blank to keep existing'
                : 'Enter API token';
        }
    } catch (error) {
        console.error('Error loading Paperless-ngx settings:', error);
        showToast(tSettings('messages.error_loading_paperless_settings', `Error loading Paperless-ngx settings: ${error.message}`, { error: error.message }), 'error');
    }
}

async function savePaperlessSettings() {
    showLoading();
    try {
        const url = paperlessUrlInput.value.trim();
        if (url && !isValidUrl(url)) {
            showToast(tSettings('messages.enter_valid_paperless_url', 'Please enter a valid URL (e.g., https://paperless.yourdomain.com)'), 'error');
            return;
        }
        const settingsData = {
            paperless_enabled: paperlessEnabledToggle.checked.toString(),
            paperless_url: url,
            paperless_strict_ownership: paperlessStrictOwnershipToggle ? paperlessStrictOwnershipToggle.checked.toString() : 'true'
        };
        const apiToken = paperlessApiTokenInput.value.trim();
        if (apiToken) settingsData.paperless_api_token = apiToken;

        const res = await apiFetch('/api/admin/settings', { method: 'PUT', body: settingsData });
        if (!res.ok) throw new Error(res.data?.message || 'Failed to save Paperless-ngx settings');
        invalidateAdminSettingsCache();

        const paperlessViewInApp = paperlessViewInAppToggle ? paperlessViewInAppToggle.checked : false;
        const prefRes = await apiFetch('/api/auth/preferences', {
            method: 'PUT',
            body: { paperless_view_in_app: paperlessViewInApp }
        });
        if (!prefRes.ok) console.warn('Failed to save paperless view preference, but admin settings were saved');
        localStorage.setItem(`${getPreferenceKeyPrefix()}paperlessViewInApp`, paperlessViewInApp);

        showToast(tSettings('messages.paperless_settings_saved_successfully', 'Paperless-ngx settings saved successfully!'), 'success');
        if (paperlessApiTokenInput) {
            paperlessApiTokenInput.value = '';
            paperlessApiTokenInput.placeholder = 'API token saved (hidden for security) - Leave blank to keep existing';
        }
    } catch (error) {
        console.error('Error saving Paperless-ngx settings:', error);
        showToast(tSettings('messages.error_saving_paperless_settings', `Error saving Paperless-ngx settings: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function testPaperlessConnection() {
    showLoading();
    try {
        if (paperlessConnectionStatus) {
            paperlessConnectionStatus.innerHTML = '';
            paperlessConnectionStatus.className = 'paperless-status-message';
        }
        const url = paperlessUrlInput.value.trim();
        const apiToken = paperlessApiTokenInput.value.trim();
        if (!url) {
            showToast(tSettings('messages.enter_paperless_url_first', 'Please enter a Paperless-ngx URL first'), 'warning');
            return;
        }
        const useStored = !apiToken && paperlessApiTokenInput.placeholder.includes('saved');
        if (!apiToken && !useStored) {
            showToast(tSettings('messages.enter_api_token_test_connection', 'Please enter an API token to test the connection'), 'warning');
            return;
        }

        const res = await apiFetch('/api/paperless/test', useStored
            ? { method: 'POST' }
            : { method: 'POST', body: { url, api_token: apiToken } });
        const result = res.data || {};

        if (paperlessConnectionStatus) {
            paperlessConnectionStatus.className = `paperless-status-message show ${result.success ? 'success' : 'error'}`;
            if (result.success) {
                paperlessConnectionStatus.innerHTML = `
                    <strong>✅ Connection Successful!</strong><br>
                    ${escapeHtmlSafe(result.message)}
                    ${result.server_info ? `<br><small>Server: ${escapeHtmlSafe(result.server_info)}</small>` : ''}
                `;
                showToast(tSettings('messages.paperless_connection_test_successful', 'Paperless-ngx connection test successful!'), 'success');
            } else {
                paperlessConnectionStatus.innerHTML = `
                    <strong>❌ Connection Failed!</strong><br>
                    ${escapeHtmlSafe(result.message)}
                `;
                showToast(tSettings('messages.paperless_connection_test_failed', 'Paperless-ngx connection test failed'), 'error');
            }
        }
    } catch (error) {
        console.error('Error testing Paperless-ngx connection:', error);
        if (paperlessConnectionStatus) {
            paperlessConnectionStatus.className = 'paperless-status-message show error';
            paperlessConnectionStatus.innerHTML = `
                <strong>❌ Connection Error!</strong><br>
                ${escapeHtmlSafe(error.message)}
            `;
        }
        showToast(tSettings('messages.error_testing_connection', `Error testing connection: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function debugPaperlessConfiguration() {
    showLoading();
    try {
        const res = await apiFetch('/api/paperless/debug');
        const result = res.data || {};
        let debugHtml = '<h5>📋 Paperless-ngx Debug Information</h5>';
        debugHtml += `<strong>Enabled:</strong> ${escapeHtmlSafe(result.paperless_enabled)}<br>`;
        debugHtml += `<strong>URL:</strong> ${escapeHtmlSafe(result.paperless_url) || 'Not set'}<br>`;
        debugHtml += `<strong>API Token Set:</strong> ${escapeHtmlSafe(result.paperless_api_token_set)}<br>`;
        debugHtml += `<strong>Handler Available:</strong> ${escapeHtmlSafe(result.paperless_handler_available)}<br>`;
        if (result.test_connection_result) {
            debugHtml += `<strong>Connection Test:</strong> ${result.test_connection_result.success ? '✅ Success' : '❌ Failed'}<br>`;
            debugHtml += `<strong>Message:</strong> ${escapeHtmlSafe(result.test_connection_result.message || result.test_connection_result.error)}<br>`;
        }
        if (result.paperless_handler_error) {
            debugHtml += `<strong>Handler Error:</strong> ${escapeHtmlSafe(result.paperless_handler_error)}<br>`;
        }

        if (paperlessConnectionStatus) {
            paperlessConnectionStatus.className = 'paperless-status-message show info';
            paperlessConnectionStatus.innerHTML = debugHtml;
        } else {
            const debugArea = document.createElement('div');
            debugArea.innerHTML = debugHtml;
            document.body.appendChild(debugArea);
            setTimeout(() => debugArea.remove(), 10000);
        }
        showToast(tSettings('messages.debug_information_logged_to_console', 'Debug information logged to console'), 'info');
    } catch (error) {
        console.error('Error running Paperless debug:', error);
        showToast(tSettings('messages.debug_error', `Debug error: ${error.message}`, { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

async function testFileUpload() {
    showLoading();
    try {
        const testFile = new File(['This is a test file for Paperless-ngx upload debugging'], 'test.txt', { type: 'text/plain' });
        const formData = new FormData();
        formData.append('file', testFile);
        formData.append('document_type', 'test');

        const res = await apiFetch('/api/paperless/test-upload', { method: 'POST', body: formData });
        const result = res.data || {};
        if (result.success) {
            showToast(tSettings('messages.file_upload_test_successful', 'File upload test successful!'), 'success');
            if (paperlessConnectionStatus) {
                paperlessConnectionStatus.className = 'paperless-status-message show success';
                paperlessConnectionStatus.innerHTML = `
                    <strong>✅ File Upload Test Successful!</strong><br>
                    ${escapeHtmlSafe(result.message)}<br>
                    <small>File: ${escapeHtmlSafe(result.file_info.filename)} (${escapeHtmlSafe(result.file_info.size)} bytes)</small>
                `;
            }
        } else {
            showToast(tSettings('messages.file_upload_test_failed', 'File upload test failed'), 'error');
            if (paperlessConnectionStatus) {
                paperlessConnectionStatus.className = 'paperless-status-message show error';
                paperlessConnectionStatus.innerHTML = `
                    <strong>❌ File Upload Test Failed!</strong><br>
                    ${escapeHtmlSafe(result.error)}
                `;
            }
        }
    } catch (error) {
        console.error('Error testing file upload:', error);
        showToast(window.t?.('messages.file_upload_test_error', { error: error.message }), 'error');
    } finally {
        hideLoading();
    }
}

function isValidUrl(string) {
    try {
        const url = new URL(string);
        return url.protocol === 'http:' || url.protocol === 'https:';
    } catch (_) {
        return false;
    }
}
