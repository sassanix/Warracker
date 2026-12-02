"""Performance & deduplication regression tests for warranty data loading.

Guards against regressions that previously made warranty data slow to load:
- Backend N+1 queries (2N+1 queries + per-row correlated subqueries) in
  warranties_routes.py and statistics_routes.py.
- Redundant connection release + re-acquire inside global endpoints.
- Unindexed OR full-table scans on product_photo_path in file_routes.py.
- Double auth DB queries in token_required when validating session jti.
- Frontend triple authStateReady dispatches, duplicate loadWarranties calls,
  sequential startup waterfalls, and unthrottled duplicate secure-image fetches.
"""
import json
import shutil
import subprocess
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BACKEND = REPO / "backend"
FRONTEND = REPO / "frontend"


class _FakeCursor:
    def __init__(self, responses):
        self.responses = list(responses)
        self.executed = []
        self._current = []
        self.description = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if not self.responses:
            raise AssertionError(f"Unexpected extra SQL query #{len(self.executed)}: {sql}")
        item = self.responses.pop(0)
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], list):
            self.description, self._current = item
        else:
            self._current = item

    def fetchall(self):
        return list(self._current)

    def fetchone(self):
        return self._current[0] if self._current else None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_warranties_routes_uses_batched_hydration_without_n_plus_one():
    src = (BACKEND / "warranties_routes.py").read_text(encoding="utf-8")
    assert "def _hydrate_warranty_rows(" in src
    assert "WHERE warranty_id = ANY(%s)" in src
    assert "WHERE wt.warranty_id = ANY(%s)" in src
    assert "include_archived = request.args.get('include_archived', '').lower() == 'true'" in src
    # Global endpoints must not release and immediately re-acquire a DB connection
    global_block = src[src.index("def get_global_warranties("):src.index("@warranties_bp.route('/currencies'")]
    assert "Release the connection since we'll get a new one below" not in global_block
    assert "SELECT COUNT(*) FROM warranty_expiry_history" not in global_block
    assert "SELECT COUNT(*) FROM warranty_note_entries" not in global_block


def test_statistics_routes_uses_single_pass_filter_and_batched_hydration():
    src = (BACKEND / "statistics_routes.py").read_text(encoding="utf-8")
    assert "def _batch_hydrate_stats_warranties(" in src
    assert "def _fetch_user_stats_prefs(" in src
    assert "COUNT(*) FILTER (WHERE w.archived_at IS NULL)" in src
    assert "WHERE warranty_id = ANY(%s)" in src
    assert "Release the connection since we'll get a new one below" not in src


def test_file_routes_uses_indexed_product_photo_fast_path():
    src = (BACKEND / "file_routes.py").read_text(encoding="utf-8")
    check_fn = src[src.index("def _check_file_access("):src.index("def _check_file_authorization(")]
    assert "FROM warranties w WHERE w.product_photo_path = %s" in check_fn
    assert "SELECT product_photo_path, invoice_path, manual_path FROM warranties WHERE id = %s" not in check_fn


def test_auth_utils_validates_user_and_session_in_single_query():
    src = (BACKEND / "auth_utils.py").read_text(encoding="utf-8")
    assert "AS session_valid" in src
    assert "WHERE s.user_id = u.id" in src


