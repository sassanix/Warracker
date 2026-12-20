-- Migration 062: store auth expiry timestamps as TIMESTAMPTZ (issue #342)
-- oidc_login_codes, user_sessions, and password_reset_tokens previously used
-- TIMESTAMP WITHOUT TIME ZONE while the backend inserted timezone-aware UTC
-- datetimes and compared them against (NOW() AT TIME ZONE 'UTC'). When
-- PostgreSQL ran in a non-UTC timezone, inserting a timestamptz value into a
-- naive TIMESTAMP column converted it to the DB session's local wall-clock
-- time before discarding the offset, causing SSO login codes (and password
-- reset tokens / sessions) to fail immediately west of UTC or stay valid too
-- long east of UTC.
--
-- Altering these columns without an explicit USING clause lets PostgreSQL
-- reinterpret pre-existing naive timestamps in the database's current
-- session timezone — the same timezone PostgreSQL used when writing them —
-- so live sessions and tokens preserve their true UTC instants across upgrade.

ALTER TABLE oidc_login_codes
    ALTER COLUMN expires_at TYPE TIMESTAMP WITH TIME ZONE,
    ALTER COLUMN created_at TYPE TIMESTAMP WITH TIME ZONE;

ALTER TABLE user_sessions
    ALTER COLUMN expires_at TYPE TIMESTAMP WITH TIME ZONE,
    ALTER COLUMN created_at TYPE TIMESTAMP WITH TIME ZONE;

ALTER TABLE password_reset_tokens
    ALTER COLUMN expires_at TYPE TIMESTAMP WITH TIME ZONE,
    ALTER COLUMN created_at TYPE TIMESTAMP WITH TIME ZONE;
