/**
 * i18next Configuration and Initialization
 */
window.i18n = {};

const SUPPORTED_LANGUAGES = ['en', 'fr', 'es', 'de', 'it', 'cs', 'nl', 'hi', 'fa', 'ar', 'ru', 'uk', 'zh_CN', 'zh_HK', 'ja', 'pt', 'ko', 'tr', 'pl', 'he', 'da'];
const DEFAULT_LANGUAGE = 'en';
const RTL_LANGUAGES = ['ar', 'fa', 'he'];
const TRANSLATION_CACHE_VERSION = '20261215001';
const _translationMemoryCache = Object.create(null);
let _isInitialI18nTranslate = false;

async function initializeI18n() {
  if (typeof i18next === 'undefined') {
    console.error('i18next library not loaded');
    return;
  }
  const hasDetector = typeof i18nextBrowserLanguageDetector !== 'undefined';
  try {
    const savedLanguage = getCurrentLanguage();
    const translations = await loadTranslations(savedLanguage);
    const instance = hasDetector ? i18next.use(i18nextBrowserLanguageDetector) : i18next;
    await instance.init({
      fallbackLng: DEFAULT_LANGUAGE,
      supportedLngs: SUPPORTED_LANGUAGES,
      debug: false,
      lng: savedLanguage,
      resources: translations,
      ...(hasDetector && {
        detection: {
          order: ['cookie', 'localStorage', 'navigator', 'htmlTag'],
          lookupCookie: 'lang',
          lookupLocalStorage: 'preferred_language',
          caches: ['cookie', 'localStorage'],
          cookieOptions: { path: '/', maxAge: 31536000 },
        },
      }),
      interpolation: { escapeValue: false },
    });

    Object.assign(window.i18n, {
      t: i18next.t.bind(i18next),
      changeLanguage,
      getCurrentLanguage,
      getSupportedLanguages: () => SUPPORTED_LANGUAGES,
    });

    _isInitialI18nTranslate = true;
    try { translatePage(); } finally { _isInitialI18nTranslate = false; }
    updatePageDirection(i18next.language);
    i18next.on('languageChanged', (lng) => {
      translatePage();
      document.documentElement.lang = lng;
      updatePageDirection(lng);
    });
    window.dispatchEvent(new CustomEvent('i18nReady', { detail: { language: i18next.language, t: window.i18n.t } }));
  } catch (error) {
    console.error('Failed to initialize i18next:', error);
    Object.assign(window.i18n, {
      t: (key) => key,
      changeLanguage: () => {},
      getCurrentLanguage: () => DEFAULT_LANGUAGE,
      getSupportedLanguages: () => SUPPORTED_LANGUAGES,
    });
    window.dispatchEvent(new CustomEvent('i18nReady', { detail: { language: DEFAULT_LANGUAGE, t: window.i18n.t, fallback: true } }));
  }
}

async function _fetchSingleLocale(lang) {
  if (_translationMemoryCache[lang]) return _translationMemoryCache[lang];
  const res = await fetch(`/locales/${lang}/translation.json?v=${TRANSLATION_CACHE_VERSION}`);
  if (!res.ok) return null;
  return (_translationMemoryCache[lang] = await res.json());
}

async function loadTranslations(language) {
  const langs = language !== DEFAULT_LANGUAGE ? [language, DEFAULT_LANGUAGE] : [language];
  const entries = await Promise.all(langs.map(async (lang) => [lang, await _fetchSingleLocale(lang).catch(() => null)]));
  const translations = {};
  for (const [lang, data] of entries) {
    if (data) translations[lang] = { translation: data };
  }
  return translations;
}

function getCurrentLanguage() {
  try {
    const urlLang = new URLSearchParams(window.location.search).get('lang');
    if (urlLang && SUPPORTED_LANGUAGES.includes(urlLang)) {
      setCookie('lang', urlLang, 365);
      localStorage.setItem('preferred_language', urlLang);
      return urlLang;
    }
  } catch {}
  const candidates = [
    getCookie('lang'),
    localStorage.getItem('preferred_language'),
    JSON.parse(localStorage.getItem('user_info') || '{}').preferred_language,
    navigator.language?.split('-')[0],
  ];
  return candidates.find((c) => c && SUPPORTED_LANGUAGES.includes(c)) || DEFAULT_LANGUAGE;
}