def test_hydrate_warranty_rows_constant_query_count_scales_o1():
    """Hydrating 25 warranties must run exact constant 5 batched queries (not 2N=50)."""
    # Extract and test _hydrate_warranty_rows directly without requiring psycopg2
    import types

    src = (BACKEND / "warranties_routes.py").read_text(encoding="utf-8")
    start = src.index("def _hydrate_warranty_rows(")
    end = src.index("\n@warranties_bp.route('/warranties'", start)
    ns = {"datetime": datetime, "date": date, "Decimal": Decimal}
    exec(src[start:end], ns)
    hydrate = ns["_hydrate_warranty_rows"]

    columns = [
        "id", "product_name", "purchase_date", "purchase_price", "user_id",
        "username", "email", "first_name", "last_name",
        "other_document_path", "other_document_url", "paperless_other_id",
    ]
    rows = [
        (i, f"Item {i}", date(2025, 1, 1), Decimal("99.95"), 1 if i % 2 else 2,
         f"u{i}", f"u{i}@example.com", "First", "Last",
         f"uploads/other_{i}.pdf", "https://example.com/o", i)
        for i in range(1, 26)
    ]
    cur = _FakeCursor([
        [(1, "SN-1A"), (1, "SN-1B"), (2, "SN-2A")],            # serial_numbers
        [(1, 10, "Electronics", "#3498db")],                    # tags
        [(1, "OPEN"), (2, "FINISHED")],                         # warranty_claims
        [(1, 3)],                                               # warranty_expiry_history
        [(1, 2), (2, 1)],                                       # warranty_note_entries
    ])

    result = hydrate(
        cur,
        rows,
        columns,
        viewer_user_id=1,
        viewer_is_admin=False,
        include_user_display_name=True,
        redact_non_owner_private=True,
    )

    assert len(cur.executed) == 5, f"Expected O(1)=5 batched queries, got {len(cur.executed)}"
    assert len(result) == 25
    by_id = {w["id"]: w for w in result}
    assert by_id[1]["serial_numbers"] == ["SN-1A", "SN-1B"]
    assert by_id[1]["tags"] == [{"id": 10, "name": "Electronics", "color": "#3498db"}]
    assert by_id[1]["claim_status_summary"] == "OPEN"
    assert by_id[1]["expiry_change_count"] == 3
    assert by_id[1]["note_entry_count"] == 2
    assert by_id[1]["purchase_price"] == 99.95
    assert by_id[1]["purchase_date"] == "2025-01-01"
    assert by_id[1]["email"] == "u1@example.com"  # owner keeps private fields
    # Non-owner row has private fields redacted and defaults populated
    assert by_id[2]["claim_status_summary"] == "FINISHED"
    assert by_id[2]["expiry_change_count"] == 0
    assert by_id[2]["note_entry_count"] == 1
    assert "email" not in by_id[2]
    assert by_id[2]["other_document_path"] is None
    assert by_id[2]["other_document_url"] is None
    assert by_id[2]["paperless_other_id"] is None
    # Unmatched row gets clean defaults
    assert by_id[3]["serial_numbers"] == []
    assert by_id[3]["tags"] == []
    assert by_id[3]["claim_status_summary"] == "NO_CLAIMS"
    assert by_id[3]["expiry_change_count"] == 0
    assert by_id[3]["note_entry_count"] == 0

    # Empty result executes 0 child queries
    empty_cur = _FakeCursor([])
    assert hydrate(empty_cur, [], columns) == []
    assert len(empty_cur.executed) == 0


def test_batch_hydrate_stats_warranties_constant_query_count():
    """Hydrating 20 statistics warranties must execute O(1)=3 batched queries (not 2N=40)."""
    src = (BACKEND / "statistics_routes.py").read_text(encoding="utf-8")
    start = src.index("def _batch_hydrate_stats_warranties(")
    end = src.index("\n@statistics_bp.route('/statistics'", start)
    ns = {"datetime": datetime, "date": date, "Decimal": Decimal}
    exec(src[start:end], ns)
    hydrate = ns["_batch_hydrate_stats_warranties"]

    columns = [
        "id", "product_name", "purchase_date", "expiration_date", "purchase_price", "user_id",
        "username", "email", "first_name", "last_name",
        "other_document_path", "other_document_url", "paperless_other_id",
    ]
    rows = [
        (i, f"Product {i}", date(2025, 2, 1), date(2027, 2, 1), Decimal("50.00"), 1 if i % 2 else 2,
         f"user{i}", f"user{i}@example.com", "Ada", "Lovelace",
         f"uploads/doc_{i}.pdf", "https://example.com/doc", i)
        for i in range(1, 21)
    ]
    cur = _FakeCursor([
        [(1, "S1"), (1, "S2"), (2, "S3")],          # serial_numbers
        [(1, 5, "Home", "#22c55e")],                # tags
        [(1, 2)],                                   # expiry_change_count
    ])

    result = hydrate(
        cur,
        rows,
        columns,
        viewer_user_id=1,
        viewer_is_admin=False,
        include_user_display_name=True,
        redact_non_owner_private=True,
    )

    assert len(cur.executed) == 3, f"Expected O(1)=3 batched queries, got {len(cur.executed)}"
    assert len(result) == 20
    by_id = {w["id"]: w for w in result}
    assert by_id[1]["serial_numbers"] == ["S1", "S2"]
    assert by_id[1]["tags"] == [{"id": 5, "name": "Home", "color": "#22c55e"}]
    assert by_id[1]["expiry_change_count"] == 2
    assert by_id[1]["email"] == "user1@example.com"
    assert "email" not in by_id[2]
    assert by_id[2]["other_document_path"] is None
    assert by_id[3]["serial_numbers"] == []
    assert by_id[3]["tags"] == []
    assert by_id[3]["expiry_change_count"] == 0

    empty_cur = _FakeCursor([])
    assert hydrate(empty_cur, [], columns) == []
    assert len(empty_cur.executed) == 0


