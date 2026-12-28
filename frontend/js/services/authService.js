class AuthManager {
  constructor() {
    this.cachedToken = null;
    this.cachedUser = null;
    this.logoutCallbacks = [];
    this.globalClickListenerAttached = false;
    this.storageListenerAttached = false;
    this.dropdownHandlersAttached = false;
    this.registrationObserver = null;
    this.initialized = false;
    this.initPromise = null;
  }

  readStateFromStorage() {
    this.cachedToken = localStorage.getItem('auth_token');
    this.cachedUser = null;
    const raw = localStorage.getItem('user_info');
    if (raw) {
      try {
        this.cachedUser = JSON.parse(raw);
      } catch {
        localStorage.removeItem('user_info');
      }
    }
  }

  isAuthenticated() {
    return !!(this.cachedToken && this.cachedUser && this.cachedUser.id);
  }

  getToken() {
    if (!this.cachedToken) this.cachedToken = localStorage.getItem('auth_token');
    return this.cachedToken;
  }

  getCurrentUser() {
    if (!this.cachedUser) {
      try {
        const raw = localStorage.getItem('user_info');
        if (raw) this.cachedUser = JSON.parse(raw);
      } catch {
        this.cachedUser = null;
      }
    }
    return this.cachedUser;
  }

  addAuthHeader(options = {}) {
    const token = this.getToken();
    if (!token) return options;
    return { ...options, headers: { ...(options.headers || {}), Authorization: `Bearer ${token}` } };
  }

  clearAuthData() {
    localStorage.removeItem('auth_token');
    localStorage.removeItem('user_info');
    this.cachedToken = null;
    this.cachedUser = null;
    this.logoutCallbacks.forEach((cb) => {
      try { cb(); } catch (err) { console.error('[authService] logout callback failed', err); }
    });
  }

  onLogout(callback) {
    if (typeof callback === 'function') this.logoutCallbacks.push(callback);
  }

  dispatchAuthStateEvent(isAuthed, user) {
    setTimeout(() => {
      window.dispatchEvent(new CustomEvent('authStateReady', { detail: { isAuthenticated: isAuthed, user } }));
    }, 0);
  }

  updateHeaderUI(isAuthed, user) {
    const setVis = (el, display, vis) => {
      if (!el) return;
      el.style.display = display;
      el.style.visibility = vis;
    };
    const authContainer = document.getElementById('authContainer');
    const userMenu = document.getElementById('userMenu');
    const userDisplayName = document.getElementById('userDisplayName');
    const userNameMenu = document.getElementById('userName');
    const userEmailMenu = document.getElementById('userEmail');
    const logoutMenuItem = document.getElementById('logoutMenuItem');
    const loginBtns = document.querySelectorAll('a[href="/login.html"], a[href="login.html"], .login-btn, .auth-btn.login-btn');
    const regBtns = document.querySelectorAll('a[href="/register.html"], a[href="register.html"], .register-btn, .auth-btn.register-btn');
    const genericContainers = document.querySelectorAll('.auth-buttons');

    if (isAuthed && user) {
      setVis(authContainer, 'none', 'hidden');
      setVis(userMenu, 'block', 'visible');
      if (userDisplayName) userDisplayName.textContent = user.first_name || user.username || 'User';
      if (userNameMenu) userNameMenu.textContent = `${user.first_name || ''} ${user.last_name || ''}`.trim() || user.username || 'User Name';
      if (userEmailMenu && user.email) userEmailMenu.textContent = user.email;
      loginBtns.forEach((b) => setVis(b, 'none', 'hidden'));
      regBtns.forEach((b) => setVis(b, 'none', 'hidden'));
      genericContainers.forEach((c) => { if (c.id !== 'authContainer') setVis(c, 'none', 'hidden'); });
      if (logoutMenuItem) logoutMenuItem.style.display = 'flex';
    } else {
      setVis(authContainer, 'flex', 'visible');
      setVis(userMenu, 'none', 'hidden');
      if (userDisplayName) userDisplayName.textContent = 'User';
      if (userNameMenu) userNameMenu.textContent = 'User Name';
      if (userEmailMenu) userEmailMenu.textContent = '';
      loginBtns.forEach((b) => setVis(b, 'inline-block', 'visible'));
      regBtns.forEach((b) => setVis(b, 'inline-block', 'visible'));
      genericContainers.forEach((c) => { if (c.id !== 'authContainer') setVis(c, 'flex', 'visible'); });
      if (logoutMenuItem) logoutMenuItem.style.display = 'none';
    }
  }

  immediateCssToggle() {
    if (typeof document === 'undefined' || !document.head) return;
    let style = document.getElementById('auth-ui-style');
    if (!style) {
      style = document.createElement('style');
      style.id = 'auth-ui-style';
      document.head.appendChild(style);
    }
    style.textContent = localStorage.getItem('auth_token')
      ? '#authContainer,.auth-buttons,a[href="login.html"],a[href="/login.html"],a[href="register.html"],a[href="/register.html"],.login-btn,.register-btn,.auth-btn.login-btn,.auth-btn.register-btn{display:none!important;visibility:hidden!important}#userMenu,.user-menu{display:block!important;visibility:visible!important}'
      : '#authContainer,.auth-buttons{display:flex!important;visibility:visible!important}a[href="login.html"],a[href="/login.html"],a[href="register.html"],a[href="/register.html"],.login-btn,.register-btn,.auth-btn.login-btn,.auth-btn.register-btn{display:inline-block!important;visibility:visible!important}#userMenu,.user-menu{display:none!important;visibility:hidden!important}';
  }

  async validateTokenAndLoadUser() {
    if (!this.cachedToken) return;
    try {
      const res = await fetch('/api/auth/validate-token', { headers: { Authorization: `Bearer ${this.cachedToken}` } });
      if (!res.ok) throw new Error('Token validation failed');
      const data = await res.json();
      if (data?.valid && data.user) {
        this.cachedUser = data.user;
        localStorage.setItem('user_info', JSON.stringify(this.cachedUser));
      } else {
        this.clearAuthData();
      }
    } catch {
      this.clearAuthData();
    }
  }

  attachDropdownHandlers() {
    if (this.dropdownHandlersAttached) return;
    const logoutMenuItem = document.getElementById('logoutMenuItem');
    const userMenuBtnOrig = document.getElementById('userMenuBtn');
    if (logoutMenuItem || userMenuBtnOrig) this.dropdownHandlersAttached = true;

    if (logoutMenuItem) {
      const clone = logoutMenuItem.cloneNode(true);
      logoutMenuItem.parentNode.replaceChild(clone, logoutMenuItem);
      clone.addEventListener('click', () => this.logout());
    }

    const dropdown = document.getElementById('userMenuDropdown');
    if (userMenuBtnOrig && dropdown) {
      const btn = userMenuBtnOrig.cloneNode(true);
      userMenuBtnOrig.parentNode.replaceChild(btn, userMenuBtnOrig);
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        dropdown.classList.toggle('active');
      });
    }

    if (!this.globalClickListenerAttached) {
      document.addEventListener('click', (e) => {
        const dd = document.getElementById('userMenuDropdown');
        const btn = document.getElementById('userMenuBtn');
        if (dd && btn && dd.classList.contains('active') && !dd.contains(e.target) && !btn.contains(e.target)) {
          dd.classList.remove('active');
        }
      });
      this.globalClickListenerAttached = true;
    }
  }

  attachStorageListener() {
    if (this.storageListenerAttached) return;
    window.addEventListener('storage', (e) => {
      if (e.key === 'auth_token' || e.key === 'user_info') {
        this.readStateFromStorage();
        this.immediateCssToggle();
        this.updateHeaderUI(this.isAuthenticated(), this.cachedUser);
        this.dispatchAuthStateEvent(this.isAuthenticated(), this.cachedUser);
      }
    });
    this.storageListenerAttached = true;
  }

  async ensureRegistrationVisibility() {
    if (this.getToken()) return;
    const forceHide = (el) => {
      if (!el) return;
      el.style.setProperty('display', 'none', 'important');
      el.style.setProperty('visibility', 'hidden', 'important');
      el.setAttribute('hidden', 'true');
      el.setAttribute('aria-hidden', 'true');
    };
    const hideRegistrationUI = () => {
      ['.register-btn', '.auth-btn.register-btn', 'a[href="register.html"]', 'a[href="./register.html"]', 'a[href="/register.html"]', 'a[data-i18n="auth.create_account"]']
        .forEach((sel) => document.querySelectorAll(sel).forEach(forceHide));
      const authLinks = document.querySelector('.auth-links');
      if (authLinks) {
        authLinks.querySelectorAll('a').forEach((a) => {
          const text = (a.textContent || '').trim().toLowerCase();
          if (text === 'create account' || a.getAttribute('href')?.includes('register.html') || a.dataset?.i18n === 'auth.create_account') {
            forceHide(a);
          }
        });
        if (window.location.pathname.includes('login.html') && !authLinks.querySelector('.registration-info')) {
          const info = document.createElement('div');
          info.className = 'registration-info';
          info.innerHTML = '<small>New account registration is currently disabled</small>';
          info.style.cssText = 'color: var(--text-muted); font-size: 0.8em; margin-top: 10px;';
          authLinks.appendChild(info);
        }
      }
    };

    try {
      const res = await fetch('/api/auth/registration-status');
      if (res.ok) {
        const data = await res.json();
        if (!data.enabled) {
          hideRegistrationUI();
          if (!this.registrationObserver && document.body) {
            this.registrationObserver = new MutationObserver(hideRegistrationUI);
            this.registrationObserver.observe(document.body, { childList: true, subtree: true });
          }
        }
      }
    } catch {}
  }

  async initAuth() {
    if (this.initPromise) return this.initPromise;
    if (this.initialized) {
      this.readStateFromStorage();
      this.updateHeaderUI(this.isAuthenticated(), this.cachedUser);
      this.attachDropdownHandlers();
      return;
    }
    this.initPromise = (async () => {
      this.readStateFromStorage();
      this.immediateCssToggle();
      const domReady =
        typeof document !== 'undefined' && document.readyState === 'loading'
          ? new Promise((resolve) => document.addEventListener('DOMContentLoaded', resolve, { once: true }))
          : Promise.resolve();
      await Promise.all([this.validateTokenAndLoadUser(), domReady]);
      this.initialized = true;
      this.immediateCssToggle();
      this.updateHeaderUI(this.isAuthenticated(), this.cachedUser);
      this.attachDropdownHandlers();
      this.attachStorageListener();
      this.dispatchAuthStateEvent(this.isAuthenticated(), this.cachedUser);
      await this.ensureRegistrationVisibility();
    })().finally(() => {
      this.initPromise = null;
    });
    return this.initPromise;
  }

  async login(username, password) {
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data?.message || 'Login failed');
    localStorage.setItem('auth_token', data.token);
    localStorage.setItem('user_info', JSON.stringify(data.user));
    this.readStateFromStorage();
    this.immediateCssToggle();
    this.updateHeaderUI(true, data.user);
    this.dispatchAuthStateEvent(true, data.user);
    return data;
  }

  async logout() {
    const token = this.getToken();
    this.clearAuthData();
    this.immediateCssToggle();
    this.updateHeaderUI(false, null);
    this.dispatchAuthStateEvent(false, null);
    try {
      if (token) await fetch('/api/auth/logout', { method: 'POST', headers: { Authorization: `Bearer ${token}` } });
    } catch {}
    if (window.location.pathname !== '/login.html') window.location.href = 'login.html';
  }
}

const authService = new AuthManager();

window.auth = {
  isAuthenticated: () => authService.isAuthenticated(),
  getCurrentUser: () => authService.getCurrentUser(),
  getToken: () => authService.getToken(),
  login: (u, p) => authService.login(u, p),
  logout: () => authService.logout(),
  onLogout: (cb) => authService.onLogout(cb),
  addAuthHeader: (opts) => authService.addAuthHeader(opts),
  checkAuthState: () => authService.initAuth(),
};

const runInitAuth = () => {
  authService.initAuth();
};
if (!document.readyState || document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', runInitAuth, { once: true });
} else {
  runInitAuth();
}

export default authService;
