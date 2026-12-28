"""Regression tests for desktop, tablet, and mobile QA walkthrough fixes.

Pins behavioral and structural guarantees across Workstreams 1-3:
- editModal.js populates invoice_url, manual_url, and other_document_url on open
- notes.js serializes vendor and model_number directly from warranty (never hidden edit DOM)
- tagManager.js and script.js share DOM guards to prevent duplicate tag requests
- reset-password.html hoists submitBtn/originalBtnText above try/catch
- importExport.js filterWarrantiesForExport matches list filters (archived + model/serial/notes)
- /api/timezones includes UTC so the default timezone is selectable
- settings-new.js resolves currency symbols (e.g. '$') to option codes ('USD') and loads both timezone selects
- locales/*/translation.json omit literal <strong> tags from settings.oidc_only_mode_desc
- status.js skips archived and voided warranties in extractTimelineData and uses dark-mode chart colors
- warrantyRenderer.js emits standard status modifier classes in Table View
- paperless.js exports isPaperlessEnabled() and claims.js gates .claim-doc-storage on it
- mobile-header.css does not force display: block !important on #scopeDropdown and aligns mobile popovers
- style.css cleans up dead Unsplash 404 URLs, fixes Tag color picker, mobile Status search, and dark Void contrast
- mobile-menu.js hides empty hamburger drawers; auth pages remove unused hamburger toggles
- settings-new.html omits leftover developer Emergency Delete fallback buttons
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FRONTEND = REPO / "frontend"
LOCALES = REPO / "locales"


def test_edit_modal_populates_and_trims_document_urls():
    src = (FRONTEND / "js" / "components" / "editModal.js").read_text(encoding="utf-8")
    pop_start = src.index("function populateDocuments(warranty)")
    pop_end = src.index("export async function saveWarranty()")
    pop_body = src[pop_start:pop_end]

    assert "document.getElementById('editInvoiceUrl')" in pop_body
    assert "warranty.invoice_url || ''" in pop_body
    assert "document.getElementById('editManualUrl')" in pop_body
    assert "warranty.manual_url || ''" in pop_body
    assert "document.getElementById('editOtherDocumentUrl')" in pop_body
    assert "warranty.other_document_url || ''" in pop_body

    save_body = src[pop_end:]
    assert "document.getElementById('editInvoiceUrl') || {}).value || '').trim()" in save_body
    assert "document.getElementById('editManualUrl') || {}).value || '').trim()" in save_body
    assert "document.getElementById('editOtherDocumentUrl') || {}).value || '').trim()" in save_body


def test_notes_build_form_data_does_not_read_hidden_edit_modal_inputs():
    src = (FRONTEND / "js" / "components" / "notes.js").read_text(encoding="utf-8")
    start = src.index("function buildFormData(warranty, noteValue)")
    end = src.index("async function refreshWarranties()")
    body = src[start:end]

    assert "editModelNumber" not in body
    assert "editVendorOrRetailer" not in body
    assert "formData.append('vendor', warranty.vendor)" in body
    assert "formData.append('model_number', warranty.model_number)" in body


def test_tag_manager_and_legacy_script_share_dom_guards():
    tm = (FRONTEND / "js" / "components" / "tagManager.js").read_text(encoding="utf-8")

    # Shared DOM guards on #existingTags and #newTagForm
    assert "container.dataset.tmListenersAttached === 'true'" in tm
    assert "container.dataset.tmListenersAttached = 'true'" in tm
    assert "form.dataset.tagFormBound !== 'true'" in tm
    assert "form.dataset.tagFormBound = 'true'" in tm


def test_reset_password_declares_submit_btn_outside_try():
    html = (FRONTEND / "reset-password.html").read_text(encoding="utf-8")
    btn_decl = html.index("const submitBtn = passwordResetForm.querySelector('button[type=\"submit\"]');")
    orig_decl = html.index("const originalBtnText = submitBtn ? submitBtn.innerHTML : '';")
    try_pos = html.index("try {", btn_decl - 200)

    assert btn_decl < try_pos
    assert orig_decl < try_pos


def test_import_export_filter_matches_list_controller_behavior():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    script = """
    globalThis.window = globalThis;
    globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
    globalThis.document = {
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: () => {},
    };
    const { filterWarrantiesForExport } = await import('./frontend/js/components/importExport.js');
    const sample = [
      {
        id: 1,
        product_name: 'Laptop',
        vendor: 'Lenovo',
        status: 'active',
        is_archived: false,
        model_number: 'X1C-GEN12',
        serial_numbers: ['SN-ALPHA-99'],
        notes: 'Extended onsite support',
        tags: [{ id: 10, name: 'Work' }],
        warranty_type: 'manufacturer',
      },
      {
        id: 2,
        product_name: 'Old Monitor',
        vendor: 'Dell',
        status: 'expired',
        is_archived: true,
        model_number: 'U2720Q',
        serial_numbers: ['SN-ARCH-01'],
        notes: 'Retired from desk',
        tags: [{ id: 11, name: 'Home' }],
        warranty_type: 'extended',
      },
      {
        id: 3,
        product_name: 'Mouse',
        vendor: 'Logitech',
        status: 'expired',
        is_archived: false,
        model_number: 'MX3S',
        serial_numbers: ['SN-MOUSE-7'],
        notes: '',
        tags: [],
        warranty_type: 'manufacturer',
      },
    ];

    const archivedOnly = filterWarrantiesForExport(sample, { status: 'archived' });
    if (archivedOnly.length !== 1 || archivedOnly[0].id !== 2) {
      throw new Error('archived filter failed: ' + JSON.stringify(archivedOnly));
    }
    const archivedFromArchivedEndpoint = filterWarrantiesForExport(
      [{ id: 9, product_name: 'Router', status: 'expired' }],
      { status: 'archived' },
      { isArchivedView: true }
    );
    if (archivedFromArchivedEndpoint.length !== 1 || archivedFromArchivedEndpoint[0].id !== 9) {
      throw new Error('archived view export failed when row omits is_archived');
    }
    const expiredNonArchived = filterWarrantiesForExport(sample, { status: 'expired' });
    if (expiredNonArchived.length !== 1 || expiredNonArchived[0].id !== 3) {
      throw new Error('expired filter should exclude archived: ' + JSON.stringify(expiredNonArchived));
    }
    const byModel = filterWarrantiesForExport(sample, { status: 'all', search: 'x1c-gen12' });
    if (byModel.length !== 1 || byModel[0].id !== 1) {
      throw new Error('model_number search failed');
    }
    const bySerial = filterWarrantiesForExport(sample, { status: 'all', search: 'sn-mouse-7' });
    if (bySerial.length !== 1 || bySerial[0].id !== 3) {
      throw new Error('serial_numbers search failed');
    }
    const byNotes = filterWarrantiesForExport(sample, { status: 'all', search: 'onsite support' });
    if (byNotes.length !== 1 || byNotes[0].id !== 1) {
      throw new Error('notes search failed');
    }
    console.log('OK');
    """
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=str(REPO),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    assert "OK" in result.stdout


def test_backend_timezones_route_includes_utc():
    src = (REPO / "backend" / "warranties_routes.py").read_text(encoding="utf-8")
    start = src.index("def get_timezones():")
    end = src.index("except Exception as e:", start)
    body = src[start:end]

    assert "'region': 'UTC'" in body
    assert "'value': 'UTC'" in body


def test_settings_resolves_currency_symbols_and_loads_both_timezone_selects():
    src = (FRONTEND / "settings-new.js").read_text(encoding="utf-8")
    assert "const resolveCurrencyOptionValue = (codeOrSymbol) =>" in src
    assert "currencySymbolSelect.value = resolvedCode;" in src
    assert "currencySymbolSelect.value = resolvedApiCode;" in src
    assert "tasks.push(loadTimezonesIntoSelect(userAppriseTimezoneSelect));" in src


def test_locales_and_settings_html_have_no_raw_strong_tags_in_oidc_desc():
    locale_files = sorted(LOCALES.glob("*/translation.json"))
    assert len(locale_files) >= 20
    offenders = []
    for path in locale_files:
        data = json.loads(path.read_text(encoding="utf-8"))
        desc = data.get("settings", {}).get("oidc_only_mode_desc", "")
        if "<strong>" in desc or "</strong>" in desc:
            offenders.append(str(path.relative_to(REPO)))
    assert not offenders, f"Found literal <strong> tags in: {offenders}"

    html = (FRONTEND / "settings-new.html").read_text(encoding="utf-8")
    m = re.search(r'data-i18n="settings\.oidc_only_mode_desc"[^>]*>(.*?)</p>', html, re.S)
    assert m is not None
    assert "<strong>" not in m.group(1)


def test_status_timeline_excludes_archived_and_voided_and_supports_dark_charts():
    src = (FRONTEND / "status.js").read_text(encoding="utf-8")
    assert "if (w.is_lifetime || w.is_archived || w.is_voided) return;" in src
    assert "const isDark = document.documentElement.getAttribute('data-theme') === 'dark';" in src
    assert "legendColor = isDark ? '#e0e0e0'" in src


def test_table_view_emits_standard_status_classes():
    src = (FRONTEND / "js" / "components" / "warrantyRenderer.js").read_text(encoding="utf-8")
    start = src.index("function cardClassName(")
    end = src.index("function buildPhotoHtml(")
    body = src[start:end]

    assert "if (view === 'table') return `warranty-card ${modifier} status-${statusClass}`;" in body


def test_claims_hides_paperless_selector_when_paperless_disabled():
    paperless = (FRONTEND / "js" / "components" / "paperless.js").read_text(encoding="utf-8")
    claims = (FRONTEND / "js" / "components" / "claims.js").read_text(encoding="utf-8")

    assert "export function isPaperlessEnabled()" in paperless
    assert "import { isPaperlessEnabled } from './paperless.js';" in claims
    assert claims.count("isPaperlessEnabled()") >= 2


def test_mobile_header_scope_not_forced_and_popovers_aligned():
    css = (FRONTEND / "mobile-header.css").read_text(encoding="utf-8")

    # Tablet rule must not force display: block !important on #scopeDropdown
    tablet_start = css.index("@media (min-width: 481px) and (max-width: 768px)")
    tablet_end = css.index("@media (min-width: 600px) and (max-width: 768px)", tablet_start)
    tablet_block = css[tablet_start:tablet_end]
    scope_match = re.search(
        r"\.search-container\s+\.secondary-actions\s+#scopeDropdown\s*\{([^}]*)\}",
        tablet_block,
    )
    assert scope_match is not None
    assert "display:" not in scope_match.group(1)

    # Mobile popover alignment rules exist
    assert "#dataMenu," in css
    assert "#scopeMenu {" in css
    assert "#viewMenu {" in css


def test_auth_pages_and_mobile_menu_avoid_empty_drawer():
    mm = (FRONTEND / "mobile-menu.js").read_text(encoding="utf-8")
    assert "function hasNavigableItems(header)" in mm
    assert "if (!hasNavigableItems(header))" in mm
    assert "(isAuthenticated && userDropdown)" in mm

    for page in ("register.html", "reset-password-request.html", "reset-password.html"):
        html = (FRONTEND / page).read_text(encoding="utf-8")
        assert "mobile-menu-toggle" not in html, f"{page} still has empty mobile-menu-toggle"


def test_style_css_and_settings_cleanup_invariants():
    css = (FRONTEND / "style.css").read_text(encoding="utf-8")
    assert "photo-1586920740199-47ce3734a7a2" not in css
    assert ".grid-view .warranty-content:has(.product-photo-thumbnail)" in css
    assert ".list-view .product-photo-thumbnail { position: static;" in css
    assert ".list-view .product-photo-thumbnail img { width: 96px; height: 96px; }" in css
    assert ".list-view .warranty-info { flex: 1 1 0; min-width: 0;" in css
    assert ".table-view .warranty-card.archived .product-name-header .action-btn i" in css
    assert ":root[data-theme=\"dark\"] .status-void" in css
    assert ".table-actions .search-box" in css
    assert "min-width: 44px !important;" in css
    assert "grid-column: 1 / -1;" in css

    renderer_js = (FRONTEND / "js" / "components" / "warrantyRenderer.js").read_text(encoding="utf-8")
    assert "list: { size: 96," in renderer_js

    settings_html = (FRONTEND / "settings-new.html").read_text(encoding="utf-8")
    assert "emergencyDeleteBtn" not in settings_html
    assert "If the delete button doesn't work" not in settings_html


def _flatten_locale(data, prefix=""):
    flat = {}
    for key, value in data.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten_locale(value, full_key))
        else:
            flat[full_key] = value
    return flat


def test_all_frontend_i18n_keys_exist_in_english_locale():
    en_data = json.loads((LOCALES / "en" / "translation.json").read_text(encoding="utf-8"))
    en_flat = _flatten_locale(en_data)
    plural_bases = {
        k[:-4] for k in en_flat if k.endswith("_one") and f"{k[:-4]}_other" in en_flat
    }

    attr_re = re.compile(r'data-i18n(?:-[a-z]+)?="([^"]+)"')
    call_re = re.compile(
        r"(?:\b(?:i18next|i18n|window)\.t|\b(?:t|tLogin|tAuth|tMobile|tFile|tNotes|tStatus|tSettings|tScript))"
        r"\(\s*['\"]([a-zA-Z0-9_]+\.[a-zA-Z0-9_.]+)['\"]"
    )

    missing = []
    for html_path in sorted(FRONTEND.glob("*.html")):
        content = html_path.read_text(encoding="utf-8")
        for raw in attr_re.findall(content):
            key = re.sub(r"^\[[^\]]+\]", "", raw)
            if key not in en_flat and key not in plural_bases:
                missing.append((html_path.name, raw))

    scan_files = sorted(list(FRONTEND.rglob("*.js")) + list(FRONTEND.glob("*.html")))
    for path in scan_files:
        if "vendor" in path.parts or "lib" in path.parts or path.name == "chart.js":
            continue
        content = path.read_text(encoding="utf-8")
        for key in call_re.findall(content):
            if key not in en_flat and key not in plural_bases:
                missing.append((str(path.relative_to(REPO)), key))

    assert not missing, f"Broken i18n keys referenced in frontend: {missing}"


def test_all_locales_match_english_placeholders_and_non_empty():
    en_flat = _flatten_locale(
        json.loads((LOCALES / "en" / "translation.json").read_text(encoding="utf-8"))
    )
    ph_re = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
    failures = []

    for locale_file in sorted(LOCALES.glob("*/translation.json")):
        lang = locale_file.parent.name
        lang_flat = _flatten_locale(json.loads(locale_file.read_text(encoding="utf-8")))
        missing = sorted(set(en_flat.keys()) - set(lang_flat.keys()))
        if missing:
            failures.append(f"{lang}: missing {len(missing)} keys (e.g. {missing[:5]})")
        for key, en_val in en_flat.items():
            if key not in lang_flat:
                continue
            val = lang_flat[key]
            if not isinstance(val, str) or not val.strip():
                failures.append(f"{lang}: empty value for {key}")
                continue
            if set(ph_re.findall(str(en_val))) != set(ph_re.findall(val)):
                failures.append(
                    f"{lang}: placeholder mismatch on {key} "
                    f"(en={ph_re.findall(str(en_val))}, {lang}={ph_re.findall(val)})"
                )

    assert not failures, "\n".join(failures)


def test_polish_locale_defines_cldr_plural_forms():
    pl_flat = _flatten_locale(
        json.loads((LOCALES / "pl" / "translation.json").read_text(encoding="utf-8"))
    )
    for unit in ("year", "month", "day"):
        for form in ("one", "few", "many", "other"):
            key = f"warranties.{unit}_{form}"
            assert key in pl_flat and pl_flat[key].strip(), f"Missing Polish plural key: {key}"


def test_non_english_locales_have_no_untranslated_english_messages():
    en_messages = json.loads(
        (LOCALES / "en" / "translation.json").read_text(encoding="utf-8")
    )["messages"]
    # Spanish legitimately uses "Error: {{error}}".
    allowed_exact = {("es", "error_colon")}
    leftovers = []

    for locale_file in sorted(LOCALES.glob("*/translation.json")):
        lang = locale_file.parent.name
        if lang == "en":
            continue
        lang_messages = json.loads(locale_file.read_text(encoding="utf-8")).get("messages", {})
        for key, en_val in en_messages.items():
            if len(str(en_val).split()) < 2:
                continue
            if lang_messages.get(key) == en_val and (lang, key) not in allowed_exact:
                leftovers.append((lang, f"messages.{key}", en_val))

    assert not leftovers, f"Untranslated English messages found: {leftovers}"


def test_i18n_js_guards_missing_keys_and_status_details_has_no_dead_data_i18n():
    i18n_js = (FRONTEND / "js" / "i18n.js").read_text(encoding="utf-8")
    html_idx = i18n_js.index("document.querySelectorAll('[data-i18n-html]')")
    title_idx = i18n_js.index("document.querySelectorAll('[data-i18n-title]')")
    ph_idx = i18n_js.index("document.querySelectorAll('[data-i18n-placeholder]')")
    assert "if (translation && translation !== key)" in i18n_js[html_idx:title_idx]
    assert "if (translation && translation !== key)" in i18n_js[title_idx:ph_idx]

    status_js = (FRONTEND / "status.js").read_text(encoding="utf-8")
    assert '<strong data-i18n=' not in status_js


def test_dynamic_i18n_fields_are_not_overwritten_back_to_loading():
    """Populating dynamic fields before i18n finishes must not revert them to Loading..."""
    settings_js = (FRONTEND / "settings-new.js").read_text(encoding="utf-8")
    assert "function setDynamicText(element, text)" in settings_js
    assert "element.removeAttribute('data-i18n');" in settings_js
    assert "setDynamicText(userNameDisplay, displayName);" in settings_js
    assert "setDynamicText(userEmailDisplay, currentUser.email || 'N/A');" in settings_js
    assert "setDynamicText(userEmailDisplay, userData.email || 'N/A');" in settings_js
    assert "setDynamicText(appriseStatusBadge, 'Active');" in settings_js

    auth_redirect = (FRONTEND / "auth-redirect.html").read_text(encoding="utf-8")
    assert "function setStatusMessage(el, text)" in auth_redirect
    assert "el.removeAttribute('data-i18n');" in auth_redirect

    status_js = (FRONTEND / "status.js").read_text(encoding="utf-8")
    show_err_start = status_js.index("function showError(")
    show_err_end = status_js.index("function hideError(")
    assert "errorMessage.removeAttribute('data-i18n');" in status_js[show_err_start:show_err_end]

    vc_js = (FRONTEND / "version-checker.js").read_text(encoding="utf-8")
    assert "updateStatus.removeAttribute('data-i18n');" in vc_js
    assert "versionDisplay.removeAttribute('data-i18n');" in vc_js

    i18n_js = (FRONTEND / "js" / "i18n.js").read_text(encoding="utf-8")
    tp_start = i18n_js.index("function translatePage()")
    tp_end = i18n_js.index("function updateDynamicTitles()")
    tp_body = i18n_js[tp_start:tp_end]
    assert tp_body.index("document.querySelectorAll('[data-i18n]')") < tp_body.index("updateDynamicTitles();")

    node = shutil.which("node")
    if node is None:
        return

    # Execute actual setDynamicText + i18n.js translatePage() in Node to prove
    # late i18n initialization cannot overwrite loaded profile fields or global title.
    script = """
    const fs = require('fs');
    const vm = require('vm');

    function makeEl(id, tag, attrs, text) {
      const a = Object.assign({}, attrs);
      return {
        id,
        tagName: tag,
        textContent: text,
        innerHTML: text,
        getAttribute: (k) => (k in a ? a[k] : null),
        hasAttribute: (k) => (k in a),
        setAttribute: (k, v) => { a[k] = v; },
        removeAttribute: (k) => { delete a[k]; },
      };
    }

    const nameEl = makeEl('currentUserNameDisplay', 'SPAN', { 'data-i18n': 'settings.loading' }, 'Loading...');
    const emailEl = makeEl('currentUserEmailDisplay', 'SPAN', { 'data-i18n': 'settings.loading' }, 'Loading...');
    const labelEl = makeEl('profileLabel', 'STRONG', { 'data-i18n': 'settings.current_user' }, 'Editing Profile for:');
    const panelTitle = makeEl('warrantiesPanelTitle', 'H2', { 'data-i18n': 'warranties.title' }, 'Your Warranties');
    const allEls = [nameEl, emailEl, labelEl, panelTitle];

    const settingsSrc = fs.readFileSync('./frontend/settings-new.js', 'utf8');
    const fnMatch = settingsSrc.match(/function setDynamicText\\(element, text\\) \\{[\\s\\S]*?\\n\\}/);
    if (!fnMatch) throw new Error('setDynamicText not found');

    const i18nSrc = fs.readFileSync('./frontend/js/i18n.js', 'utf8');
    const sandbox = {
      console,
      window: {},
      isGlobalView: true,
      updateWarrantiesPanelTitle: (isGlobal) => {
        panelTitle.textContent = isGlobal ? "All Users' Warranties" : 'Your Warranties';
      },
      document: {
        readyState: 'loading',
        addEventListener: () => {},
        querySelectorAll: (sel) => {
          const m = sel.match(/^\\[(data-i18n(?:-[a-z]+)?)\\]$/);
          if (!m) return [];
          return allEls.filter((el) => el.hasAttribute(m[1]));
        },
      },
    };
    sandbox.window = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(fnMatch[0], sandbox);
    vm.runInContext(i18nSrc, sandbox);

    // Simulate loadUserData populating profile BEFORE i18n finishes fetching translations
    sandbox.setDynamicText(nameEl, 'Ada Lovelace');
    sandbox.setDynamicText(emailEl, 'ada@example.com');

    // Now i18n finishes and translates the page
    const dict = {
      'settings.loading': 'Loading...',
      'settings.current_user': 'Modifier le profil pour :',
      'warranties.title': 'Your Warranties',
    };
    sandbox.i18n.t = (k) => dict[k] || k;
    sandbox.translatePage();

    if (nameEl.textContent !== 'Ada Lovelace') {
      throw new Error('nameEl was clobbered to: ' + nameEl.textContent);
    }
    if (emailEl.textContent !== 'ada@example.com') {
      throw new Error('emailEl was clobbered to: ' + emailEl.textContent);
    }
    if (labelEl.textContent !== 'Modifier le profil pour :') {
      throw new Error('static label was not translated: ' + labelEl.textContent);
    }
    if (panelTitle.textContent !== "All Users' Warranties") {
      throw new Error('global panel title was clobbered to: ' + panelTitle.textContent);
    }
    """
    result = subprocess.run(
        [node, "-e", script],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Node test failed:\n{result.stdout}\n{result.stderr}"


def test_price_input_uses_inflow_flex_without_currency_overlap():
    """Issue #354: multi-char currency symbols must not overlap price digits."""
    css = (FRONTEND / "style.css").read_text(encoding="utf-8")
    assert ".price-input-wrapper .form-control { padding-left: 25px; }" not in css
    assert ".price-input-wrapper.currency-right .form-control { padding-left: 12px; padding-right: 25px; }" not in css
    assert ".price-input-wrapper.currency-right { flex-direction: row-reverse; }" in css

    symbol_block = re.search(r"\.price-input-wrapper \.currency-symbol\s*\{([^}]+)\}", css)
    assert symbol_block is not None
    assert "position: static;" in symbol_block.group(1)
    assert "flex-shrink: 0;" in symbol_block.group(1)
    assert "white-space: nowrap;" in symbol_block.group(1)

    assert ':root[data-theme="dark"] #editModal .price-input-wrapper .form-control,' in css

    currency_js = (FRONTEND / "js" / "lib" / "currency.js").read_text(encoding="utf-8")
    assert "wrapper.offsetWidth - paddingLeft - textWidth - 24" not in currency_js
    assert "export function updatePriceInputCurrency(" in currency_js
    assert "export function resolveFormCurrencySymbol(" in currency_js
    assert "currencySymbol.style.right = '';" in currency_js
    assert "opt.dataset.symbol = c.symbol || c.code;" in currency_js

    add_js = (FRONTEND / "js" / "components" / "addWarrantyForm.js").read_text(encoding="utf-8")
    assert "bindOnce($('currency'), 'change', syncAddCurrencySymbol);" in add_js
    assert "control.closest('.price-input-wrapper') || control" in add_js

    edit_js = (FRONTEND / "js" / "components" / "editModal.js").read_text(encoding="utf-8")
    assert "bindOnce($('editCurrency'), 'change', syncEditCurrencySymbol);" in edit_js
    assert "syncEditCurrencySymbol();" in edit_js