def test_check_file_access_indexed_photo_fast_path_and_authorization():
    """Product photos hit the indexed fast path in 1 query for owners without OR scans."""
    import logging

    src = (BACKEND / "file_routes.py").read_text(encoding="utf-8")
    start = src.index("def _check_file_access(")
    end = src.index("\ndef _check_file_authorization(", start)
    ns = {"logger": logging.getLogger("test_file_access")}
    exec(src[start:end], ns)
    check_access = ns["_check_file_access"]

    # Owner photo hit -> returns 'ok' in exactly 1 indexed query (never runs OR fallback)
    owner_cur = _FakeCursor([[(10, 42, True)]])
    assert check_access(owner_cur, "uploads/photo.jpg", user_id=42, is_admin=False) == "ok"
    assert len(owner_cur.executed) == 1
    assert "WHERE w.product_photo_path = %s" in owner_cur.executed[0][0]

    # Non-owner photo hit with global view enabled -> 2 queries (photo + site_settings), no OR scan
    shared_cur = _FakeCursor([
        [(10, 99, True)],
        [("global_view_enabled", "true"), ("global_view_admin_only", "false")],
    ])
    assert check_access(shared_cur, "uploads/photo.jpg", user_id=42, is_admin=False) == "ok"
    assert len(shared_cur.executed) == 2

    # Non-owner private other_document_path -> still forbidden even when global view is enabled
    private_cur = _FakeCursor([
        [],  # product_photo_path miss
        [(10, 99, False)],  # other_document_path hit (is_shared=False)
    ])
    assert check_access(private_cur, "uploads/private.pdf", user_id=42, is_admin=False) == "forbidden"

    # Unreferenced file -> blocked even for admins
    unref_cur = _FakeCursor([[], [], []])
    assert check_access(unref_cur, "uploads/.secret_key", user_id=1, is_admin=True) == "not_found"


def test_frontend_auth_and_image_deduplication_runtime_in_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    auth_url = (FRONTEND / "js" / "services" / "authService.js").as_uri()
    api_url = (FRONTEND / "js" / "services" / "apiService.js").as_uri()
    paperless_url = (FRONTEND / "js" / "components" / "paperless.js").as_uri()
    tag_manager_url = (FRONTEND / "js" / "components" / "tagManager.js").as_uri()
    store_url = (FRONTEND / "js" / "store.js").as_uri()
    controller_url = (FRONTEND / "js" / "controllers" / "warrantyListController.js").as_uri()

    script = f"""
    const listeners = {{ doc: {{}}, win: {{}} }};
    const storage = new Map([
      ['auth_token', 'tok-123'],
      ['user_info', JSON.stringify({{ id: 1, username: 'alice' }})],
    ]);
    let validateCount = 0;
    let authEvents = 0;
    let tagsFetchCount = 0;
    let globalViewStatusCount = 0;
    let paperlessStatusCount = 0;
    let warrantiesFetchCount = 0;
    let activeImageFetches = 0;
    let maxConcurrentImages = 0;
    const fetchedImageUrls = [];
    const revokedUrls = [];
    let blobSeq = 0;

    globalThis.localStorage = {{
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    }};
    globalThis.CustomEvent = class CustomEvent {{
      constructor(type, opts) {{ this.type = type; this.detail = opts && opts.detail; }}
    }};
    globalThis.Headers = Headers;
    globalThis.URL = Object.assign(URL, {{
      createObjectURL: () => `blob:img-${{++blobSeq}}`,
      revokeObjectURL: (u) => revokedUrls.push(u),
    }});
    globalThis.document = {{
      readyState: 'complete',
      head: {{ appendChild: () => {{}} }},
      body: {{}},
      createElement: () => ({{ style: {{ setProperty: () => {{}} }} }}),
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: (ev, fn) => {{ (listeners.doc[ev] = listeners.doc[ev] || []).push(fn); }},
    }};
    globalThis.window = {{
      location: {{ pathname: '/index.html', origin: 'http://localhost' }},
      addEventListener: (ev, fn) => {{ (listeners.win[ev] = listeners.win[ev] || []).push(fn); }},
      dispatchEvent: (ev) => {{
        if (ev.type === 'authStateReady') authEvents += 1;
        (listeners.win[ev.type] || []).forEach(fn => fn(ev));
      }},
      fetch: async (url) => {{
        const s = String(url);
        if (s === '/api/auth/validate-token') {{
          validateCount += 1;
          await new Promise(r => setTimeout(r, 15));
          return {{ ok: true, status: 200, json: async () => ({{ valid: true, user: {{ id: 1, username: 'alice' }} }}) }};
        }}
        if (s === '/api/tags') {{
          tagsFetchCount += 1;
          await new Promise(r => setTimeout(r, 10));
          return {{ ok: true, status: 200, json: async () => ([]) }};
        }}
        if (s === '/api/settings/global-view-status') {{
          globalViewStatusCount += 1;
          await new Promise(r => setTimeout(r, 10));
          return {{ ok: true, status: 200, json: async () => ({{ enabled: true }}) }};
        }}
        if (s === '/api/paperless/status') {{
          paperlessStatusCount += 1;
          await new Promise(r => setTimeout(r, 10));
          return {{ ok: true, status: 200, json: async () => ({{ paperless_enabled: false }}) }};
        }}
        if (s.startsWith('/api/warranties')) {{
          warrantiesFetchCount += 1;
          return {{ ok: true, status: 200, json: async () => ([]) }};
        }}
        if (s.startsWith('/api/secure-file/')) {{
          fetchedImageUrls.push(s);
          activeImageFetches += 1;
          if (activeImageFetches > maxConcurrentImages) maxConcurrentImages = activeImageFetches;
          await new Promise(r => setTimeout(r, 20));
          activeImageFetches -= 1;
          return {{ ok: true, status: 200, blob: async () => ({{}}) }};
        }}
        return {{ ok: true, status: 200, json: async () => ([]) }};
      }},
    }};
    globalThis.fetch = (...args) => globalThis.window.fetch(...args);

    const authMod = await import({json.dumps(auth_url)});
    const authService = authMod.default;

    // Simulate bootstrap.js + auth.js + authService.js all calling initAuth concurrently
    await Promise.all([
      authService.initAuth(),
      authService.initAuth(),
      globalThis.window.auth.checkAuthState(true),
    ]);
    await new Promise(r => setTimeout(r, 30));
    // Subsequent call after initialization must NOT re-fire authStateReady
    await authService.initAuth();
    await new Promise(r => setTimeout(r, 30));

    if (validateCount !== 1) throw new Error(`Expected 1 validate-token call, got ${{validateCount}}`);
    if (authEvents !== 1) throw new Error(`Expected 1 authStateReady event, got ${{authEvents}}`);

    // Verify listWarranties includeArchived URL formatting
    const seenUrls = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url, opts) => {{ seenUrls.push(url); return origFetch(url, opts); }};
    const apiMod = await import({json.dumps(api_url)});
    await apiMod.listWarranties({{ scope: 'personal', includeArchived: true }});
    await apiMod.listWarranties({{ scope: 'global', includeArchived: true }});
    await apiMod.listWarranties({{ scope: 'personal', archived: true }});
    if (seenUrls[0] !== '/api/warranties?include_archived=true') throw new Error('bad personal includeArchived url: ' + seenUrls[0]);
    if (seenUrls[1] !== '/api/warranties/global?include_archived=true') throw new Error('bad global includeArchived url: ' + seenUrls[1]);
    if (seenUrls[2] !== '/api/warranties/archived') throw new Error('bad archived url: ' + seenUrls[2]);
    globalThis.fetch = origFetch;
    warrantiesFetchCount = 0;

    // Verify tagManager.loadTags coalesces concurrent calls and caches empty tag lists
    const tagMod = await import({json.dumps(tag_manager_url)});
    await Promise.all([tagMod.loadTags(), tagMod.loadTags(), tagMod.loadTags()]);
    await tagMod.loadTags();
    if (tagsFetchCount !== 1) throw new Error(`Expected 1 /api/tags call, got ${{tagsFetchCount}}`);

    // Verify warrantyListController:
    // 1) updateFilter before initial loadWarranties must NOT trigger a premature fetch
    // 2) initViewControls coalesces concurrent and repeated calls to 1 /api/settings/global-view-status
    const storeMod = await import({json.dumps(store_url)});
    const ctrlMod = await import({json.dumps(controller_url)});
    ctrlMod.init();
    storeMod.updateFilter('status', 'all');
    ctrlMod.applyFilters();
    if (warrantiesFetchCount !== 0) {{
      throw new Error(`Expected 0 premature warranty fetches before initial load, got ${{warrantiesFetchCount}}`);
    }}
    await Promise.all([ctrlMod.initViewControls(), ctrlMod.initViewControls()]);
    await ctrlMod.initViewControls();
    if (globalViewStatusCount !== 1) {{
      throw new Error(`Expected 1 /api/settings/global-view-status call, got ${{globalViewStatusCount}}`);
    }}

    // Verify Paperless status check caches resolved result across repeated calls
    const paperlessMod = await import({json.dumps(paperless_url)});
    await Promise.all([paperlessMod.checkPaperlessNgxStatus(), paperlessMod.checkPaperlessNgxStatus()]);
    await paperlessMod.checkPaperlessNgxStatus();
    if (paperlessStatusCount !== 1) {{
      throw new Error(`Expected 1 /api/paperless/status call, got ${{paperlessStatusCount}}`);
    }}

    // Verify secure image deduplication & concurrency limit (<= 4) & no cached blob revocation
    const imgs = Array.from({{ length: 8 }}, (_, i) => {{
      const attrs = {{ 'data-secure-src': `/api/secure-file/p${{i % 6}}.jpg` }};
      const classes = new Set();
      return {{
        src: '',
        style: {{}},
        classList: {{
          contains: (c) => classes.has(c),
          add: (c) => classes.add(c),
          remove: (c) => classes.delete(c),
        }},
        getAttribute: (k) => attrs[k] || null,
        setAttribute: (k, v) => {{ attrs[k] = v; }},
        removeAttribute: (k) => {{ delete attrs[k]; }},
      }};
    }});
    globalThis.document.querySelectorAll = (sel) => (sel.includes('secure-image') ? imgs : []);
    await Promise.all([
      paperlessMod.loadSecureImages(),
      paperlessMod.loadSecureImages(),
    ]);
    if (fetchedImageUrls.length !== 6) {{
      throw new Error(`Expected 6 deduplicated image fetches for 6 unique URLs across 2 parallel calls, got ${{fetchedImageUrls.length}}`);
    }}
    if (maxConcurrentImages > 4) {{
      throw new Error(`Expected max concurrency <= 4, saw ${{maxConcurrentImages}}`);
    }}
    // Re-running loadSecureImages after images lose .loaded must reuse cache without revoking cached blob URLs
    imgs[0].classList.remove('loaded');
    await paperlessMod.loadSecureImages();
    if (fetchedImageUrls.length !== 6) throw new Error('Expected cached image reuse on second render');
    if (revokedUrls.length !== 0) throw new Error('Cached blob URL should not have been revoked');
    """

    r = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout


