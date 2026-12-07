(function () {
    try {
        if (window.location.pathname.includes('auth-redirect.html')) return;
        const isProtected = document.currentScript?.getAttribute('data-protected') === 'true';
        const token = localStorage.getItem('auth_token');
        let isAuthenticated = false;
        const clearAuth = () => {
            localStorage.removeItem('auth_token');
            localStorage.removeItem('user_info');
        };
        if (token) {
            try {
                const parts = token.split('.');
                if (parts.length !== 3) throw new Error('Invalid JWT');
                let b64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
                const pad = b64.length % 4;
                if (pad === 1) throw new Error('Invalid base64');
                if (pad) b64 += '='.repeat(4 - pad);
                const json = decodeURIComponent(window.atob(b64).split('').map((c) => '%' + ('00' + c.charCodeAt(0).toString(16)).slice(-2)).join(''));
                const payload = JSON.parse(json);
                if (typeof payload.exp !== 'number' || payload.exp > Math.floor(Date.now() / 1000)) isAuthenticated = true;
                else clearAuth();
            } catch {
                clearAuth();
            }
        }
        if (isProtected && !isAuthenticated) {
            try {
                if (typeof sessionStorage !== 'undefined' && typeof URLSearchParams !== 'undefined') {
                    const wid = new URLSearchParams(window.location.search || '').get('warranty');
                    if (wid && /^\d+$/.test(wid)) sessionStorage.setItem('warracker_pending_warranty', wid);
                }
            } catch {}
            window.location.href = 'login.html';
        }
        else if (!isProtected && isAuthenticated) window.location.href = 'index.html';
    } catch (e) {
        console.error('Error in auth-redirect.js:', e);
    }
})();
