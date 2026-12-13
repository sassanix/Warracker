-- Fail closed for unclaimed Paperless documents (GHSA-mpp9-pffj-6qp4).
-- Strict ownership used to default off, and opening admin settings could
-- seed an explicit 'false' even when the admin never chose that posture.
-- Turn it on once during upgrade; an admin who runs a trusted shared
-- Paperless instance can deliberately turn it off again in Settings.
INSERT INTO site_settings (key, value)
VALUES ('paperless_strict_ownership', 'true')
ON CONFLICT (key) DO UPDATE SET
    value = 'true',
    updated_at = CURRENT_TIMESTAMP;