def test_scope_switch_race_and_non_owner_editability_in_node():
    """Switching Global -> Personal must never leave global warranties visible or editable."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    # Static defense-in-depth checks across index.html, claims.js, script.js, status.js
    index_html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert "if (window.warrantyListController) return;" in index_html

    claims_src = (FRONTEND / "js" / "components" / "claims.js").read_text(encoding="utf-8")
    assert "!globalView ||" not in claims_src

    script_src = (FRONTEND / "script.js").read_text(encoding="utf-8")
    assert "!isGlobalView || (warranty.user_id === currentUserId)" not in script_src

    status_src = (FRONTEND / "status.js").read_text(encoding="utf-8")
    assert "let dashboardLoadSeq = 0;" in status_src
    assert "let scopeSwitchToken = 0;" in status_src

    auth_url = (FRONTEND / "js" / "services" / "authService.js").as_uri()
    store_url = (FRONTEND / "js" / "store.js").as_uri()
    controller_url = (FRONTEND / "js" / "controllers" / "warrantyListController.js").as_uri()
    renderer_url = (FRONTEND / "js" / "components" / "warrantyRenderer.js").as_uri()

    script = f"""
    const listeners = {{ doc: {{}}, win: {{}} }};
    const storage = new Map([
      ['auth_token', 'tok-user-2'],
      ['user_info', JSON.stringify({{ id: 2, username: 'alice', is_admin: false }})],
      ['user_viewScope', 'global'],
    ]);
    let listInnerHtml = '';
    const renderedCards = [];

    globalThis.localStorage = {{
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    }};
    globalThis.CustomEvent = class CustomEvent {{
      constructor(type, opts) {{ this.type = type; this.detail = opts && opts.detail; }}
    }};
    globalThis.Headers = Headers;
    const makeEl = (tag = 'div') => {{
      const classes = new Set();
      const children = [];
      return {{
        tagName: tag.toUpperCase(),
        dataset: {{}},
        style: {{ setProperty: () => {{}} }},
        _innerHTML: '',
        get innerHTML() {{ return this._innerHTML; }},
        set innerHTML(v) {{ this._innerHTML = String(v); if (v === '') children.length = 0; }},
        textContent: '',
        children,
        className: '',
        classList: {{
          toggle: (c, f) => (f === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (f ? classes.add(c) : classes.delete(c))),
          add: (c) => classes.add(c),
          remove: (c) => classes.delete(c),
          contains: (c) => classes.has(c),
        }},
        setAttribute: () => {{}},
        getAttribute: () => null,
        appendChild: (node) => {{
          if (node && node._fragmentChildren) {{
            children.push(...node._fragmentChildren);
          }} else {{
            children.push(node);
          }}
          return node;
        }},
        querySelectorAll: () => [],
        getBoundingClientRect: () => ({{ height: 100 }}),
      }};
    }};
    const warrantiesListEl = makeEl('div');
    globalThis.document = {{
      readyState: 'complete',
      head: {{ appendChild: () => {{}} }},
      body: makeEl('body'),
      createElement: (tag) => makeEl(tag),
      createDocumentFragment: () => ({{
        _fragmentChildren: [],
        appendChild(child) {{ this._fragmentChildren.push(child); return child; }},
      }}),
      getElementById: (id) => (id === 'warrantiesList' ? warrantiesListEl : null),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: (ev, fn) => {{ (listeners.doc[ev] = listeners.doc[ev] || []).push(fn); }},
    }};

    let globalDelay = 120;
    let statusCheckDelay = 0;
    let abortedUrls = [];
    const ADMIN_WARRANTY = {{
      id: 101,
      user_id: 1,
      user_display_name: 'admin',
      product_name: 'Admin Laptop',
      purchase_date: '2025-01-01',
      expiration_date: '2027-01-01',
      is_lifetime: false,
      serial_numbers: [],
      tags: [],
      is_archived: false,
    }};

    globalThis.window = {{
      location: {{ pathname: '/index.html', origin: 'http://localhost' }},
      addEventListener: (ev, fn) => {{ (listeners.win[ev] = listeners.win[ev] || []).push(fn); }},
      dispatchEvent: (ev) => {{ (listeners.win[ev.type] || []).forEach(fn => fn(ev)); }},
      fetch: async (url, opts = {{}}) => {{
        const s = String(url);
        if (s === '/api/auth/validate-token') {{
          return {{ ok: true, status: 200, json: async () => ({{ valid: true, user: {{ id: 2, username: 'alice', is_admin: false }} }}) }};
        }}
        if (s === '/api/settings/global-view-status') {{
          if (statusCheckDelay) await new Promise(r => setTimeout(r, statusCheckDelay));
          return {{ ok: true, status: 200, json: async () => ({{ enabled: true }}) }};
        }}
        if (s.startsWith('/api/warranties/global')) {{
          return await new Promise((resolve, reject) => {{
            const timer = setTimeout(() => {{
              resolve({{ ok: true, status: 200, json: async () => ([ADMIN_WARRANTY]) }});
            }}, globalDelay);
            if (opts.signal) {{
              opts.signal.addEventListener('abort', () => {{
                clearTimeout(timer);
                abortedUrls.push(s);
                const err = new Error('Aborted');
                err.name = 'AbortError';
                reject(err);
              }}, {{ once: true }});
            }}
          }});
        }}
        if (s.startsWith('/api/warranties')) {{
          await new Promise(r => setTimeout(r, 10));
          return {{ ok: true, status: 200, json: async () => ([]) }};
        }}
        return {{ ok: true, status: 200, json: async () => ([]) }};
      }},
    }};
    globalThis.fetch = (...args) => globalThis.window.fetch(...args);

    const authMod = await import({json.dumps(auth_url)});
    await authMod.default.initAuth();
    const storeMod = await import({json.dumps(store_url)});
    const ctrlMod = await import({json.dumps(controller_url)});
    const rendererMod = await import({json.dumps(renderer_url)});

    // 1) Defense in depth: even when isGlobalView is false, a warranty owned by another user
    // must NEVER render edit/delete controls.
    storeMod.setIsGlobalView(false);
    rendererMod.renderWarrantiesList([ADMIN_WARRANTY]);
    const cardHtml = warrantiesListEl.children.map(c => c.innerHTML).join('');
    if (cardHtml.includes('edit-btn') || cardHtml.includes('delete-btn')) {{
      throw new Error('Non-owner warranty rendered edit/delete controls in personal view: ' + cardHtml);
    }}
    if (!cardHtml.includes('action-btn-placeholder')) {{
      throw new Error('Expected view-only placeholder for non-owner warranty');
    }}

    // 2) Race: slow Global load superseded by fast Personal switch must abort Global and
    // leave Personal empty with isGlobalView=false.
    const slowGlobal = ctrlMod.loadWarranties(true, {{ scopeOverride: 'global' }});
    await new Promise(r => setTimeout(r, 20));
    await ctrlMod.switchToPersonalView();
    await slowGlobal;
    await new Promise(r => setTimeout(r, 150));
    if (storeMod.getIsGlobalView() !== false) {{
      throw new Error('Expected isGlobalView=false after switching to personal');
    }}
    if (storeMod.getWarranties().length !== 0) {{
      throw new Error('Stale global warranties leaked into personal view: ' + JSON.stringify(storeMod.getWarranties()));
    }}
    if (abortedUrls.length !== 1) {{
      throw new Error('Expected superseded global request to be aborted, saw: ' + JSON.stringify(abortedUrls));
    }}

    // 3) Race: slow switchToGlobalView (waiting on /api/settings/global-view-status) superseded
    // by switchToPersonalView must NOT flip back to Global when global-view-status resolves.
    statusCheckDelay = 80;
    globalDelay = 10;
    const staleGlobalClick = ctrlMod.switchToGlobalView();
    await new Promise(r => setTimeout(r, 15));
    await ctrlMod.switchToPersonalView();
    await staleGlobalClick;
    await new Promise(r => setTimeout(r, 120));
    if (storeMod.getIsGlobalView() !== false || storage.get('user_viewScope') !== 'personal') {{
      throw new Error('Stale switchToGlobalView overwrote subsequent switchToPersonalView');
    }}
    """

    r = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout


def test_add_warranty_duration_matches_relativedelta_edge_cases():
    """Fast calendar math in warranties_routes must match dateutil.relativedelta exactly."""
    from dateutil.relativedelta import relativedelta
    from backend.warranties_routes import _add_warranty_duration

    cases = [
        (date(2024, 2, 29), 1, 0, 0),
        (date(2024, 2, 29), 4, 0, 0),
        (date(2024, 1, 31), 0, 1, 0),
        (date(2024, 1, 31), 0, 1, 1),
        (date(2023, 1, 31), 0, 1, 0),
        (date(2025, 3, 31), 0, 1, 15),
        (date(2025, 12, 31), 2, 14, 45),
        (date(2025, 6, 15), 0, 0, 90),
    ]
    for start_dt, yrs, mos, days in cases:
        expected = start_dt + relativedelta(years=yrs, months=mos, days=days)
        assert _add_warranty_duration(start_dt, yrs, mos, days) == expected


def test_backend_batching_and_hot_path_optimizations():
    """Guard backend O(1) batching, index migration, and hot-path caches against regression."""
    mig_059 = (BACKEND / "migrations" / "059_add_performance_indexes.sql").read_text(encoding="utf-8")
    for idx in (
        "idx_warranties_invoice_path",
        "idx_warranties_user_active_order",
        "idx_user_sessions_token_user_expires",
        "idx_serial_numbers_warranty_inc",
    ):
        assert idx in mig_059

    wr_src = (BACKEND / "warranties_routes.py").read_text(encoding="utf-8")
    assert "def _delete_stored_files(" in wr_src
    assert "execute_values(" in wr_src
    assert "_TIMEZONES_JSON_CACHE" in wr_src

    notif_src = (BACKEND / "notifications.py").read_text(encoding="utf-8")
    assert "UNNEST(" in notif_src
    assert "cur.execute(\"SELECT 1\")" not in notif_src

    file_src = (BACKEND / "file_routes.py").read_text(encoding="utf-8")
    assert "send_from_directory(" in file_src
    assert "response.headers['Connection'] = 'close'" not in file_src

    stats_src = (BACKEND / "statistics_routes.py").read_text(encoding="utf-8")
    assert "information_schema.tables" not in stats_src

    auth_src = (BACKEND / "auth_routes.py").read_text(encoding="utf-8")
    assert "information_schema.tables" not in auth_src


def test_frontend_and_infra_anti_thrashing_guards():
    """Guard against layout thrashing, 50ms polling loops, settings API storms, and Nginx regressions."""
    renderer_src = (FRONTEND / "js" / "components" / "warrantyRenderer.js").read_text(encoding="utf-8")
    assert "alignGridHeights" not in renderer_src
    assert "RENDER_CHUNK_SIZE" in renderer_src

    currency_src = (FRONTEND / "js" / "lib" / "currency.js").read_text(encoding="utf-8")
    assert "setTimeout(updatePosition, 50)" not in currency_src

    script_src = (FRONTEND / "script.js").read_text(encoding="utf-8")
    assert "setTimeout(updatePosition, 50)" not in script_src
    assert "const alignHeights =" not in script_src

    wlc_src = (FRONTEND / "js" / "controllers" / "warrantyListController.js").read_text(encoding="utf-8")
    assert "export function applyFilterBatch(" in wlc_src
    assert "export function clearAllFilters(" in wlc_src
    assert "{ silent: true }" in wlc_src

    settings_src = (FRONTEND / "settings-new.js").read_text(encoding="utf-8")
    assert "function fetchAdminSettingsCached(" in settings_src
    assert "function fetchTimezonesCached(" in settings_src

    nginx_src = (REPO / "nginx.conf").read_text(encoding="utf-8")
    assert "upstream warracker_backend" in nginx_src
    assert "keepalive 32;" in nginx_src
    assert "gzip_proxied any;" in nginx_src
    assert "open_file_cache " in nginx_src

    wrapper_src = (REPO / "Docker" / "nginx-wrapper.sh").read_text(encoding="utf-8")
    assert "cp /run/nginx-init/default.conf /etc/nginx/conf.d/default.conf" in wrapper_src
    assert "mv /run/nginx-init/default.conf" not in wrapper_src
