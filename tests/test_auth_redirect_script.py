"""AUTH-03 & OIDC redirect page regressions.

ba00a85 put an `await` inside a plain (non-async) DOMContentLoaded
callback, so the whole inline script failed to parse and OIDC SSO
stalled at "Authenticating, please wait...". The callback must stay
async, inline scripts must keep passing node --check, the page layout
must keep the footer below the centered card (column flex, no
footer-fix.js / .error-message collisions), all backend oidc_error codes
must be handled, and late i18nReady events must translate dynamic status
and error copy cleanly.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PAGE = REPO / "frontend" / "auth-redirect.html"
LOGIN_PAGE = REPO / "frontend" / "login.html"
OIDC_HANDLER = REPO / "backend" / "oidc_handler.py"


def _inline_scripts():
    html = PAGE.read_text(encoding="utf-8")
    return re.findall(r"<script>(.*?)</script>", html, re.S)


def test_auth_redirect_callback_is_async():
    html = PAGE.read_text(encoding="utf-8")
    assert "addEventListener('DOMContentLoaded', async function" in html


def test_auth_redirect_inline_scripts_parse():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    scripts = _inline_scripts()
    assert scripts, "no inline scripts found in auth-redirect.html"
    with tempfile.NamedTemporaryFile(
            "w", suffix=".js", delete=False, encoding="utf-8") as tmp:
        tmp.write("\n;\n".join(scripts))
        path = tmp.name
    try:
        r = subprocess.run([node, "--check", path],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    finally:
        os.unlink(path)


def test_auth_redirect_layout_and_footer_do_not_collide():
    html = PAGE.read_text(encoding="utf-8")
    # Column flex layout keeps the footer pinned cleanly below the card
    assert "flex-direction: column;" in html
    assert "min-height: 100vh;" in html
    assert not re.search(r"(?<![-\w])height:\s*100vh;", html)
    # Avoid fighting footer-fix.js inline styles and global .error-message padding
    assert "footer-fix.js" not in html
    assert "applyFooterStyles" not in html
    assert 'class="error-message"' not in html
    assert 'class="oidc-error-box"' in html
    # Semantic landmarks and favicon/theme parity
    assert "<main class=\"oidc-main\">" in html
    assert '<h1 id="statusMessage"' in html
    assert 'rel="shortcut icon"' in html


def test_all_backend_oidc_errors_are_handled_in_frontend():
    backend_src = OIDC_HANDLER.read_text(encoding="utf-8")
    backend_errors = sorted(set(re.findall(r"oidc_error=([a-z0-9_]+)", backend_src)))
    assert backend_errors, "expected oidc_error codes in backend/oidc_handler.py"

    auth_redirect_html = PAGE.read_text(encoding="utf-8")
    login_html = LOGIN_PAGE.read_text(encoding="utf-8")

    missing_redirect = [e for e in backend_errors if f"case '{e}':" not in auth_redirect_html]
    missing_login = [e for e in backend_errors if f"case '{e}':" not in login_html]
    assert not missing_redirect, f"Unhandled oidc_error in auth-redirect.html: {missing_redirect}"
    assert not missing_login, f"Unhandled oidc_error in login.html: {missing_login}"


def test_auth_redirect_runtime_flows_in_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    scripts = _inline_scripts()
    main_script = max(scripts, key=len)

    harness = f"""
    const vm = require('vm');
    const MAIN_SCRIPT = {json.dumps(main_script)};

    function makeEl(id, attrs = {{}}) {{
      const a = Object.assign({{}}, attrs);
      return {{
        id,
        textContent: '',
        style: {{}},
        getAttribute: (k) => (k in a ? a[k] : null),
        setAttribute: (k, v) => {{ a[k] = String(v); }},
        removeAttribute: (k) => {{ delete a[k]; }},
      }};
    }}

    function createEnv({{ search, fetchImpl }}) {{
      const els = {{
        oidcCard: makeEl('oidcCard', {{ 'data-state': 'loading' }}),
        progressBar: makeEl('progressBar'),
        statusMessage: makeEl('statusMessage', {{ 'data-i18n': 'auth.authenticating_wait' }}),
        errorMessage: makeEl('errorMessage'),
        loginLink: makeEl('loginLink'),
      }};
      const docListeners = {{}};
      const winListeners = {{}};
      const storage = new Map();
      const session = new Map([['oidcSkipAttempt', '12345']]);
      const replacedUrls = [];
      const historyCalls = [];
      const timers = [];

      const windowObj = {{
        location: {{ search, pathname: '/auth-redirect.html', replace: (u) => replacedUrls.push(u) }},
        history: {{ replaceState: (_s, _t, u) => historyCalls.push(u) }},
        addEventListener: (ev, fn) => {{ (winListeners[ev] = winListeners[ev] || []).push(fn); }},
        dispatchEvent: (ev) => {{ (winListeners[ev] || []).forEach(fn => fn()); }},
        i18n: {{}},
      }};

      const documentObj = {{
        title: 'Authenticating...',
        getElementById: (id) => els[id] || null,
        addEventListener: (ev, fn) => {{ (docListeners[ev] = docListeners[ev] || []).push(fn); }},
      }};

      const sandbox = {{
        window: windowObj,
        document: documentObj,
        URLSearchParams,
        AbortController,
        localStorage: {{
          getItem: (k) => (storage.has(k) ? storage.get(k) : null),
          setItem: (k, v) => storage.set(k, String(v)),
          removeItem: (k) => storage.delete(k),
        }},
        sessionStorage: {{
          getItem: (k) => (session.has(k) ? session.get(k) : null),
          setItem: (k, v) => session.set(k, String(v)),
          removeItem: (k) => session.delete(k),
        }},
        fetch: fetchImpl,
        setTimeout: (fn, ms) => {{ timers.push({{ fn, ms }}); return timers.length; }},
        clearTimeout: () => {{}},
        console: {{ error: () => {{}}, log: () => {{}}, warn: () => {{}} }},
      }};
      vm.runInNewContext(MAIN_SCRIPT, sandbox);
      return {{ els, docListeners, windowObj, documentObj, storage, session, replacedUrls, historyCalls, timers }};
    }}

    (async () => {{
      // 1. OIDC error + late i18nReady translates status and error without reverting
      const errEnv = createEnv({{ search: '?oidc_error=account_inactive', fetchImpl: async () => {{ throw new Error('unused'); }} }});
      await errEnv.docListeners.DOMContentLoaded[0]();
      if (errEnv.els.oidcCard.getAttribute('data-state') !== 'error') throw new Error('expected error state');
      if (errEnv.els.statusMessage.getAttribute('data-i18n') !== null) throw new Error('data-i18n should be removed');
      if (errEnv.els.statusMessage.textContent !== 'SSO Login Failed') throw new Error('unexpected initial error heading');
      if (!errEnv.els.errorMessage.textContent.includes('inactive')) throw new Error('unexpected initial error body');
      if (errEnv.els.loginLink.style.display !== 'inline-flex') throw new Error('loginLink should be visible');

      const fr = {{
        'app_title': 'Warracker',
        'auth.sso_login_failed': 'Échec de la connexion SSO',
        'auth.sso_err_account_inactive': 'Votre compte est inactif. Veuillez contacter votre administrateur.',
      }};
      errEnv.windowObj.i18n.t = (k) => fr[k] || k;
      errEnv.windowObj.dispatchEvent('i18nReady');
      if (errEnv.els.statusMessage.textContent !== fr['auth.sso_login_failed']) {{
        throw new Error('late i18nReady did not translate statusMessage: ' + errEnv.els.statusMessage.textContent);
      }}
      if (errEnv.els.errorMessage.textContent !== fr['auth.sso_err_account_inactive']) {{
        throw new Error('late i18nReady did not translate errorMessage: ' + errEnv.els.errorMessage.textContent);
      }}

      // 2. Successful code exchange scrubs URL, stores session, transitions to success, redirects via replace
      const seenRequests = [];
      const okEnv = createEnv({{
        search: '?code=single-use-xyz&new_user=true',
        fetchImpl: async (url, opts) => {{
          seenRequests.push({{ url, opts }});
          if (url === '/api/auth/oidc-exchange') {{
            return {{ ok: true, status: 200, json: async () => ({{ token: 'jwt-123', new_user: true }}) }};
          }}
          if (url === '/api/auth/validate-token') {{
            return {{ ok: true, status: 200, json: async () => ({{ valid: true, user: {{ id: 42, username: 'ada' }} }}) }};
          }}
          throw new Error('unexpected url: ' + url);
        }},
      }});
      await okEnv.docListeners.DOMContentLoaded[0]();
      if (okEnv.historyCalls[0] !== '/auth-redirect.html') throw new Error('expected code to be scrubbed from URL');
      if (okEnv.storage.get('auth_token') !== 'jwt-123') throw new Error('auth_token not stored');
      if (JSON.parse(okEnv.storage.get('user_info')).id !== 42) throw new Error('user_info not stored');
      if (okEnv.session.has('oidcSkipAttempt')) throw new Error('oidcSkipAttempt should be cleared on success');
      if (okEnv.els.oidcCard.getAttribute('data-state') !== 'success') throw new Error('expected success state');
      if (okEnv.els.progressBar.style.width !== '100%') throw new Error('expected 100% progress bar');
      if (!okEnv.els.statusMessage.textContent.includes('Account created')) throw new Error('expected new user message');
      const redirectTimer = okEnv.timers.find(t => t.ms === 1000);
      if (!redirectTimer) throw new Error('expected 1000ms redirect timer');
      redirectTimer.fn();
      if (okEnv.replacedUrls[0] !== 'index.html') throw new Error('expected window.location.replace(index.html)');

      // 3. Expired code exchange transitions to error state and exposes Return to Login
      const expEnv = createEnv({{
        search: '?code=expired-code',
        fetchImpl: async () => ({{ ok: false, status: 400, json: async () => ({{ error: 'expired' }}) }}),
      }});
      await expEnv.docListeners.DOMContentLoaded[0]();
      if (expEnv.els.oidcCard.getAttribute('data-state') !== 'error') throw new Error('expected error state on 400');
      if (expEnv.els.errorMessage.style.display !== 'block') throw new Error('errorMessage should be visible');
      if (expEnv.els.loginLink.style.display !== 'inline-flex') throw new Error('loginLink should be visible on error');
    }})().catch(err => {{ console.error(err); process.exit(1); }});
    """

    r = subprocess.run([node, "-e", harness], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout
