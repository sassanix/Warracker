-- Migration 059: Add composite, partial, covering, and functional indexes for high-traffic queries
-- Eliminates full-table scans on file authorization/deletion, pre-sorts warranty lists,
-- enables index-only scans for auth sessions, serial numbers, claims, and notes,
-- and accelerates case-insensitive lookups and expiring-warranty scans.

-- Partial indexes for file authorization and file deletion reference checks
-- (product_photo_path already has idx_warranties_photo_path from migration 030)
CREATE INDEX IF NOT EXISTS idx_warranties_invoice_path
    ON warranties (invoice_path) WHERE invoice_path IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_warranties_manual_path
    ON warranties (manual_path) WHERE manual_path IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_warranties_other_doc_path
    ON warranties (other_document_path) WHERE other_document_path IS NOT NULL;

-- Pre-sorted partial indexes for personal active and archived warranty listings
CREATE INDEX IF NOT EXISTS idx_warranties_user_active_order
    ON warranties (user_id, is_lifetime, expiration_date NULLS LAST, product_name)
    WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_warranties_user_archived_order
    ON warranties (user_id, archived_at DESC NULLS LAST, updated_at DESC NULLS LAST, product_name)
    WHERE archived_at IS NOT NULL;

-- Tight partial indexes for statistics timeline/recent expiring and notification scheduler
CREATE INDEX IF NOT EXISTS idx_warranties_user_expiring
    ON warranties (user_id, expiration_date)
    WHERE is_lifetime = FALSE AND archived_at IS NULL AND voided_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_warranties_global_expiring
    ON warranties (expiration_date)
    WHERE is_lifetime = FALSE AND archived_at IS NULL AND voided_at IS NULL;

-- Composite index for duplicate detection during CSV import
CREATE INDEX IF NOT EXISTS idx_warranties_user_name_date
    ON warranties (user_id, product_name, purchase_date);

-- Covering index for Index-Only Scans in token_required() on every authenticated request
CREATE INDEX IF NOT EXISTS idx_user_sessions_token_user_expires
    ON user_sessions (session_token, user_id, expires_at);

-- Covering/composite indexes for Index-Only Scans in batched warranty hydration
CREATE INDEX IF NOT EXISTS idx_serial_numbers_warranty_inc
    ON serial_numbers (warranty_id) INCLUDE (serial_number);
CREATE INDEX IF NOT EXISTS idx_warranty_claims_warranty_status
    ON warranty_claims (warranty_id, status);
CREATE INDEX IF NOT EXISTS idx_warranty_note_entries_warranty_order
    ON warranty_note_entries (warranty_id, created_at DESC, id DESC);

-- Functional indexes for case-insensitive tag and user email lookups
CREATE INDEX IF NOT EXISTS idx_tags_user_lower_name
    ON tags (user_id, LOWER(name));
CREATE INDEX IF NOT EXISTS idx_users_lower_email
    ON users (LOWER(email));
