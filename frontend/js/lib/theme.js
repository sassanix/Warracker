import authService from '../services/authService.js';
import { saveUserPreferences } from '../services/apiService.js';

function setTheme(isDark) {
	document.documentElement.setAttribute('data-theme', isDark ? 'dark' : 'light');
	localStorage.setItem('darkMode', String(isDark));
	const toggle = document.getElementById('darkModeToggle');
	if (toggle) toggle.checked = isDark;
}

async function saveThemePreference(isDark, saveToApi = true) {
	try {
		setTheme(isDark);
		if (saveToApi && authService.isAuthenticated()) {
			await saveUserPreferences({ theme: isDark ? 'dark' : 'light' });
		}
	} catch {}
}

function initializeTheme() {
	const stored = localStorage.getItem('darkMode');
	setTheme(stored !== null ? stored === 'true' : Boolean(window.matchMedia?.('(prefers-color-scheme: dark)').matches));
}

function bindThemeToggle() {
	const toggle = document.getElementById('darkModeToggle');
	if (!toggle || toggle._themeBound) return;
	toggle.addEventListener('change', (e) => saveThemePreference(e.target.checked));
	toggle._themeBound = true;
}

export { setTheme, saveThemePreference, initializeTheme, bindThemeToggle };

if (typeof window !== 'undefined') {
	window.theme = { setTheme, saveThemePreference, initializeTheme, bindThemeToggle };
	Object.assign(window, { setTheme, saveThemePreference, initializeTheme });
}
