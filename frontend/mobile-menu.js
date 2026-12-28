(function () {
    const tMobile = (key, fallback) => {
        try {
            const t = window.i18n?.t || (window.i18next?.isInitialized && window.i18next.t);
            const val = t && t(key);
            if (val && val !== key) return val;
        } catch {}
        return fallback;
    };

    const hasToken = () => { try { return !!localStorage.getItem('auth_token'); } catch { return false; } };

    function buildMobileMenuContent(panel, header) {
        if (!panel || !header) return;
        const activeLang = window.i18next?.language || '';
        if (panel.getAttribute('data-built') === 'true' && panel.getAttribute('data-built-lang') === activeLang) return;
        panel.innerHTML = '';

        const addSection = (titleText, links) => {
            if (!links?.length) return;
            const title = document.createElement('div');
            title.className = 'section-title';
            title.textContent = titleText;
            panel.appendChild(title);
            const list = document.createElement('div');
            list.className = 'menu-list';
            links.forEach((a) => {
                const clone = a.cloneNode(true);
                if (clone.id) clone.id = '';
                list.appendChild(clone);
            });
            panel.appendChild(list);
        };

        const isAuthenticated = hasToken();
        let displayName = header.querySelector('#userDisplayName')?.textContent?.trim() || '';
        if (!displayName) {
            try {
                const info = JSON.parse(localStorage.getItem('user_info') || 'null');
                displayName = info?.first_name || info?.username || '';
            } catch {}
        }
        displayName = displayName || tMobile('nav.account', 'Account');

        addSection(tMobile('nav.navigation', 'Navigation'), Array.from(header.querySelectorAll('.nav-links a')));
        if (!isAuthenticated) addSection(tMobile('nav.account', 'Account'), Array.from(header.querySelectorAll('#authContainer a')));

        const userDropdown = header.querySelector('#userMenuDropdown');
        const userLinks = (isAuthenticated && userDropdown) ? Array.from(userDropdown.querySelectorAll('a')) : [];
        if (isAuthenticated && userLinks.length) {
            addSection(displayName, userLinks);
            if (header.querySelector('#logoutMenuItem')) {
                const logoutLink = document.createElement('a');
                logoutLink.href = '#';
                logoutLink.id = 'mobileLogoutLink';
                const icon = document.createElement('i');
                icon.className = 'fas fa-sign-out-alt';
                const span = document.createElement('span');
                span.setAttribute('data-i18n', 'auth.logout');
                span.textContent = tMobile('auth.logout', 'Logout');
                logoutLink.append(icon, ' ', span);
                logoutLink.addEventListener('click', async (e) => {
                    e.preventDefault();
                    try {
                        if (window.auth?.logout) return await window.auth.logout();
                    } catch {}
                    localStorage.removeItem('auth_token');
                    localStorage.removeItem('user_info');
                    window.location.href = 'login.html';
                });
                const list = document.createElement('div');
                list.className = 'menu-list';
                list.appendChild(logoutLink);
                panel.appendChild(list);
            }
        }
        panel.setAttribute('data-built', 'true');
        panel.setAttribute('data-built-lang', activeLang);
    }

    function hasNavigableItems(header) {
        if (!header) return false;
        const isAuthenticated = hasToken();
        return (
            header.querySelectorAll('.nav-links a').length +
            (!isAuthenticated ? header.querySelectorAll('#authContainer a').length : header.querySelectorAll('#userMenuDropdown a').length)
        ) > 0;
    }

    function initializeMobileMenu() {
        const header = document.querySelector('header');
        const toggleBtn = header?.querySelector('.mobile-menu-toggle');
        const panel = document.getElementById('mobileMenuPanel');
        const overlay = document.getElementById('mobileMenuOverlay');
        if (!toggleBtn || !panel || !overlay) return;
        if (!hasNavigableItems(header)) { toggleBtn.style.display = 'none'; return; }
        if (toggleBtn.getAttribute('data-mm-bound') === '1') return;
        toggleBtn.setAttribute('data-mm-bound', '1');

        const toggle = (open) => {
            if (open) {
                buildMobileMenuContent(panel, header);
                if (!panel.querySelector('a')) { toggleBtn.style.display = 'none'; return; }
            }
            panel.classList.toggle('is-open', open);
            overlay.classList.toggle('is-open', open);
            document.body.classList.toggle('mobile-menu-active', open);
        };

        toggleBtn.addEventListener('click', (e) => { e.preventDefault(); toggle(!panel.classList.contains('is-open')); });
        overlay.addEventListener('click', () => toggle(false));
        panel.addEventListener('click', (e) => { if (e.target.closest('a')?.href) toggle(false); });
        document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && panel.classList.contains('is-open')) toggle(false); });
    }

    window.initializeMobileMenu = initializeMobileMenu;
    if (!document.readyState || document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initializeMobileMenu, { once: true });
    } else {
        initializeMobileMenu();
    }
})();