async function changeLanguage(language) {
  if (!SUPPORTED_LANGUAGES.includes(language)) return;
  const translations = await loadTranslations(language);
  for (const [lng, res] of Object.entries(translations)) {
    i18next.addResourceBundle(lng, 'translation', res.translation, true, true);
  }
  await i18next.changeLanguage(language);
  setCookie('lang', language, 365);
  localStorage.setItem('preferred_language', language);
  const token = localStorage.getItem('auth_token');
  if (token) {
    try {
      await fetch('/api/auth/user/language-preference', {
        method: 'PUT',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ preferred_language: language }),
      });
    } catch (error) {
      console.warn('Failed to save language preference to backend:', error);
    }
  }
  window.dispatchEvent(new CustomEvent('languageChanged', { detail: { language } }));
}

function translatePage() {
  if (!window.i18n.t) return;
  document.querySelectorAll('[data-i18n]').forEach((element) => {
    const raw = element.getAttribute('data-i18n');
    const attrMatch = raw && raw.match(/^\s*\[(\w+)\]\s*(.+)$/);
    if (attrMatch) {
      const translation = window.i18n.t(attrMatch[2]);
      if (translation && translation !== attrMatch[2]) {
        element.setAttribute(attrMatch[1], translation);
        return;
      }
    }
    const translation = window.i18n.t(raw);
    if (translation && translation !== raw) {
      if (element.tagName === 'INPUT' && ['text', 'email', 'password'].includes(element.type)) {
        element.placeholder = translation;
      } else if (element.hasAttribute('title')) {
        element.title = translation;
      } else {
        element.textContent = translation;
      }
    }
  });

  document.querySelectorAll('[data-i18n-html]').forEach((element) => {
    const key = element.getAttribute('data-i18n-html');
    const translation = window.i18n.t(key);
    if (translation && translation !== key) element.innerHTML = translation;
  });

  document.querySelectorAll('[data-i18n-title]').forEach((element) => {
    const key = element.getAttribute('data-i18n-title');
    const translation = window.i18n.t(key);
    if (translation && translation !== key) element.title = translation;
  });

  document.querySelectorAll('[data-i18n-placeholder]').forEach((element) => {
    const key = element.getAttribute('data-i18n-placeholder');
    const translation = window.i18n.t(key);
    if (translation && translation !== key) element.placeholder = translation;
  });

  updateDynamicTitles();

  const skipInitialReprocess = _isInitialI18nTranslate && (typeof i18next === 'undefined' || i18next.language === DEFAULT_LANGUAGE);
  if (!skipInitialReprocess && typeof warranties !== 'undefined' && warranties?.length) {
    warranties = warranties.map((w) => (typeof processWarrantyData === 'function' ? processWarrantyData(w) : w));
    if (typeof applyFilters === 'function') applyFilters();
  }
}

function updateDynamicTitles() {
  if (typeof updateWarrantiesPanelTitle === 'function' && typeof isGlobalView !== 'undefined') {
    updateWarrantiesPanelTitle(isGlobalView);
  }
  if (typeof updateDashboardTitle === 'function') updateDashboardTitle();
  const skipInitialReprocess = _isInitialI18nTranslate && (typeof i18next === 'undefined' || i18next.language === DEFAULT_LANGUAGE);
  if (!skipInitialReprocess && typeof processAllWarranties === 'function') processAllWarranties();
}

function updatePageDirection(language) {
  const isRTL = RTL_LANGUAGES.includes(language);
  document.documentElement.dir = isRTL ? 'rtl' : 'ltr';
  if (isRTL) document.documentElement.setAttribute('data-rtl', 'true');
  else document.documentElement.removeAttribute('data-rtl');
  document.body.classList.toggle('rtl', isRTL);
}

function getCookie(name) {
  const parts = `; ${document.cookie}`.split(`; ${name}=`);
  return parts.length === 2 ? parts.pop().split(';').shift() : null;
}

function setCookie(name, value, days) {
  const expires = new Date(Date.now() + days * 86400000).toUTCString();
  document.cookie = `${name}=${value};expires=${expires};path=/`;
}

window.t = (key, options = {}) => (window.i18n.t ? window.i18n.t(key, options) : key);

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initializeI18n);
else initializeI18n();
