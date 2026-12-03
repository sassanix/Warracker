document.addEventListener('DOMContentLoaded', () => {
    const currentVersion = '1.0.9';
    const updateStatus = document.getElementById('updateStatus');
    const updateLink = document.getElementById('updateLink');
    const versionDisplay = document.getElementById('versionDisplay');
    const t = (key, fallback, opts) =>
        (window.i18next?.isInitialized && window.i18next.t ? window.i18next.t(key, opts) : null) || fallback;

    const compareVersions = (v1, v2) => {
        const a = v1.split('.').map(Number), b = v2.split('.').map(Number);
        for (let i = 0; i < Math.max(a.length, b.length); i++) {
            if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0) ? 1 : -1;
        }
        return 0;
    };

    const setStatus = (text, color) => {
        if (!updateStatus) return;
        updateStatus.removeAttribute('data-i18n');
        updateStatus.textContent = text;
        updateStatus.style.color = color;
    };

    (async () => {
        try {
            const res = await fetch('https://api.github.com/repos/sassanix/Warracker/releases/latest');
            if (!res.ok) throw new Error('Failed to fetch release information');
            const data = await res.json();
            if (compareVersions(data.tag_name.replace('v', ''), currentVersion) > 0) {
                setStatus(t('about.new_version_available', `New version ${data.tag_name} available!`, { version: data.tag_name }), 'var(--success-color)');
                if (updateLink) { updateLink.href = data.html_url; updateLink.style.display = 'inline-block'; }
            } else {
                setStatus(t('about.latest_version', 'You are using the latest version'), 'var(--success-color)');
            }
        } catch {
            setStatus(t('about.update_check_failed', 'Failed to check for updates'), 'var(--error-color)');
        }
    })();

    if (versionDisplay) {
        const updateVersionDisplay = () => {
            versionDisplay.removeAttribute('data-i18n');
            const label = t('about.version', 'Version');
            versionDisplay.textContent = (label !== 'about.version' ? label : 'Version') + ' v' + currentVersion;
        };
        updateVersionDisplay();
        window.addEventListener('i18nReady', updateVersionDisplay);
        window.addEventListener('languageChanged', updateVersionDisplay);
    }
});