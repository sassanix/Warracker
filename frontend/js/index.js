// Main Application Entry Point
import { initBootstrap } from './bootstrap.js';
import {
	init as initListController,
	loadWarranties,
	loadFilterAndSortPreferences,
	loadViewPreference,
	initViewControls,
} from './controllers/warrantyListController.js';
import { init as initTagManager } from './components/tagManager.js';
import { init as initAddForm } from './components/addWarrantyForm.js';
import { init as initEditModal } from './components/editModal.js';
import { init as initNotes } from './components/notes.js';
import { init as initClaims } from './components/claims.js';
import { init as initExpiryHistory } from './components/expiryHistory.js';
import { ensureSharedModals } from './components/sharedModals.js';
import './components/serialNumbers.js';

window.addEventListener('authStateReady', (event) => {
	loadWarranties(Boolean(event.detail?.isAuthenticated));
});

initBootstrap();

function initApp() {
	ensureSharedModals();
	initListController();
	initTagManager();
	initAddForm();
	initEditModal();
	initNotes();
	initClaims();
	initExpiryHistory();
	initViewControls();
	loadFilterAndSortPreferences();
	loadViewPreference();
}

if (!document.readyState || document.readyState === 'loading') {
	document.addEventListener('DOMContentLoaded', initApp, { once: true });
} else {
	initApp();
}
