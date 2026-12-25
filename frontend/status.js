(function() {
    const $ = (id) => document.getElementById(id);
    const STATUS_ROW_CHUNK_SIZE = 80;
    const STATUS_META = {
        archived: ['warranties.archived', 'Archived', 'status-archived'],
        void: ['warranties.void', 'Void', 'status-void'],
        lifetime: ['warranties.lifetime', 'Lifetime', 'status-lifetime'],
        expired: ['warranties.expired', 'Expired', 'status-expired'],
        expiring: ['warranties.expiring_soon', 'Expiring Soon', 'status-expiring'],
        active: ['warranties.active', 'Active', 'status-active']
    };

    let EXPIRING_SOON_DAYS = 30;
    let currentSort = { column: 'expiration_date', direction: 'asc' };
    let allWarranties = [];
    let warrantyById = new Map();
    let statusChart = null;
    let timelineChart = null;
    let userCurrencySymbol = '$';
    let isGlobalView = false;
    let isViewControlsInitialized = false;
    let isDashboardInitialized = false;
    let isDOMHandlerAttached = false;
    let initDashboardPromise = null;
    let statusRenderSessionId = 0;
    let statusSentinelObserver = null;
    let scopeSwitchToken = 0;
    let dashboardLoadSeq = 0;

    const statusNameCollator = typeof Intl !== 'undefined' && Intl.Collator
        ? new Intl.Collator(undefined, { sensitivity: 'base' })
        : null;

    function tStatus(key, fallback, opts) {
        try {
            const src = (window.i18next?.isInitialized && typeof window.i18next.t === 'function')
                ? window.i18next
                : (typeof window.i18n?.t === 'function' ? window.i18n : null);
            if (src) {
                const translated = opts ? src.t(key, opts) : src.t(key);
                if (translated && translated !== key) return translated;
            }
        } catch (_) {}
        return fallback;
    }

    function escapeHTML(str) {
        if (str === null || str === undefined) return '';
        const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;', '/': '&#x2F;' };
        return String(str).replace(/[&<>"'/]/g, ch => map[ch]);
    }

    function sanitizeUrl(url) {
        if (!url) return '';
        const raw = String(url).trim();
        const normalized = raw.replace(/[\u0000-\u0020\u007f]+/g, '');
        return /^(javascript|data|vbscript):/i.test(normalized) ? '#' : raw;
    }

    function formatDateYYYYMMDD(date) {
        if (!date || !(date instanceof Date) || isNaN(date.getTime())) return 'N/A';
        return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`;
    }

    function parseDateMs(dateStr, midnight = false) {
        if (!dateStr) return midnight ? NaN : 0;
        if (!midnight) {
            const t = Date.parse(dateStr);
            return Number.isNaN(t) ? 0 : t;
        }
        if (typeof dateStr === 'string') {
            const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ]00:00:00(?:\.0+)?)?$/.exec(dateStr.trim());
            if (m) return new Date(+m[1], +m[2] - 1, +m[3]).getTime();
        }
        const d = new Date(dateStr);
        return isNaN(d.getTime()) ? NaN : new Date(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()).getTime();
    }

    const formatDateStr = (s) => {
        if (!s) return null;
        const d = new Date(s);
        return isNaN(d.getTime()) ? null : formatDateYYYYMMDD(d);
    };
    const getAuthToken = () => window.auth?.getToken?.() || localStorage.getItem('auth_token');
    const getUserInfo = () => { try { return JSON.parse(localStorage.getItem('user_info') || '{}'); } catch { return {}; } };
    const prefKey = (name) => `${getUserInfo().is_admin ? 'admin_' : 'user_'}${name}`;
    const readPref = (name, fb) => { try { return localStorage.getItem(prefKey(name)) || fb; } catch { return fb; } };
    const writePref = (name, val, clearVal = null) => {
        try {
            if (!val || val === clearVal) localStorage.removeItem(prefKey(name));
            else localStorage.setItem(prefKey(name), val);
        } catch (err) {
            console.error(`Error saving ${name}:`, err);
        }
    };

    async function apiFetch(url) {
        const token = getAuthToken();
        if (!token) throw new Error('Authentication token not available.');
        const res = await fetch(url, {
            headers: { 'Authorization': `Bearer ${token}`, 'Content-Type': 'application/json' }
        });
        if (!res.ok) {
            const text = await res.text().catch(() => '');
            let msg = text;
            try {
                const parsed = JSON.parse(text);
                msg = parsed.error || parsed.message || text;
            } catch (_) {}
            throw new Error(msg || `Request failed (${res.status})`);
        }
        return res.json();
    }

    function setLoadingState(active) {
        $('loadingIndicator')?.classList.toggle('active', active);
        const content = $('dashboardContent');
        if (content) content.style.opacity = active ? '0.5' : '1';
    }

    function showError(message, details = '') {
        const errorMessage = $('errorMessage');
        if (errorMessage) {
            errorMessage.removeAttribute('data-i18n');
            errorMessage.textContent = message;
        }
        if ($('errorDetails')) $('errorDetails').textContent = details;
        if ($('errorContainer')) $('errorContainer').style.display = 'block';
        if ($('dashboardContent')) $('dashboardContent').style.display = 'none';
    }

    function hideError() {
        if ($('errorContainer')) $('errorContainer').style.display = 'none';
        if ($('dashboardContent')) $('dashboardContent').style.display = 'block';
    }

    function showToast(message, type = 'info') {
        const container = $('toastContainer');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        toast.appendChild(document.createTextNode(`${message == null ? '' : String(message)} `));
        const closeBtn = document.createElement('button');
        closeBtn.className = 'toast-close';
        closeBtn.textContent = '\u00d7';
        closeBtn.addEventListener('click', () => toast.remove());
        toast.appendChild(closeBtn);
        container.appendChild(toast);
        setTimeout(() => { if (toast.parentElement) toast.remove(); }, 3000);
    }

    // Editing is owner and admin only; non-owners get a disabled Edit button.
    function canEditWarranty(warrantyUserId) {
        const userInfo = getUserInfo();
        if (userInfo.is_admin) return true;
        return userInfo.id !== undefined && userInfo.id !== null &&
            Number(warrantyUserId) === Number(userInfo.id);
    }

    function applyScopeUI(globalEnabled) {
        isGlobalView = globalEnabled;
        $('personalViewBtn')?.classList.toggle('active', !isGlobalView);
        $('globalViewBtn')?.classList.toggle('active', isGlobalView);
        const title = $('dashboardTitle');
        if (title) {
            title.textContent = isGlobalView
                ? tStatus('status.global_dashboard_title', 'Global Warranty Status Dashboard')
                : tStatus('status.dashboard_title', 'Warranty Status Dashboard');
        }
        if ($('ownerHeader')) $('ownerHeader').style.display = isGlobalView ? 'table-cell' : 'none';
    }

    async function switchScope(targetGlobal) {
        if (targetGlobal ? isGlobalView : (!isGlobalView && readPref('viewScope', 'personal') === 'personal')) return;
        const myToken = ++scopeSwitchToken;
        if (targetGlobal) {
            try {
                const result = await apiFetch('/api/settings/global-view-status');
                if (myToken !== scopeSwitchToken) return;
                if (!result.enabled) {
                    showToast(tStatus('messages.global_view_not_available', 'Global view is not available'), 'error');
                    return switchScope(false);
                }
            } catch (error) {
                if (myToken !== scopeSwitchToken) return;
                console.error('Error switching to global view:', error);
                showToast(tStatus('messages.unable_switch_global_view', 'Unable to switch to global view'), 'error');
                return switchScope(false);
            }
        }
        applyScopeUI(targetGlobal);
        writePref('viewScope', targetGlobal ? 'global' : 'personal');
        isDashboardInitialized = false;
        await initDashboard(true);
    }

    async function initViewControls() {
        if (isViewControlsInitialized || !getAuthToken()) return;
        let showSwitcher = false;
        try {
            showSwitcher = Boolean((await apiFetch('/api/settings/global-view-status')).enabled);
        } catch (error) {
            console.error('Error checking global view status:', error);
            showSwitcher = Boolean(getUserInfo().is_admin);
        }
        if (!showSwitcher) return;
        if ($('viewSwitcher')) $('viewSwitcher').style.display = 'flex';
        $('personalViewBtn')?.addEventListener('click', () => switchScope(false));
        $('globalViewBtn')?.addEventListener('click', () => switchScope(true));
        applyScopeUI(readPref('viewScope', 'personal') === 'global');
        isViewControlsInitialized = true;
    }

    async function fetchWarrantyDetails(warrantyId) {
        const data = await apiFetch(`/api/debug/warranty/${warrantyId}`);
        if (!data) throw new Error('Warranty data not found.');
        return (data.warranty && typeof data.warranty === 'object') ? data.warranty : data;
    }

    function updateSummaryCounts(statusData) {
        [
            ['totalCount', 'total'], ['activeCount', 'active'], ['expiringCount', 'expiring_soon'],
            ['expiredCount', 'expired'], ['archivedCount', 'archived'], ['voidedCount', 'voided']
        ].forEach(([id, key]) => { if ($(id)) $(id).textContent = statusData[key] || 0; });
        const totalEl = $('totalValueCount');
        if (!totalEl) return;
        const val = parseFloat(statusData.total_value || 0);
        if (typeof formatCurrencyHTML === 'function') {
            const pos = typeof getCurrencyPosition === 'function' ? getCurrencyPosition() : 'left';
            totalEl.innerHTML = formatCurrencyHTML(val, userCurrencySymbol, pos);
        } else {
            totalEl.textContent = userCurrencySymbol + val.toFixed(2);
        }
    }

    function mountChart(canvasId, prevChart, buildConfig) {
        const canvas = $(canvasId);
        if (!canvas) return null;
        try { prevChart?.destroy?.(); } catch (_) {}
        if (typeof Chart !== 'undefined') Chart.getChart?.(canvas)?.destroy();
        const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
        const legendColor = isDark ? '#e0e0e0' : '#333333';
        const gridColor = isDark ? 'rgba(255, 255, 255, 0.12)' : 'rgba(0, 0, 0, 0.1)';
        try {
            return new Chart(canvas.getContext('2d'), buildConfig({ legendColor, gridColor }));
        } catch (e) {
            console.error(`Error creating ${canvasId}:`, e);
            return null;
        }
    }

    function createStatusChart(stats) {
        const s = stats && typeof stats === 'object' ? stats : {};
        const expiring = s.expiring_soon || 0;
        const expired = s.expired || 0;
        statusChart = mountChart('statusChart', statusChart, ({ legendColor }) => ({
            type: 'doughnut',
            data: {
                labels: [
                    tStatus('warranties.active', 'Active'),
                    tStatus('warranties.expiring_soon', 'Expiring Soon'),
                    tStatus('warranties.expired', 'Expired')
                ],
                datasets: [{ data: [Math.max(0, (s.active || 0) - expiring), expiring, expired], backgroundColor: ['#4CAF50', '#FF9800', '#F44336'], borderWidth: 1 }]
            },
            options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'bottom', labels: { color: legendColor } } } }
        }));
    }

    function createTimelineChart(timelineData) {
        const now = new Date();
        const items = Array.isArray(timelineData) && timelineData.length
            ? timelineData
            : [2, 1, 0].map(i => { const d = new Date(now.getFullYear(), now.getMonth() - i, 1); return { year: d.getFullYear(), month: d.getMonth() + 1, count: 0 }; });
        const labels = items.map(item => {
            try {
                const d = (item.year !== undefined && item.month !== undefined)
                    ? new Date(item.year, item.month - 1, 1)
                    : new Date(item.date || Date.now());
                return new Date(d.getFullYear(), d.getMonth(), 1).toLocaleDateString(undefined, { month: 'short', year: 'numeric' });
            } catch (_) { return 'Unknown'; }
        });
        timelineChart = mountChart('timelineChart', timelineChart, ({ legendColor, gridColor }) => ({
            type: 'bar',
            data: {
                labels,
                datasets: [{ label: tStatus('status.expiration_timeline', 'Expiration Timeline'), data: items.map(i => i.count || 0), backgroundColor: '#3498db', borderWidth: 1 }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: { legend: { labels: { color: legendColor } } },
                scales: {
                    x: { ticks: { color: legendColor }, grid: { color: gridColor } },
                    y: { beginAtZero: true, ticks: { precision: 0, color: legendColor }, grid: { color: gridColor } }
                }
            }
        }));
    }

    function extractTimelineData(warranties) {
        const timelineMap = {};
        warranties.forEach(w => {
            if (w.is_lifetime || w.is_archived || w.is_voided) return;
            if (!w.expiration_date) return;
            let key = null;
            if (typeof w.expiration_date === 'string') {
                const [y, m] = w.expiration_date.split('T')[0].split('-');
                if (y && m) key = `${y}-${m}`;
            } else if (w.expiration_date instanceof Date && !isNaN(w.expiration_date.getTime())) {
                key = `${w.expiration_date.getFullYear()}-${String(w.expiration_date.getMonth() + 1).padStart(2, '0')}`;
            }
            if (key) timelineMap[key] = (timelineMap[key] || 0) + 1;
        });
        return Object.entries(timelineMap)
            .map(([k, count]) => { const [y, m] = k.split('-'); return { year: parseInt(y, 10), month: parseInt(m, 10), count }; })
            .sort((a, b) => (a.year - b.year) || (a.month - b.month));
    }

    function classifyStatus(w, todayTime) {
        if (w.is_archived) return 'archived';
        if (w.is_voided) return 'void';
        if (w.is_lifetime) return 'lifetime';
        const expTime = typeof w._expMidnightTs === 'number' ? w._expMidnightTs : parseDateMs(w.expiration_date, true);
        if (Number.isNaN(expTime)) return 'unknown';
        if (expTime < todayTime) return 'expired';
        return Math.round((expTime - todayTime) / 86400000) <= EXPIRING_SOON_DAYS ? 'expiring' : 'active';
    }

    function getWarrantyStatusInfo(warranty, todayMs = null, labels = null) {
        const kind = classifyStatus(warranty, todayMs ?? new Date().setHours(0, 0, 0, 0));
        const [i18nKey, fallback, className] = STATUS_META[kind] || STATUS_META.active;
        return { text: labels?.[kind] || tStatus(i18nKey, fallback), className };
    }

    function updateRecentExpirations(recentWarrantiesData) {
        warrantyById = new Map();
        if (!Array.isArray(recentWarrantiesData)) {
            console.error('Recent warranties data is not an array:', recentWarrantiesData);
            allWarranties = [];
        } else {
            allWarranties = recentWarrantiesData.map(warranty => ({
                ...warranty,
                id: warranty.id || String(Math.random()).slice(2, 11),
                user_id: warranty.user_id,
                product_name: warranty.product_name || warranty.name || 'Unknown Product',
                is_lifetime: !!warranty.is_lifetime,
                is_archived: !!warranty.is_archived,
                is_voided: !!warranty.is_voided,
                serial_numbers: warranty.serial_numbers || [],
                tags: warranty.tags || [],
                expiry_change_count: warranty.expiry_change_count || 0,
                invoice_path: warranty.invoice_path || null,
                manual_path: warranty.manual_path || null,
                other_document_path: warranty.other_document_path || null,
                _productLower: String(warranty.product_name || warranty.name || 'Unknown Product').toLowerCase(),
                _modelLower: String(warranty.model_number || '').toLowerCase(),
                _purchaseTs: parseDateMs(warranty.purchase_date),
                _expTs: parseDateMs(warranty.expiration_date),
                _expMidnightTs: parseDateMs(warranty.expiration_date, true),
                _purchaseDateFmt: formatDateStr(warranty.purchase_date),
                _expDateFmt: formatDateStr(warranty.expiration_date)
            }));
            for (const w of allWarranties) warrantyById.set(String(w.id), w);
        }
        filterAndSortWarranties();
    }

    function getDisplayWarranties() {
        if (!allWarranties.length) return [];
        const searchTerm = ($('searchWarranties')?.value || '').toLowerCase();
        const statusValue = $('statusFilter')?.value || 'all';
        const todayTime = new Date().setHours(0, 0, 0, 0);

        const filtered = allWarranties.filter(w => {
            if (searchTerm) {
                const prod = w._productLower ?? String(w.product_name || '').toLowerCase();
                const model = w._modelLower ?? String(w.model_number || '').toLowerCase();
                if (!prod.includes(searchTerm) && !model.includes(searchTerm)) return false;
            }
            const kind = classifyStatus(w, todayTime);
            if (statusValue === 'archived') return kind === 'archived';
            if (statusValue === 'void') return kind === 'void';
            if (statusValue === 'all') return w.is_archived || w.is_voided || w.is_lifetime || Boolean(w.expiration_date);
            if (w.is_archived || w.is_voided) return false;
            if (statusValue === 'expired') return kind === 'expired';
            if (statusValue === 'expiring') return kind === 'expiring';
            if (statusValue === 'active') return kind === 'active' || kind === 'lifetime';
            return w.is_lifetime || Boolean(w.expiration_date);
        });

        const { column: sortCol, direction } = currentSort;
        const dir = direction === 'asc' ? 1 : -1;
        if (sortCol === 'status') {
            for (const w of filtered) {
                if (w.is_archived) w._sortPriority = -1;
                else if (w.is_lifetime) w._sortPriority = 0;
                else {
                    const exp = typeof w._expMidnightTs === 'number' ? w._expMidnightTs : parseDateMs(w.expiration_date, true);
                    w._sortPriority = Number.isNaN(exp) ? 4 : (exp < todayTime ? 3 : (Math.round((exp - todayTime) / 86400000) <= EXPIRING_SOON_DAYS ? 2 : 1));
                }
            }
        }
        const compareStr = statusNameCollator ? (a, b) => statusNameCollator.compare(a, b) : (a, b) => a.localeCompare(b);

        return filtered.sort((a, b) => {
            if (sortCol === 'status') return (a._sortPriority - b._sortPriority) * dir;
            if (a.is_lifetime !== b.is_lifetime) return a.is_lifetime ? -1 : 1;
            if (a.is_lifetime || sortCol === 'product') return compareStr(a._productLower || '', b._productLower || '') * dir;
            if (sortCol === 'purchase') return ((a._purchaseTs || 0) - (b._purchaseTs || 0)) * dir;
            return ((a._expTs || 0) - (b._expTs || 0)) * dir;
        });
    }

    function createStatusRow(warranty, todayTime, labels, showOwner) {
        const row = document.createElement('tr');
        row.setAttribute('data-warranty-id', String(warranty.id));
        row.style.cursor = 'pointer';

        const statusInfo = getWarrantyStatusInfo(warranty, todayTime, labels);
        row.className = statusInfo.className;

        const expiryCount = Number(warranty.expiry_change_count) || 0;
        let badgeHtml = '';
        if (expiryCount > 0) {
            const tip = escapeHTML(tStatus('warranties.expiry_history_tooltip', `Expiry changed ${expiryCount} time(s) — click to view history`, { count: expiryCount }));
            badgeHtml = ` <button type="button" class="expiry-history-badge" data-id="${warranty.id}" title="${tip}" aria-label="${tip}"><i class="fas fa-history" aria-hidden="true"></i><span>${expiryCount}</span></button>`;
        }

        const safeName = escapeHTML(warranty.product_name);
        const purchaseDisplay = warranty._purchaseDateFmt || formatDateStr(warranty.purchase_date) || labels.na;
        const expDisplay = warranty.is_lifetime ? labels.lifetime : (warranty._expDateFmt || formatDateStr(warranty.expiration_date) || labels.na);
        const safeOwner = showOwner ? escapeHTML(warranty.user_display_name || warranty.username || 'Unknown User') : '';
        const ownerCell = showOwner ? `<td title="${safeOwner}">${safeOwner}</td>` : '';

        row.innerHTML = `<td title="${safeName}">${safeName}</td><td>${purchaseDisplay}</td><td>${expDisplay}${badgeHtml}</td><td><span class="${statusInfo.className}">${statusInfo.text}</span></td>${ownerCell}`;
        return row;
    }

    function filterAndSortWarranties() {
        const tableBody = $('recentExpirationsBody');
        if (!tableBody) return;

        const sessionId = ++statusRenderSessionId;
        try { statusSentinelObserver?.disconnect(); } catch (_) {}
        statusSentinelObserver = null;

        if (!tableBody._statusClickBound) {
            tableBody._statusClickBound = true;
            tableBody.addEventListener('click', (event) => {
                const badgeBtn = event.target.closest('.expiry-history-badge');
                if (badgeBtn) {
                    event.stopPropagation();
                    const w = warrantyById.get(String(badgeBtn.dataset.id));
                    if (w && typeof window.openExpiryHistoryModal === 'function') window.openExpiryHistoryModal(w);
                    return;
                }
                const row = event.target.closest('tr[data-warranty-id]');
                if (row && tableBody.contains(row)) {
                    const rawId = row.getAttribute('data-warranty-id');
                    const w = warrantyById.get(String(rawId));
                    toggleWarrantyDetails(w ? w.id : rawId, row);
                }
            });
        }
        tableBody.innerHTML = '';

        const colspan = isGlobalView ? 5 : 4;
        const displayWarranties = allWarranties.length ? getDisplayWarranties() : [];
        if (!displayWarranties.length) {
            const msg = allWarranties.length
                ? tStatus('messages.no_results', 'No results found')
                : tStatus('status.recent_expirations_empty', 'No recently expired or expiring warranties.');
            tableBody.innerHTML = `<tr><td colspan="${colspan}" style="text-align:center; padding: 20px;">${msg}</td></tr>`;
            return;
        }

        const todayTime = new Date().setHours(0, 0, 0, 0);
        const labels = {
            ...Object.fromEntries(Object.entries(STATUS_META).map(([k, [key, fb]]) => [k, tStatus(key, fb)])),
            na: tStatus('warranties.na', 'N/A')
        };
        const showOwner = isGlobalView;
        let rendered = 0;

        const appendChunk = (count, sentinel = null) => {
            if (sessionId !== statusRenderSessionId) return;
            const end = Math.min(rendered + count, displayWarranties.length);
            if (end <= rendered) return;
            const frag = document.createDocumentFragment();
            for (let i = rendered; i < end; i++) {
                frag.appendChild(createStatusRow(displayWarranties[i], todayTime, labels, showOwner));
            }
            rendered = end;
            if (sentinel) {
                tableBody.insertBefore(frag, sentinel);
                if (rendered >= displayWarranties.length) {
                    statusSentinelObserver?.disconnect();
                    statusSentinelObserver = null;
                    sentinel.remove();
                }
            } else {
                tableBody.appendChild(frag);
            }
        };

        if (typeof IntersectionObserver === 'undefined' || displayWarranties.length <= STATUS_ROW_CHUNK_SIZE) {
            appendChunk(displayWarranties.length);
            return;
        }

        const sentinel = document.createElement('tr');
        sentinel.className = 'status-load-sentinel';
        sentinel.setAttribute('aria-hidden', 'true');
        sentinel.innerHTML = `<td colspan="${colspan}" style="height:1px;padding:0;border:0;"></td>`;
        tableBody.appendChild(sentinel);
        appendChunk(STATUS_ROW_CHUNK_SIZE, sentinel);

        if (rendered < displayWarranties.length) {
            statusSentinelObserver = new IntersectionObserver(
                (entries) => { if (sessionId === statusRenderSessionId && entries.some(e => e.isIntersecting)) appendChunk(STATUS_ROW_CHUNK_SIZE, sentinel); },
                { rootMargin: '600px 0px' }
            );
            statusSentinelObserver.observe(sentinel);
        }
    }

    function exportStatusCSV() {
        const displayWarranties = getDisplayWarranties();
        if (!displayWarranties.length) {
            showToast(tStatus('messages.no_warranties_to_export', 'No warranties to export'), 'info');
            return;
        }

        // CSV-02: neutralize spreadsheet formula injection by prefixing a tab.
        const neutralizeCsvFormula = (value) => {
            const text = String(value);
            const firstNonSpace = text.replace(/^ +/, '')[0];
            const firstNonWhitespace = text.trimStart()[0];
            if (firstNonSpace === '\t' || firstNonSpace === '\r'
                || firstNonWhitespace === '=' || firstNonWhitespace === '+'
                || firstNonWhitespace === '-' || firstNonWhitespace === '@') {
                return '\t' + text;
            }
            return text;
        };

        const headers = [
            'ProductName', 'PurchaseDate', 'IsLifetime', 'WarrantyDurationYears', 'WarrantyDurationMonths',
            'WarrantyDurationDays', 'ExpirationDate', 'Status', 'PurchasePrice', 'SerialNumber',
            'ProductURL', 'Tags', 'Vendor', 'Notes', 'Currency', 'ModelNumber', 'WarrantyType'
        ];
        const escapeField = (field) => `"${neutralizeCsvFormula(String(field)).replace(/"/g, '""')}"`;
        const jsonList = (arr, prop) => Array.isArray(arr) ? JSON.stringify(arr.map(x => (x && x[prop]) || x).filter(Boolean)) : '[]';

        const lines = [headers.join(','), ...displayWarranties.map(w => [
            w.product_name || '',
            w.purchase_date ? formatDateYYYYMMDD(new Date(w.purchase_date)) : '',
            w.is_lifetime ? 'TRUE' : 'FALSE',
            w.warranty_duration_years || 0,
            w.warranty_duration_months || 0,
            w.warranty_duration_days || 0,
            (!w.is_lifetime && w.expiration_date) ? formatDateYYYYMMDD(new Date(w.expiration_date)) : '',
            getWarrantyStatusInfo(w).text,
            (w.purchase_price !== null && w.purchase_price !== undefined && w.purchase_price !== '') ? w.purchase_price : '',
            jsonList(w.serial_numbers, 'serial_number'),
            w.product_url || '',
            jsonList(w.tags, 'name'),
            w.vendor || '',
            w.notes || '',
            w.currency || '',
            w.model_number || '',
            w.warranty_type || ''
        ].map(escapeField).join(','))];

        const url = URL.createObjectURL(new Blob([lines.join('\n') + '\n'], { type: 'text/csv;charset=utf-8;' }));
        const link = Object.assign(document.createElement('a'), {
            href: url,
            download: `warranties_export_${formatDateYYYYMMDD(new Date())}.csv`
        });
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
        showToast(tStatus('messages.exported_warranties_successfully', `Exported ${displayWarranties.length} warranties`, { count: displayWarranties.length }), 'success');
    }

    async function toggleWarrantyDetails(warrantyId, clickedRow, forceRefetch = false) {
        const nextRow = clickedRow.nextElementSibling;
        if (nextRow?.classList.contains('warranty-details-row')) {
            nextRow.remove();
            clickedRow.classList.remove('details-expanded');
            return;
        }
        document.querySelectorAll('.warranty-details-row').forEach(r => r.remove());
        document.querySelectorAll('tr.details-expanded').forEach(r => r.classList.remove('details-expanded'));
        clickedRow.classList.add('details-expanded');
        setLoadingState(true);

        try {
            let warrantyDetails = forceRefetch ? null : warrantyById.get(String(warrantyId));
            if (forceRefetch || !warrantyDetails || !warrantyDetails.notes) {
                warrantyDetails = await fetchWarrantyDetails(warrantyId);
                const idx = allWarranties.findIndex(w => String(w.id) === String(warrantyId));
                const merged = idx !== -1 ? (allWarranties[idx] = { ...allWarranties[idx], ...warrantyDetails }) : (allWarranties.push(warrantyDetails), warrantyDetails);
                warrantyById.set(String(warrantyId), merged);
            }

            const tr = (key, fb, opts) => escapeHTML(tStatus(key, fb, opts));
            const naText = tr('warranties.na', 'N/A');
            const storedInPaperless = tr('warranties.stored_in_paperless', 'Stored in Paperless-ngx');
            const docRow = (label, path, pid, viewLabel) => path
                ? `<p><strong>${label}:</strong> <a href="#" onclick="window.openSecureFile('${escapeHTML(path)}'); return false;">${viewLabel}</a></p>`
                : pid
                    ? `<p><strong>${label}:</strong> <a href="#" onclick="window.openPaperlessDocument(${pid}); return false;">${viewLabel}</a> <i class="fas fa-cloud" style="color: #4dabf7; margin-left: 4px; font-size: 0.8em;" title="${storedInPaperless}"></i></p>`
                    : `<p><strong>${label}:</strong> ${naText}</p>`;

            const price = warrantyDetails.purchase_price !== null && warrantyDetails.purchase_price !== undefined
                ? escapeHTML(userCurrencySymbol) + parseFloat(warrantyDetails.purchase_price).toFixed(2)
                : naText;
            const detailExpiryCount = Number(warrantyDetails.expiry_change_count) || 0;
            const editLabel = tr('warranties.edit_warranty', 'Edit Warranty');
            const viewOnlyTitle = escapeHTML(tStatus('warranties.view_only_not_your_warranty', 'View only - not your warranty'));

            const docsHtml = [
                [tr('warranties.invoice_receipt_short', 'Invoice'), warrantyDetails.invoice_path, warrantyDetails.paperless_invoice_id, tr('warranties.view_invoice', 'View Invoice')],
                [tr('warranties.product_manual_short', 'Manual'), warrantyDetails.manual_path, warrantyDetails.paperless_manual_id, tr('warranties.view_manual', 'View Manual')],
                [tr('warranties.files_short', 'Other Files'), warrantyDetails.other_document_path, warrantyDetails.paperless_other_id, tr('warranties.view_files', 'View Files')]
            ].map(args => docRow(...args)).join('');

            const serialsHtml = Array.isArray(warrantyDetails.serial_numbers) && warrantyDetails.serial_numbers.length
                ? `<div style="flex: 1 1 300px;"><h4>${tr('warranties.serial_numbers', 'Serial Numbers')}</h4><ul>${warrantyDetails.serial_numbers.map(sn => `<li>${escapeHTML(sn.serial_number || sn)}</li>`).join('')}</ul></div>`
                : '';
            const notesHtml = warrantyDetails.notes && String(warrantyDetails.notes).trim()
                ? `<div style="flex: 1 1 100%; margin-top: 10px;"><h4>${tr('warranties.notes', 'Notes')}</h4><pre style="white-space: pre-wrap; word-wrap: break-word; background-color: var(--notes-bg, #efefef); padding: 10px; border-radius: 4px;">${escapeHTML(warrantyDetails.notes)}</pre></div>`
                : '';
            const historyHtml = detailExpiryCount > 0
                ? `<div class="status-expiry-history-section" style="flex: 1 1 100%; margin-top: 10px;"><h4>${tr('warranties.expiry_history_count_title', `Expiry History (${detailExpiryCount})`, { count: detailExpiryCount })}</h4><div class="status-expiry-history-list"><p class="expiry-history-loading">${tr('warranties.expiry_history_loading', 'Loading expiry history...')}</p></div></div>`
                : '';
            const disabledAttr = canEditWarranty(warrantyDetails.user_id) ? '' : ` disabled title="${viewOnlyTitle}"`;
            const editBtnHtml = `<button class="btn btn-primary edit-warranty-status-btn" data-warranty-id="${warrantyDetails.id}"${disabledAttr}>${editLabel}</button>`;

            const detailsRow = Object.assign(document.createElement('tr'), { className: 'warranty-details-row' });
            const detailsCell = Object.assign(document.createElement('td'), { colSpan: clickedRow.cells.length });
            detailsCell.style.cssText = 'padding: 15px; background-color: var(--details-bg, #f9f9f9);';
            detailsCell.innerHTML = `<div class="warranty-details-content" style="display: flex; flex-wrap: wrap; gap: 20px;">`
                + `<div style="flex: 1 1 300px;"><h4>${tr('warranties.core_information', 'Core Information')}</h4>`
                + `<p><strong>${tr('warranties.product_url', 'Product URL')}:</strong> ${warrantyDetails.product_url ? `<a href="${escapeHTML(sanitizeUrl(warrantyDetails.product_url))}" target="_blank" rel="noopener noreferrer">${escapeHTML(warrantyDetails.product_url)}</a>` : naText}</p>`
                + `<p><strong>${tr('warranties.purchase_price', 'Purchase Price')}:</strong> ${price}</p>`
                + `<p><strong>${tr('warranties.vendor', 'Vendor')}:</strong> ${escapeHTML(warrantyDetails.vendor || '') || naText}</p>`
                + `<p><strong>${tr('warranties.warranty_type', 'Warranty Type')}:</strong> ${escapeHTML(warrantyDetails.warranty_type || '') || naText}</p></div>`
                + `<div style="flex: 1 1 300px;"><h4>${tr('warranties.documents_and_files', 'Documents & Files')}</h4>${docsHtml}</div>`
                + `${serialsHtml}${notesHtml}${historyHtml}</div>`
                + `<div class="warranty-details-actions" style="margin-top: 15px; text-align: right;">${editBtnHtml}</div>`;

            detailsRow.appendChild(detailsCell);
            clickedRow.parentNode.insertBefore(detailsRow, clickedRow.nextSibling);

            if (detailExpiryCount > 0 && typeof window.fetchExpiryHistory === 'function' && typeof window.renderExpiryHistoryList === 'function') {
                const container = detailsCell.querySelector('.status-expiry-history-list');
                if (container) {
                    window.fetchExpiryHistory(warrantyDetails.id)
                        .then(entries => { if (detailsRow.isConnected) window.renderExpiryHistoryList(container, entries); })
                        .catch(err => {
                            if (!detailsRow.isConnected) return;
                            container.textContent = '';
                            container.appendChild(Object.assign(document.createElement('p'), {
                                className: 'expiry-history-error',
                                textContent: err?.message || tStatus('warranties.expiry_history_load_error', 'Failed to load expiry history.')
                            }));
                        });
                }
            }
        } catch (error) {
            console.error('Error in toggleWarrantyDetails:', error);
            showToast(`Error: ${error.message}`, 'error');
        } finally {
            setLoadingState(false);
        }
    }

    async function loadUserPreferences() {
        try {
            const token = getAuthToken();
            if (!token) return;
            if (!window._warrackerUserPrefsPromise) {
                window._warrackerUserPrefsPromise = fetch('/api/auth/preferences', {
                    headers: { 'Authorization': `Bearer ${token}` }
                }).then(r => (r.ok ? r.json() : (window._warrackerUserPrefsPromise = null)))
                    .catch(err => { window._warrackerUserPrefsPromise = null; throw err; });
            }
            const prefs = await window._warrackerUserPrefsPromise;
            if (prefs?.expiring_soon_days !== undefined) EXPIRING_SOON_DAYS = parseInt(prefs.expiring_soon_days, 10);
            if (prefs?.currency_symbol) userCurrencySymbol = prefs.currency_symbol;
        } catch (error) {
            console.error('Error loading user preferences:', error);
        }
    }

    async function initDashboard(forceRefresh = false) {
        if (!forceRefresh && isDashboardInitialized && !initDashboardPromise) return;
        if (!forceRefresh && initDashboardPromise) return initDashboardPromise;

        const mySeq = ++dashboardLoadSeq;
        const runPromise = (async () => {
            try {
                setLoadingState(true);
                if (!window.auth?.isAuthenticated?.()) throw new Error('Authentication required.');
                const useGlobal = readPref('viewScope', 'personal') === 'global';
                const statsUrl = window.location.origin + (useGlobal ? '/api/statistics/global' : '/api/statistics');
                const [, , data] = await Promise.all([loadUserPreferences(), initViewControls(), apiFetch(statsUrl)]);
                if (mySeq !== dashboardLoadSeq) return;
                isGlobalView = useGlobal;
                hideError();

                const warranties = data.all_warranties || [];
                updateRecentExpirations(warranties);

                const dist = data.total > 0 ? data : {};
                updateSummaryCounts(dist);
                createStatusChart(dist);

                const timeline = Array.isArray(warranties) && warranties.length ? extractTimelineData(warranties) : [];
                createTimelineChart(timeline.length ? timeline : (Array.isArray(data.timeline) ? data.timeline : []));
                isDashboardInitialized = true;
            } catch (error) {
                if (mySeq !== dashboardLoadSeq) return;
                console.error('Failed to initialize dashboard:', error);
                showError('Failed to load dashboard data.', error.message);
                isDashboardInitialized = false;
            } finally {
                if (mySeq === dashboardLoadSeq) setLoadingState(false);
                if (initDashboardPromise === runPromise) initDashboardPromise = null;
            }
        })();
        initDashboardPromise = runPromise;
        return runPromise;
    }

    function prepareWarrantyForEditModal(fresh, cached) {
        const w = { ...fresh };
        if (cached) {
            if (Array.isArray(cached.tags) && cached.tags.length && (!Array.isArray(w.tags) || !w.tags.length)) w.tags = cached.tags;
            const cachedSimple = Array.isArray(cached.serial_numbers) && (!cached.serial_numbers.length || typeof cached.serial_numbers[0] === 'string');
            if (cachedSimple && cached.serial_numbers.length && (!Array.isArray(w.serial_numbers) || typeof w.serial_numbers[0] === 'object')) {
                w.serial_numbers = cached.serial_numbers;
            }
            if (typeof cached.vendor === 'string' && cached.vendor.trim() && (typeof w.vendor !== 'string' || !w.vendor.trim())) {
                w.vendor = cached.vendor;
            }
        }
        const rawSerials = Array.isArray(w.serial_numbers) ? w.serial_numbers : [];
        const serials = rawSerials.length && typeof rawSerials[0] === 'object'
            ? rawSerials.map(sn => sn?.serial_number).filter(s => typeof s === 'string' && s.trim())
            : (rawSerials.length && typeof rawSerials[0] !== 'string' ? [] : rawSerials);
        const safeFmt = (val) => { try { return val ? formatDateYYYYMMDD(new Date(val)) : val; } catch (_) { return val; } };

        return {
            ...w,
            product_name: w.product_name || '',
            purchase_date: safeFmt(w.purchase_date),
            expiration_date: w.is_lifetime ? null : safeFmt(w.expiration_date),
            tags: Array.isArray(w.tags) ? w.tags : [],
            serial_numbers: serials,
            vendor: typeof w.vendor === 'string' ? w.vendor : '',
            warranty_duration_years: w.warranty_duration_years || 0,
            warranty_duration_months: w.warranty_duration_months || 0,
            warranty_duration_days: w.warranty_duration_days || 0,
            invoice_path: w.invoice_path || null,
            manual_path: w.manual_path || null,
            other_document_path: w.other_document_path || null
        };
    }

    document.addEventListener('click', async (event) => {
        if (!event.target?.classList?.contains('edit-warranty-status-btn')) return;
        const warrantyId = event.target.dataset.warrantyId;
        if (!warrantyId) {
            showToast(tStatus('messages.cannot_edit_missing_id', 'Cannot edit warranty: ID is missing.'), 'error');
            return;
        }
        setLoadingState(true);
        if (typeof showLoadingSpinner === 'function') showLoadingSpinner();
        try {
            const fresh = await fetchWarrantyDetails(warrantyId);
            if (typeof hideLoadingSpinner === 'function') hideLoadingSpinner();
            const payload = prepareWarrantyForEditModal(fresh, warrantyById.get(String(warrantyId)));
            if (typeof window.openEditModal === 'function') {
                window.currentEditingWarrantyIdStatusPage = warrantyId;
                await window.openEditModal(payload);
            } else {
                showToast(tStatus('messages.edit_modal_not_available', 'Edit modal functionality is not available.'), 'error');
            }
        } catch (error) {
            console.error('Error preparing for editing:', error);
            const msg = error.message || 'Could not load warranty details for editing.';
            showToast(tStatus('messages.error_colon', `Error: ${msg}`, { error: msg }), 'error');
        } finally {
            if (typeof hideLoadingSpinner === 'function') hideLoadingSpinner();
            setLoadingState(false);
        }
    });

    window.addEventListener('warrantyUpdated', async (event) => {
        const warrantyId = window.currentEditingWarrantyIdStatusPage || event.detail?.id;
        if (!warrantyId) return;
        delete window.currentEditingWarrantyIdStatusPage;
        await initDashboard(true);
        setTimeout(() => {
            const row = document.querySelector(`#recentExpirationsBody tr[data-warranty-id="${warrantyId}"]`);
            if (row) toggleWarrantyDetails(warrantyId, row, true);
        }, 100);
    });

    function initStatusPage() {
        if (isDOMHandlerAttached) return;
        isDOMHandlerAttached = true;

        if (window.i18n?.t) {
            initDashboard();
        } else {
            window.addEventListener('i18nReady', () => initDashboard(), { once: true });
            setTimeout(() => { if (!window.i18n?.t) initDashboard(); }, 5000);
        }

        $('refreshDashboardBtn')?.addEventListener('click', () => {
            const btn = $('refreshDashboardBtn');
            isDashboardInitialized = false;
            initDashboardPromise = null;
            btn?.classList.add('loading');
            initDashboard(true).finally(() => btn?.classList.remove('loading'));
        });

        const searchInput = $('searchWarranties');
        if (searchInput) {
            let timer = null;
            searchInput.addEventListener('input', () => {
                clearTimeout(timer);
                timer = setTimeout(() => { timer = null; filterAndSortWarranties(); }, 150);
            });
        }

        const totalValueCard = $('totalValueCard');
        const totalValuePopover = $('totalValuePopover');
        if (totalValueCard && totalValuePopover) {
            const togglePopover = () => totalValuePopover.classList.toggle('show');
            totalValueCard.addEventListener('click', (e) => { e.stopPropagation(); togglePopover(); });
            totalValueCard.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); togglePopover(); }
            });
            document.addEventListener('click', (e) => { if (!totalValueCard.contains(e.target)) totalValuePopover.classList.remove('show'); });
            document.addEventListener('keydown', (e) => { if (e.key === 'Escape') totalValuePopover.classList.remove('show'); });
        }

        const filterSelect = $('statusFilter');
        if (filterSelect) {
            const saved = readPref('statusPageStatusFilter', 'all');
            if (saved && filterSelect.value !== saved) filterSelect.value = saved;
            filterSelect.addEventListener('change', () => {
                writePref('statusPageStatusFilter', filterSelect.value, 'all');
                filterAndSortWarranties();
            });
        }

        $('exportBtn')?.addEventListener('click', exportStatusCSV);

        document.querySelectorAll('#recentExpirationsTable th.sortable').forEach(header => {
            if (!header.parentNode) return;
            const clone = header.cloneNode(true);
            header.parentNode.replaceChild(clone, header);
            clone.addEventListener('click', () => {
                const col = clone.getAttribute('data-sort');
                currentSort = currentSort.column === col
                    ? { column: col, direction: currentSort.direction === 'asc' ? 'desc' : 'asc' }
                    : { column: col, direction: 'asc' };
                filterAndSortWarranties();
            });
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initStatusPage, { once: true });
    } else {
        setTimeout(initStatusPage, 0);
    }
})();
