-- Keep one site setting for the OIDC admin group: oidc_admin_group.
-- The Settings page saves the group as oidc_admin_group, but the OIDC
-- callback used to read admin_oidc_group, a key nothing in the app
-- writes (it could only be set through the settings API or the
-- database). Move a non-empty admin_oidc_group to oidc_admin_group
-- when that one is missing or empty, then drop admin_oidc_group.
-- A group already saved in Settings is kept.
INSERT INTO site_settings (key, value)
SELECT 'oidc_admin_group', value
FROM site_settings
WHERE key = 'admin_oidc_group' AND COALESCE(value, '') <> ''
ON CONFLICT (key) DO UPDATE SET
    value = EXCLUDED.value,
    updated_at = CURRENT_TIMESTAMP
WHERE COALESCE(site_settings.value, '') = '';

DELETE FROM site_settings WHERE key = 'admin_oidc_group';
