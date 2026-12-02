function secureFilePath(path) {
    if (!path) return '';
    if (path.startsWith('uploads/')) return '/api/secure-file/' + path.substring(8);
    if (path.startsWith('/uploads/')) return '/api/secure-file/' + path.substring(9);
    return path;
}

function tFile(key, fallback) {
    try {
        const t = window.i18n?.t || (window.i18next?.isInitialized && window.i18next.t);
        const val = t && t(key);
        if (val && val !== key) return val;
    } catch {}
    return fallback;
}

const _SAFE_INLINE_TYPES = new Set(['application/pdf', 'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'text/plain']);

function _fetchSecureBlob(path, authMsgKey, authFallback) {
    const token = localStorage.getItem('auth_token');
    if (!token) {
        alert(tFile(authMsgKey, authFallback));
        return null;
    }
    return fetch(secureFilePath(path), { headers: { Authorization: `Bearer ${token}` } }).then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.blob();
    });
}

function _triggerDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.style.display = 'none';
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function openSecureFile(path) {
    if (!path) return;
    const req = _fetchSecureBlob(path, 'messages.login_required_access_files', 'You must be logged in to access files');
    if (!req) return;
    req.then((blob) => {
        const mime = (blob.type || '').split(';')[0].trim().toLowerCase();
        if (_SAFE_INLINE_TYPES.has(mime)) {
            const url = URL.createObjectURL(blob);
            const win = window.open(url, '_blank');
            if (win) { try { win.opener = null; } catch {} }
            setTimeout(() => URL.revokeObjectURL(url), 10000);
        } else {
            _triggerDownload(new Blob([blob], { type: 'application/octet-stream' }), path.split('/').pop() || 'document');
        }
    }).catch(() => alert(tFile('messages.error_opening_file', 'Error opening file. Please try again or check if you are logged in.')));
}

function downloadSecureFile(path, filename) {
    if (!path) return;
    const req = _fetchSecureBlob(path, 'messages.login_required_download_files', 'You must be logged in to download files');
    if (!req) return;
    req.then((blob) => _triggerDownload(blob, filename || path.split('/').pop()))
        .catch(() => alert(tFile('messages.error_downloading_file', 'Error downloading file. Please try again or check if you are logged in.')));
}