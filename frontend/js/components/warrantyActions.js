import { deleteWarranty as apiDeleteWarranty, request } from '../services/apiService.js';
import { showToast, showLoadingSpinner, hideLoadingSpinner, tr } from './ui.js';
import { loadWarranties } from '../controllers/warrantyListController.js';
import { getCurrentWarrantyId, setCurrentWarrantyId } from '../store.js';

async function toggleStatus(warrantyId, path, payload, onMsg, offMsg, errMsg, flag) {
	if (!warrantyId) return showToast(tr('messages.no_warranty_selected', 'No warranty selected'), 'error');
	try {
		showLoadingSpinner();
		await request(`/api/warranties/${warrantyId}/${path}`, {
			method: 'PATCH',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify(payload),
		});
		hideLoadingSpinner();
		showToast(flag ? onMsg : offMsg, 'success');
		await loadWarranties(true);
	} catch (error) {
		hideLoadingSpinner();
		console.error(`[warrantyActions] Failed to toggle ${path}`, error);
		showToast(errMsg, 'error');
	}
}

export const toggleArchiveStatus = (id, shouldArchive) => toggleStatus(
	id, 'archive', { archived: !!shouldArchive },
	tr('messages.archived_success', 'Warranty archived'),
	tr('messages.unarchived_success', 'Warranty unarchived'),
	tr('messages.error_updating_archive_status', 'Failed to update archive status'),
	shouldArchive,
);

export const toggleVoidStatus = (id, shouldVoid) => toggleStatus(
	id, 'void', { voided: !!shouldVoid },
	tr('messages.voided_success', 'Warranty voided'),
	tr('messages.unvoided_success', 'Warranty restored from void'),
	tr('messages.error_updating_void_status', 'Failed to update void status'),
	shouldVoid,
);

export const closeModals = () => document.querySelectorAll('.modal-backdrop').forEach((m) => m.classList.remove('active'));

export async function deleteWarranty() {
	const warrantyId = getCurrentWarrantyId() || window.currentWarrantyId;
	if (!warrantyId) return showToast(tr('messages.no_warranty_selected_for_deletion', 'No warranty selected'), 'error');
	try {
		showLoadingSpinner();
		await apiDeleteWarranty(warrantyId);
		hideLoadingSpinner();
		showToast(tr('messages.deleted_successfully', 'Warranty deleted'), 'success');
		closeModals();
		setCurrentWarrantyId(null);
		window.currentWarrantyId = null;
		await loadWarranties(true);
	} catch (error) {
		hideLoadingSpinner();
		console.error('[warrantyActions] Failed to delete warranty', error);
		showToast(tr('messages.failed_to_delete_warranty', 'Failed to delete warranty'), 'error');
	}
}

export function openConfirmModal(modalId, nameElId, warrantyId, productName) {
	setCurrentWarrantyId(warrantyId);
	if (typeof window !== 'undefined') window.currentWarrantyId = warrantyId;
	const nameEl = document.getElementById(nameElId);
	if (nameEl) nameEl.textContent = productName || '';
	document.getElementById(modalId)?.classList.add('active');
}

export const openDeleteModal = (id, name) => openConfirmModal('deleteModal', 'deleteProductName', id, name);
export const openArchiveModal = (id, name) => openConfirmModal('archiveModal', 'archiveProductName', id, name);

export async function confirmArchive() {
	const warrantyId = getCurrentWarrantyId() || window.currentWarrantyId;
	if (!warrantyId) return showToast(tr('messages.no_warranty_selected_for_update', 'No warranty selected'), 'error');
	await toggleArchiveStatus(warrantyId, true);
	closeModals();
	setCurrentWarrantyId(null);
	window.currentWarrantyId = null;
}

if (typeof window !== 'undefined') {
	Object.assign(window, {
		toggleArchiveStatus, toggleVoidStatus, deleteWarranty, confirmArchive, closeModals,
		openDeleteModal, openArchiveModal,
	});
}
