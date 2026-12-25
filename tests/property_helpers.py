"""Shared Hypothesis configuration, domain strategies, and Node.js bridge
for Warracker's property-based test suite.

The property tests in `tests/test_prop_*.py` turn historical bugs fixed across
Warracker's git history, CHANGELOG, GitHub issues, PRs, and security advisories
into executable universal invariants.

Profiles:
  - default / ci: fast enough for every PR while still exploring edge cases
  - deep:         run via `pytest --hypothesis-profile=deep` for heavy fuzzing
"""
from __future__ import annotations

import atexit
import datetime as dt
import ipaddress
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, Verbosity, settings
from hypothesis import strategies as st

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_ROOT / "frontend"
BACKEND_DIR = REPO_ROOT / "backend"
LOCALES_DIR = REPO_ROOT / "locales"

# Register deterministic, flake-free Hypothesis profiles.
settings.register_profile(
    "ci",
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
settings.register_profile(
    "default",
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
settings.register_profile(
    "deep",
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    verbosity=Verbosity.normal,
)
_ACTIVE_PROFILE = os.environ.get("HYPOTHESIS_PROFILE", "default")
settings.load_profile(_ACTIVE_PROFILE)

# Helper decorator presets for pure vs DB/HTTP-backed properties.
PURE_SETTINGS = settings(
    max_examples=250 if _ACTIVE_PROFILE == "deep" else 60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
API_SETTINGS = settings(
    max_examples=60 if _ACTIVE_PROFILE == "deep" else 15,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)

# ---------------------------------------------------------------------------
# Reusable Hypothesis Strategies
# ---------------------------------------------------------------------------

valid_dates = st.dates(min_value=dt.date(1970, 1, 1), max_value=dt.date(2099, 12, 31))

# ASCII + Unicode whitespace characters for whitespace-only validation tests.
unicode_whitespace_chars = st.sampled_from([
    " ", "\t", "\n", "\r", "\x0b", "\x0c", "\u00a0", "\u2002", "\u2003", "\u3000"
])
unicode_whitespace_strings = st.text(alphabet=unicode_whitespace_chars, min_size=0, max_size=25)

# Safe printable text without NUL bytes (PostgreSQL rejects NUL bytes in text columns).
pg_safe_chars = st.characters(blacklist_categories=("Cs",), blacklist_characters=("\x00",))
pg_safe_text = lambda min_size=1, max_size=40: st.text(
    alphabet=pg_safe_chars, min_size=min_size, max_size=max_size
)

# Strings containing common XSS / attribute-breakout characters mixed with Unicode.
xss_alphabet = st.one_of(
    st.sampled_from(list("<>&\"'`/\\=();:\t\r\n")),
    st.characters(blacklist_categories=("Cs",), blacklist_characters=("\x00",)),
)
xss_payloads = st.one_of(
    st.text(alphabet=xss_alphabet, min_size=1, max_size=80),
    st.builds(
        lambda tag, attr, val, tail: f"<{tag} {attr}={val}>{tail}</{tag}>",
        st.sampled_from(["script", "img", "svg", "iframe", "body", "a", "input"]),
        st.sampled_from(["onerror", "onload", "href", "src", "onclick", "style"]),
        st.sampled_from(['"alert(1)"', "'alert(1)'", "javascript:alert(1)", "x onfocus=alert(1)"]),
        st.text(alphabet=pg_safe_chars, max_size=20),
    ),
    st.builds(
        lambda q, body: f"{q} onmouseover={q}alert(1){q} data-x={q}{body}",
        st.sampled_from(['"', "'"]),
        st.text(alphabet=pg_safe_chars, max_size=20),
    ),
)

# Formula trigger strings for CSV-02 neutralization tests.
csv_formula_starters = st.sampled_from(["=", "+", "-", "@", "\t", "\r"])
csv_formula_strings = st.builds(
    lambda pad, trigger, body: f"{pad}{trigger}{body}",
    st.sampled_from(["", " ", "   ", "\n", "  \n"]),
    csv_formula_starters,
    st.text(alphabet=pg_safe_chars, min_size=0, max_size=40),
)

# Non-public IPv4 networks that SSRF guards MUST reject.
_NON_PUBLIC_IPV4_NETS = [
    ipaddress.IPv4Network("0.0.0.0/8"),         # Unspecified / "this network"
    ipaddress.IPv4Network("10.0.0.0/8"),        # RFC 1918 private
    ipaddress.IPv4Network("100.64.0.0/10"),     # CGNAT (RFC 6598)
    ipaddress.IPv4Network("127.0.0.0/8"),       # Loopback
    ipaddress.IPv4Network("169.254.0.0/16"),    # Link-local / cloud metadata
    ipaddress.IPv4Network("172.16.0.0/12"),     # RFC 1918 private
    ipaddress.IPv4Network("192.0.0.0/24"),      # IETF protocol assignments
    ipaddress.IPv4Network("192.0.2.0/24"),      # TEST-NET-1
    ipaddress.IPv4Network("192.168.0.0/16"),    # RFC 1918 private
    ipaddress.IPv4Network("198.18.0.0/15"),     # Benchmarking
    ipaddress.IPv4Network("198.51.100.0/24"),   # TEST-NET-2
    ipaddress.IPv4Network("203.0.113.0/24"),    # TEST-NET-3
    ipaddress.IPv4Network("224.0.0.0/4"),       # Multicast
    ipaddress.IPv4Network("240.0.0.0/4"),       # Reserved / broadcast
]


@st.composite
def non_public_ipv4(draw) -> ipaddress.IPv4Address:
    net = draw(st.sampled_from(_NON_PUBLIC_IPV4_NETS))
    offset = draw(st.integers(min_value=0, max_value=net.num_addresses - 1))
    return net[offset]


@st.composite
def public_ipv4(draw) -> ipaddress.IPv4Address:
    # Draw from known globally routable unicast blocks so filtering is fast.
    blocks = [
        ipaddress.IPv4Network("1.0.0.0/8"),
        ipaddress.IPv4Network("8.0.0.0/8"),
        ipaddress.IPv4Network("93.184.0.0/16"),
        ipaddress.IPv4Network("151.101.0.0/16"),
        ipaddress.IPv4Network("185.199.108.0/22"),
    ]
    net = draw(st.sampled_from(blocks))
    offset = draw(st.integers(min_value=1, max_value=net.num_addresses - 2))
    addr = net[offset]
    assert addr.is_global and not addr.is_private and not addr.is_multicast
    return addr


@st.composite
def ipv6_wrapping_ipv4(draw, ipv4_strategy=None) -> tuple[str, ipaddress.IPv6Address]:
    """Generate IPv6 translation/tunnel addresses embedding a drawn IPv4."""
    v4 = draw(ipv4_strategy if ipv4_strategy is not None else non_public_ipv4())
    v4_int = int(v4)
    kind = draw(st.sampled_from([
        "ipv4_mapped",
        "nat64_well_known",
        "nat64_local_use",
        "siit_translated",
        "sixtofour",
        "teredo_client",
        "teredo_server",
    ]))
    if kind == "ipv4_mapped":
        addr = ipaddress.IPv6Address((0xFFFF << 32) | v4_int)
    elif kind == "nat64_well_known":
        addr = ipaddress.IPv6Address((0x0064FF9B << 96) | v4_int)
    elif kind == "nat64_local_use":
        mid = draw(st.integers(min_value=0, max_value=(1 << 48) - 1))
        addr = ipaddress.IPv6Address((0x0064FF9B0001 << 80) | (mid << 32) | v4_int)
    elif kind == "siit_translated":
        addr = ipaddress.IPv6Address((0xFFFF << 64) | v4_int)
    elif kind == "sixtofour":
        host = draw(st.integers(min_value=0, max_value=(1 << 80) - 1))
        addr = ipaddress.IPv6Address((0x2002 << 112) | (v4_int << 80) | host)
    elif kind == "teredo_client":
        pub_server = int(draw(public_ipv4()))
        obfuscated_client = v4_int ^ 0xFFFFFFFF
        flags = draw(st.integers(min_value=0, max_value=0xFFFF))
        port = draw(st.integers(min_value=0, max_value=0xFFFF))
        addr = ipaddress.IPv6Address(
            (0x20010000 << 96) | (pub_server << 64) | (flags << 48) | (port << 32) | obfuscated_client
        )
    else:  # teredo_server
        pub_client = int(draw(public_ipv4())) ^ 0xFFFFFFFF
        flags = draw(st.integers(min_value=0, max_value=0xFFFF))
        port = draw(st.integers(min_value=0, max_value=0xFFFF))
        addr = ipaddress.IPv6Address(
            (0x20010000 << 96) | (v4_int << 64) | (flags << 48) | (port << 32) | pub_client
        )
    return kind, addr


@st.composite
def multibyte_over72_passwords(draw) -> str:
    """Passwords whose UTF-8 byte length exceeds 72 (often with <= 72 code points!)."""
    prefix = "Aa1"
    # Multi-byte characters (2, 3, or 4 UTF-8 bytes each) plus ASCII options.
    char = draw(st.sampled_from(["é", "ж", "中", "🔒", "a"]))
    byte_len = len(char.encode("utf-8"))
    min_reps = (73 - len(prefix) + byte_len - 1) // byte_len
    reps = draw(st.integers(min_value=min_reps, max_value=min_reps + 25))
    return prefix + (char * reps)


# ---------------------------------------------------------------------------
# Persistent Node.js Bridge for Hypothesis Frontend JS Property Tests
# ---------------------------------------------------------------------------

def _extract_js_function(source: str, pattern: str, label: str) -> str:
    match = re.search(pattern, source, re.S)
    if not match:
        raise RuntimeError(f"Could not extract JS function {label!r} from frontend sources")
    return match.group(0)


_NODE_WORKER_TEMPLATE = r"""
import readline from 'node:readline';
import fs from 'node:fs';
import vm from 'node:vm';
import { pathToFileURL } from 'node:url';

const FRONTEND_DIR = process.env.WARRACKER_FRONTEND_DIR;

// Minimal browser globals so ES modules import cleanly under Node.
const storageMap = new Map();
globalThis.localStorage = {
  getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
  setItem: (k, v) => { storageMap.set(String(k), String(v)); },
  removeItem: (k) => { storageMap.delete(String(k)); },
  clear: () => { storageMap.clear(); },
};

let currentRenderedChildren = [];
let warrantiesListEl = {
  className: '',
  children: currentRenderedChildren,
  get innerHTML() {
    return this.children.map((c) => c.innerHTML || '').join('');
  },
  set innerHTML(val) {
    this.children = [];
    if (val) this.children.push({ innerHTML: String(val) });
  },
  appendChild(el) {
    this.children.push(el);
    return el;
  },
  querySelectorAll() { return []; },
  querySelector() { return null; },
};

const makeStubEl = (tag) => ({
  tagName: String(tag || 'DIV').toUpperCase(),
  className: '',
  innerHTML: '',
  textContent: '',
  dataset: {},
  style: {},
  children: [],
  attributes: {},
  classList: {
    toggle: () => {},
    add: () => {},
    remove: () => {},
    contains: () => false,
  },
  setAttribute(k, v) { this.attributes[k] = String(v); },
  getAttribute(k) { return this.attributes[k] ?? null; },
  appendChild(child) { this.children.push(child); return child; },
  addEventListener() {},
  querySelectorAll() { return []; },
  querySelector() { return null; },
});

globalThis.document = {
  getElementById: (id) => (id === 'warrantiesList' ? warrantiesListEl : null),
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: (tag) => makeStubEl(tag),
  createDocumentFragment: () => {
    const frag = {
      children: [],
      appendChild(el) { this.children.push(el); return el; },
    };
    return frag;
  },
  addEventListener: () => {},
  body: makeStubEl('body'),
};
globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({}) });
globalThis.window = {
  location: { origin: 'http://localhost', pathname: '/index.html', href: 'http://localhost/index.html' },
  addEventListener: () => {},
  dispatchEvent: () => {},
  atob: (b64) => Buffer.from(b64, 'base64').toString('binary'),
  btoa: (str) => Buffer.from(str, 'binary').toString('base64'),
  fetch: (...args) => globalThis.fetch(...args),
};
globalThis.atob = globalThis.window.atob;
globalThis.btoa = globalThis.window.btoa;

const modUrl = (rel) => pathToFileURL(`${FRONTEND_DIR}/${rel}`).href;

const datesMod = await import(modUrl('js/lib/dates.js'));
const currencyMod = await import(modUrl('js/lib/currency.js'));
const storeMod = await import(modUrl('js/store.js'));
const authMod = await import(modUrl('js/services/authService.js'));
const processingMod = await import(modUrl('js/lib/warrantyProcessing.js'));
const importExportMod = await import(modUrl('js/components/importExport.js'));
const uiMod = await import(modUrl('js/components/ui.js'));
const rendererMod = await import(modUrl('js/components/warrantyRenderer.js'));

// Extract non-exported helper implementations directly from the shipped files
// so every single copy of escapeHtml, sanitizeUrl, neutralizeCsvFormula, and
// secureFilePath is exercised against real code, never duplicated logic.
const readSrc = (rel) => fs.readFileSync(`${FRONTEND_DIR}/${rel}`, 'utf8');

function compileFn(code, fnName) {
  const ctx = vm.createContext({
    String, RegExp, Object, Array, Number, Boolean, Date,
  });
  vm.runInContext(`${code}\nthis.__fn = ${fnName};`, ctx);
  return ctx.__fn;
}

function extractMatch(src, regex, name) {
  const m = src.match(regex);
  if (!m) throw new Error(`Failed to extract ${name}`);
  return m[0];
}

const statusSrc = readSrc('status.js');
const settingsSrc = readSrc('settings-new.js');
const rendererSrc = readSrc('js/components/warrantyRenderer.js');
const tagManagerSrc = readSrc('js/components/tagManager.js');
const fileUtilsSrc = readSrc('file-utils.js');
const authRedirectSrc = readSrc('auth-redirect.js');

const neutralizeCsvStatus = compileFn(
  extractMatch(statusSrc, /const neutralizeCsvFormula = \(value\) => \{[\s\S]*?\n\s*\};/, 'status.neutralizeCsvFormula'),
  'neutralizeCsvFormula'
);

const escapeFns = {
  ui: uiMod.escapeHtml,
  tagManager: compileFn(
    extractMatch(tagManagerSrc, /function escapeHtml\(text\) \{[\s\S]*?\n\}/, 'tagManager.escapeHtml'),
    'escapeHtml'
  ),
  settings: compileFn(
    extractMatch(settingsSrc, /function escapeHtmlSafe\(text\) \{[\s\S]*?\n\}/, 'settings.escapeHtmlSafe'),
    'escapeHtmlSafe'
  ),
  status: compileFn(
    extractMatch(statusSrc, /function escapeHTML\(str\) \{[\s\S]*?\n\s*\}/, 'status.escapeHTML'),
    'escapeHTML'
  ),
};

const sanitizeUrlRenderer = compileFn(
  extractMatch(rendererSrc, /const sanitizeUrl = \(url\) => \{[\s\S]*?\n\};/, 'warrantyRenderer.sanitizeUrl'),
  'sanitizeUrl'
);
const sanitizeUrlStatus = compileFn(
  extractMatch(statusSrc, /function sanitizeUrl\(url\) \{[\s\S]*?\n\s*\}/, 'status.sanitizeUrl'),
  'sanitizeUrl'
);

const classifyStatusPage = compileFn(
  `const EXPIRING_SOON_DAYS = 30;
  ${extractMatch(statusSrc, /function parseDateMs\(dateStr, midnight = false\) \{[\s\S]*?\n    \}/, 'status.parseDateMs')}
  ${extractMatch(statusSrc, /function classifyStatus\(w, todayTime\) \{[\s\S]*?\n    \}/, 'status.classifyStatus')}`,
  'classifyStatus'
);

const secureFilePathFn = compileFn(
  extractMatch(fileUtilsSrc, /function secureFilePath\(path\) \{[\s\S]*?\n\}/, 'file-utils.secureFilePath'),
  'secureFilePath'
);

// Override warrantiesListEl.appendChild to unwrap DocumentFragment children cleanly
warrantiesListEl.appendChild = (el) => {
  if (el && Array.isArray(el.children) && !el.tagName) {
    for (const c of el.children) warrantiesListEl.children.push(c);
  } else {
    warrantiesListEl.children.push(el);
  }
  return el;
};

function handleRequest(req) {
  const { op, args } = req;
  switch (op) {
    case 'neutralize_csv_both': {
      const val = args.value;
      return {
        main: importExportMod.neutralizeCsvFormula(val),
        status: neutralizeCsvStatus(val),
      };
    }
    case 'format_csv_row': {
      const w = args.warranty;
      const serials = Array.isArray(w.serial_numbers)
        ? JSON.stringify(w.serial_numbers.filter(Boolean))
        : '[]';
      const tags = Array.isArray(w.tags)
        ? JSON.stringify(w.tags.map((t) => (typeof t === 'string' ? t : t.name)))
        : '[]';
      const row = [
        w.product_name || '',
        w.purchase_date ? datesMod.formatDateYYYYMMDD(new Date(w.purchase_date)) : '',
        w.is_lifetime ? 'TRUE' : 'FALSE',
        w.warranty_duration_years || 0,
        w.warranty_duration_months || 0,
        w.warranty_duration_days || 0,
        w.expiration_date ? datesMod.formatDateYYYYMMDD(new Date(w.expiration_date)) : '',
        w.status || '',
        w.purchase_price !== null && w.purchase_price !== undefined ? w.purchase_price : '',
        serials,
        w.product_url || '',
        tags,
        w.vendor || '',
        w.notes || '',
        w.currency || '',
        w.model_number || '',
        w.warranty_type || '',
      ];
      return row.map((f) => `"${importExportMod.neutralizeCsvFormula(String(f)).replace(/"/g, '""')}"`).join(',');
    }
    case 'escape_html_all': {
      const out = {};
      for (const [name, fn] of Object.entries(escapeFns)) {
        out[name] = fn(args.text);
      }
      return out;
    }
    case 'sanitize_url_renderer': {
      return sanitizeUrlRenderer(args.url);
    }
    case 'sanitize_url_all': {
      return {
        renderer: sanitizeUrlRenderer(args.url),
        status: sanitizeUrlStatus(args.url),
      };
    }
    case 'format_currency_html': {
      return currencyMod.formatCurrencyHTML(args.amount, args.symbol, args.position);
    }
    case 'currency_symbol_by_code': {
      return currencyMod.getCurrencySymbolByCode(args.code);
    }
    case 'dates_ops': {
      return {
        formatted: datesMod.formatDate(args.iso),
        ymd: datesMod.formatDateYYYYMMDD(new Date(args.iso)),
        duration: args.endIso ? datesMod.calculateDurationFromDates(args.startIso, args.endIso) : null,
      };
    }
    case 'process_warranty_data': {
      if (args.expiringSoonDays !== undefined) {
        storeMod.setExpiringSoonDays(args.expiringSoonDays);
      }
      const res = processingMod.processWarrantyData(args.warranty);
      return {
        status: res.status,
        statusText: res.statusText,
        daysRemaining: res.daysRemaining === Infinity ? 'Infinity' : res.daysRemaining,
        original_input_method: res.original_input_method,
        is_archived: res.is_archived,
        is_voided: res.is_voided,
      };
    }
    case 'expiry_in_timezone': {
      storeMod.setExpiringSoonDays(30);
      const previous = process.env.TZ;
      process.env.TZ = args.tz;
      try {
        const [y, m, d] = args.today.split('-').map(Number);
        const today = new Date(y, m - 1, d);
        const warranty = { expiration_date: args.expiry };
        const res = processingMod.processWarrantyData(warranty, today);
        return {
          daysRemaining: res.daysRemaining,
          status: res.status,
          statusPage: classifyStatusPage(warranty, today.getTime()),
        };
      } finally {
        if (previous === undefined) delete process.env.TZ;
        else process.env.TZ = previous;
      }
    }
    case 'dates_in_timezone': {
      const previous = process.env.TZ;
      process.env.TZ = args.tz;
      try {
        const [y, m, d] = args.today.split('-').map(Number);
        const hour = args.localHour !== undefined ? args.localHour : 12;
        const now = new Date(y, m - 1, d, hour, 0, 0);
        return {
          duration: args.start && args.end ? datesMod.calculateDurationFromDates(args.start, args.end) : null,
          ageText: args.purchase ? datesMod.calculateProductAge(args.purchase, now) : null,
          ageDays: args.purchase ? datesMod.calculateProductAgeInDays(args.purchase, now) : null,
          formatted: args.formatInput ? datesMod.formatDate(args.formatInput) : null,
        };
      } finally {
        if (previous === undefined) delete process.env.TZ;
        else process.env.TZ = previous;
      }
    }
    case 'filter_warranties_export': {
      return importExportMod.filterWarrantiesForExport(
        args.warranties,
        args.filters || {},
        args.options || {}
      ).map((w) => w.id);
    }
    case 'render_warranty_can_edit': {
      const { warranty, user, isGlobalView } = args;
      storageMap.clear();
      storageMap.set('auth_token', 'test-token');
      storageMap.set('user_info', JSON.stringify(user));
      authMod.default.readStateFromStorage();
      storeMod.setIsGlobalView(Boolean(isGlobalView));
      warrantiesListEl.children = [];
      rendererMod.renderWarrantiesList([warranty]);
      const html = warrantiesListEl.children.map((c) => c.innerHTML || '').join('');
      return {
        hasEditBtn: html.includes('edit-btn'),
        hasDeleteBtn: html.includes('delete-btn'),
        hasClaimsBtn: html.includes('claims-link'),
        hasPlaceholder: html.includes('action-btn-placeholder'),
        html,
      };
    }
    case 'auth_redirect_eval': {
      const { pathname, isProtected, token, nowMs } = args;
      const ls = new Map();
      if (token !== null && token !== undefined) ls.set('auth_token', String(token));
      ls.set('user_info', JSON.stringify({ id: 1, username: 'u' }));
      let redirectedTo = null;
      const sandbox = {
        console: { log: () => {}, error: () => {}, warn: () => {} },
        Date: { now: () => nowMs },
        window: {
          location: {
            pathname,
            get href() { return redirectedTo || pathname; },
            set href(val) { redirectedTo = val; },
          },
          atob: (b64) => Buffer.from(b64, 'base64').toString('binary'),
        },
        document: {
          currentScript: {
            getAttribute: (attr) => (attr === 'data-protected' ? String(Boolean(isProtected)) : null),
          },
        },
        localStorage: {
          getItem: (k) => (ls.has(k) ? ls.get(k) : null),
          setItem: (k, v) => ls.set(k, String(v)),
          removeItem: (k) => ls.delete(k),
        },
        decodeURIComponent,
        JSON,
        Array,
        Error,
        Math,
      };
      vm.runInNewContext(authRedirectSrc, sandbox);
      return {
        redirectedTo,
        tokenRemaining: ls.has('auth_token'),
        userInfoRemaining: ls.has('user_info'),
      };
    }
    case 'secure_file_path': {
      return secureFilePathFn(args.path);
    }
    default:
      throw new Error(`Unknown op: ${op}`);
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on('line', (line) => {
  if (!line.trim()) return;
  try {
    const req = JSON.parse(line);
    const result = handleRequest(req);
    process.stdout.write(JSON.stringify({ ok: true, result }) + '\n');
  } catch (err) {
    process.stdout.write(JSON.stringify({ ok: false, error: String(err && err.stack || err) }) + '\n');
  }
});
"""


class NodePropertyBridge:
    """Persistent Node.js worker for sub-millisecond Hypothesis JS property tests."""

    def __init__(self) -> None:
        node = shutil.which("node")
        if node is None:
            raise RuntimeError("node is not installed")
        env = dict(os.environ)
        env["WARRACKER_FRONTEND_DIR"] = str(FRONTEND_DIR)
        self._proc = subprocess.Popen(
            [node, "--input-type=module", "-e", _NODE_WORKER_TEMPLATE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
            bufsize=1,
        )

    def call(self, op: str, **args: Any) -> Any:
        if self._proc.poll() is not None:
            err = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"Node worker exited unexpectedly ({self._proc.returncode}): {err}")
        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(json.dumps({"op": op, "args": args}) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            err = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"Node worker returned EOF while handling {op}: {err}")
        resp = json.loads(line)
        if not resp.get("ok"):
            raise RuntimeError(f"Node worker error in {op}: {resp.get('error')}")
        return resp["result"]

    def close(self) -> None:
        if self._proc.poll() is None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.wait(timeout=3)
            except Exception:
                self._proc.kill()


_SHARED_BRIDGE: NodePropertyBridge | None = None


def get_node_bridge() -> NodePropertyBridge:
    global _SHARED_BRIDGE
    if _SHARED_BRIDGE is None:
        _SHARED_BRIDGE = NodePropertyBridge()
        atexit.register(_SHARED_BRIDGE.close)
    return _SHARED_BRIDGE