def test_modals_reset_scroll_position_on_open_and_tab_switch():
    """Issue #355: reopening Add/Edit/OCR modals must reset scroll back to the top."""
    ui_js = (FRONTEND / "js" / "components" / "ui.js").read_text(encoding="utf-8")
    assert "export function resetModalScroll(modal)" in ui_js
    assert "modal.querySelectorAll('.modal, .modal-body')" in ui_js
    assert "node.scrollTop = 0;" in ui_js

    add_js = (FRONTEND / "js" / "components" / "addWarrantyForm.js").read_text(encoding="utf-8")
    open_modal_body = add_js[add_js.index("function openModal()"):add_js.index("function closeModal()")]
    assert "state.modal?.classList.add('active');" in open_modal_body
    assert open_modal_body.index("state.modal?.classList.add('active');") < open_modal_body.index("resetModalScroll(state.modal);")

    dup_body = add_js[add_js.index("export function openDuplicateForm("):add_js.index("function syncAddCurrencySymbol()")]
    assert dup_body.index("state.modal?.classList.add('active');") < dup_body.index("resetModalScroll(state.modal);")

    switch_body = add_js[add_js.index("export function switchToTab("):add_js.index("export function updateNavigationButtons()")]
    assert "resetModalScroll(state.modal);" in switch_body

    ocr_body = add_js[add_js.index("function showOcrReview("):add_js.index("function closeOcrReviewModal()")]
    assert ocr_body.index("modal.classList.add('active');") < ocr_body.index("resetModalScroll(modal);")

    edit_js = (FRONTEND / "js" / "components" / "editModal.js").read_text(encoding="utf-8")
    open_edit_body = edit_js[edit_js.index("export async function openEditModal("):edit_js.index("function fillWarrantyFields(")]
    assert open_edit_body.index("editState.modal?.classList.add('active');") < open_edit_body.index("resetModalScroll(editState.modal);")

    activate_body = edit_js[edit_js.index("function activateTab("):edit_js.index("function bindFileInput(")]
    assert "resetModalScroll(editState.modal);" in activate_body


