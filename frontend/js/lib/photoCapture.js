export async function downscaleImage(file, maxEdge = 2048, quality = 0.85) {
	try {
		if (!file || file.type === 'image/gif' || (file.type && !file.type.startsWith('image/')) || typeof createImageBitmap === 'undefined') {
			return file;
		}
		const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
		let canvas = null;
		try {
			if (bitmap.width <= maxEdge && bitmap.height <= maxEdge && (file.type === 'image/jpeg' || file.size < 1024 * 1024)) {
				return file;
			}
			const scale = Math.min(1, maxEdge / Math.max(bitmap.width, bitmap.height));
			const width = Math.round(bitmap.width * scale);
			const height = Math.round(bitmap.height * scale);
			canvas = document.createElement('canvas');
			canvas.width = width;
			canvas.height = height;
			const ctx = canvas.getContext('2d');
			ctx.fillStyle = '#ffffff';
			ctx.fillRect(0, 0, width, height);
			ctx.drawImage(bitmap, 0, 0, width, height);
			bitmap.close();
			const blob = await new Promise((resolve, reject) =>
				canvas.toBlob((res) => (res ? resolve(res) : reject(new Error('canvas.toBlob returned null'))), 'image/jpeg', quality),
			);
			if (blob.size >= file.size) return file;
			return new File([blob], file.name.replace(/\.[^.]+$/, '') + '.jpg', { type: 'image/jpeg' });
		} finally {
			bitmap.close();
			if (canvas) canvas.width = canvas.height = 0;
		}
	} catch {
		return file;
	}
}

export function setupPhotoCapture(namedInputId) {
	const namedInput = document.getElementById(namedInputId);
	if (!namedInput || namedInput._photoCaptureBound) return;
	namedInput._photoCaptureBound = true;
	const handledFiles = new WeakSet();

	const trySetFiles = (input, file) => {
		try {
			const dt = new DataTransfer();
			dt.items.add(file);
			input.files = dt.files;
			return true;
		} catch {
			return false;
		}
	};

	const cameraInput = document.getElementById(namedInputId + 'Camera');
	const cameraLabel = cameraInput ? document.querySelector(`label[for="${cameraInput.id}"]`) : null;
	if (cameraInput && typeof DataTransfer === 'undefined' && cameraLabel) {
		cameraLabel.style.display = 'none';
	} else if (cameraInput) {
		cameraLabel?.addEventListener('keydown', (e) => {
			if (e.key === 'Enter' || e.key === ' ') {
				e.preventDefault();
				cameraInput.click();
			}
		});
		cameraInput.addEventListener('change', () => {
			let file = cameraInput.files?.[0];
			cameraInput.value = '';
			if (!file || (file.type && !file.type.startsWith('image/'))) return;
			if (!file.type) file = new File([file], file.name, { type: 'image/jpeg' });
			if (trySetFiles(namedInput, file)) {
				namedInput.dispatchEvent(new Event('change', { bubbles: true }));
			}
		});
	}

	namedInput.addEventListener('change', async () => {
		const file = namedInput.files?.[0];
		if (!file || handledFiles.has(file)) return;
		const processed = await downscaleImage(file);
		if (processed === file) {
			handledFiles.add(file);
			return;
		}
		if (namedInput.files[0] !== file) return;
		handledFiles.add(processed);
		if (trySetFiles(namedInput, processed)) {
			namedInput.dispatchEvent(new Event('change', { bubbles: true }));
		}
	});
}