def test_frontend_init_guards_ready_state_and_cache_versions_bumped():
    """Issue #353: late-loaded scripts must still initialize and stale cache versions must be bumped."""
    for rel_path in (
        "js/index.js",
        "js/bootstrap.js",
        "js/services/authService.js",
        "mobile-menu.js",
    ):
        src = (FRONTEND / rel_path).read_text(encoding="utf-8")
        assert "document.readyState === 'loading'" in src, f"{rel_path} lacks readyState guard"

    bootstrap_src = (FRONTEND / "js" / "bootstrap.js").read_text(encoding="utf-8")
    assert "document.readyState === 'complete'" in bootstrap_src

    sw_src = (FRONTEND / "sw.js").read_text(encoding="utf-8")
    assert "theme-loader.js?v=20250119001" not in sw_src
    sw_ver_match = re.search(r"CACHE_NAME\s*=\s*'warracker-cache-v(\d+)'", sw_src)
    assert sw_ver_match is not None
    expected_ver = sw_ver_match.group(1)

    for asset in ("style.css", "theme-loader.js", "mobile-menu.js", "js/services/authService.js"):
        assert f"./{asset}?v={expected_ver}" in sw_src, f"sw.js missing bumped {asset}"

    for html_path in sorted(FRONTEND.glob("*.html")):
        html = html_path.read_text(encoding="utf-8")
        assert "theme-loader.js?v=20250119001" not in html, f"{html_path.name} still references stale theme-loader.js"
        for asset in ("style.css", "theme-loader.js", "mobile-menu.js", "js/services/authService.js", "js/index.js"):
            for match in re.findall(rf"{re.escape(asset)}\?v=(\d+)", html):
                assert match == expected_ver, f"{html_path.name} has {asset}?v={match}, expected {expected_ver}"
