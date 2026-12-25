# backend/oidc_handler.py
from datetime import UTC, datetime, timedelta
import hashlib
import logging
import os
import secrets
from urllib.parse import urlparse
import uuid

from flask import Blueprint, current_app, jsonify, redirect, url_for
import psycopg2.errors
import requests

from .auth_utils import acquire_first_user_lock
from .db_handler import db_cursor
from .extensions import oauth

logger = logging.getLogger(__name__)
oidc_bp = Blueprint('oidc', __name__)

_OIDC_ENV_MAP = (
    ('oidc_enabled', 'OIDC_ENABLED'),
    ('oidc_provider_name', 'OIDC_PROVIDER_NAME'),
    ('oidc_client_id', 'OIDC_CLIENT_ID'),
    ('oidc_issuer_url', 'OIDC_ISSUER_URL'),
    ('oidc_scope', 'OIDC_SCOPE'),
    ('oidc_only_mode', 'OIDC_ONLY_MODE'),
    ('oidc_skip_login_screen', 'OIDC_SKIP_LOGIN_SCREEN'),
)
_OIDC_ENV_SWITCHES = frozenset({'oidc_enabled', 'oidc_only_mode', 'oidc_skip_login_screen'})


def _env_or_db(env_var, db_settings, db_key, default=''):
    """Resolve an OIDC setting with Environment > DB > Default precedence."""
    env_val = os.environ.get(env_var)
    return env_val if env_val is not None else db_settings.get(db_key, default)


def _frontend_base_url():
    base = (
        (os.environ.get('FRONTEND_URL') or '').strip()
        or (os.environ.get('APP_BASE_URL') or '').strip()
        or (current_app.config.get('APP_BASE_URL') or '').strip()
    )
    return base.rstrip('/')


def _oidc_error_redirect(error_query):
    return redirect(f"{_frontend_base_url()}/login.html?{error_query}")


def oidc_env_overrides():
    """Return {site_settings key: env var name} for each OIDC setting overridden by env."""
    env = os.environ
    overrides = {key: var for key, var in _OIDC_ENV_MAP if env.get(var) is not None}
    if env.get('OIDC_CLIENT_SECRET_FILE'):
        overrides['oidc_client_secret'] = 'OIDC_CLIENT_SECRET_FILE'
    elif env.get('OIDC_CLIENT_SECRET') is not None:
        overrides['oidc_client_secret'] = 'OIDC_CLIENT_SECRET'
    if env.get('OIDC_ADMIN_GROUP'):
        overrides['oidc_admin_group'] = 'OIDC_ADMIN_GROUP'
    return overrides


def oidc_env_values(overrides=None):
    """Return effective values for env-overridden OIDC settings (excluding client secret)."""
    overrides = oidc_env_overrides() if overrides is None else overrides
    values = {}
    for key, var in overrides.items():
        if key == 'oidc_client_secret':
            continue
        raw = os.environ.get(var, '')
        values[key] = raw.lower() == 'true' if key in _OIDC_ENV_SWITCHES else raw
    return values


def _userinfo_subject_matches(id_token_claims, userinfo):
    """True when the userinfo subject agrees with the ID token, or is absent (AUTH-11)."""
    userinfo_subject = userinfo.get('sub')
    return not userinfo_subject or userinfo_subject == id_token_claims.get('sub')


def _claim_is_true(value):
    """True only for an explicit boolean/string true claim value."""
    return value is True or (isinstance(value, str) and value.strip().lower() == 'true')


def _normalize_email_claim(value):
    """Return a trimmed non-empty string email claim, or None."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _extract_oidc_email(id_token_claims, userinfo):
    """Extract (email, email_verified) from ID token and userinfo claims.

    Prefers the ID token email when present. If the ID token omits
    ``email_verified`` (``None``), accepts ``userinfo.email_verified``
    only when userinfo asserts the same email address case-insensitively.
    An explicit ``email_verified`` claim on the ID token is authoritative.
    """
    id_email = _normalize_email_claim(id_token_claims.get('email'))
    ui_email = _normalize_email_claim(userinfo.get('email'))
    if id_email:
        id_verified_raw = id_token_claims.get('email_verified')
        if id_verified_raw is not None:
            return id_email, _claim_is_true(id_verified_raw)
        if ui_email and ui_email.lower() == id_email.lower():
            return id_email, _claim_is_true(userinfo.get('email_verified'))
        return id_email, False
    if ui_email:
        return ui_email, _claim_is_true(userinfo.get('email_verified'))
    return None, False


def _provider_supports_pkce(issuer_url):
    """True when the provider discovery document advertises PKCE S256 (#288)."""
    from .utils import validate_admin_http_url
    try:
        safe_issuer = validate_admin_http_url(issuer_url, 'OIDC issuer URL', allow_empty=False)
    except ValueError as e:
        logger.warning(f"[OIDC_INIT] Rejecting unsafe OIDC issuer URL ({e}); continuing without PKCE.")
        return False
    metadata_url = f"{safe_issuer.rstrip('/')}/.well-known/openid-configuration"
    try:
        response = requests.get(metadata_url, timeout=5, allow_redirects=False)
        response.raise_for_status()
        if 300 <= getattr(response, 'status_code', 200) < 400:
            logger.warning(f"[OIDC_INIT] Discovery document at {metadata_url} returned redirect; continuing without PKCE.")
            return False
        methods = response.json().get('code_challenge_methods_supported') or []
    except (requests.RequestException, ValueError, AttributeError) as e:
        logger.warning(f"[OIDC_INIT] Could not read discovery document at {metadata_url} ({e}); continuing without PKCE.")
        return False
    return 'S256' in methods


_last_oidc_config_version = None


def ensure_oidc_client_current():
    """Reload the process-local Authlib client if another worker updated OIDC settings."""
    from .db_handler import get_db_connection, get_site_setting, release_db_connection
    db_version = get_site_setting('oidc_config_version', '')
    if db_version and db_version != _last_oidc_config_version:
        init_oidc_client(current_app._get_current_object(), get_db_connection, release_db_connection)


def init_oidc_client(current_app_instance, db_conn_func, db_release_func):
    """Initialize the Authlib OIDC client from environment variables and site_settings."""
    global _last_oidc_config_version
    conn = None
    oidc_db_settings = {}
    try:
        conn = db_conn_func()
        if conn:
            with conn.cursor() as cur:
                cur.execute("SELECT key, value FROM site_settings WHERE key LIKE 'oidc_%%'")
                oidc_db_settings = dict(cur.fetchall())
    except Exception as e:
        logger.error(f"[OIDC_INIT] Error fetching OIDC settings from DB: {e}")
    finally:
        if conn:
            db_release_func(conn)

    if 'oidc_config_version' in oidc_db_settings:
        _last_oidc_config_version = oidc_db_settings['oidc_config_version']

    is_enabled = _env_or_db('OIDC_ENABLED', oidc_db_settings, 'oidc_enabled', 'false').lower() == 'true'
    current_app_instance.config['OIDC_ENABLED'] = is_enabled
    if not is_enabled:
        current_app_instance.config['OIDC_PROVIDER_NAME'] = None
        return

    provider_name = _env_or_db('OIDC_PROVIDER_NAME', oidc_db_settings, 'oidc_provider_name', 'oidc')
    client_id = _env_or_db('OIDC_CLIENT_ID', oidc_db_settings, 'oidc_client_id', '')
    client_secret = _env_or_db('OIDC_CLIENT_SECRET', oidc_db_settings, 'oidc_client_secret', '')
    if os.environ.get('OIDC_CLIENT_SECRET_FILE'):
        with open(os.environ['OIDC_CLIENT_SECRET_FILE'], 'r') as fh:
            client_secret = fh.read().strip()
    issuer_url = _env_or_db('OIDC_ISSUER_URL', oidc_db_settings, 'oidc_issuer_url', '')
    scope = _env_or_db('OIDC_SCOPE', oidc_db_settings, 'oidc_scope', 'openid email profile')

    current_app_instance.config['OIDC_PROVIDER_NAME'] = provider_name
    if not (client_id and client_secret and issuer_url):
        logger.warning("[OIDC_INIT] OIDC enabled, but critical parameters are missing.")
        current_app_instance.config['OIDC_ENABLED'] = False
        return

    pkce_enabled = _provider_supports_pkce(issuer_url)
    current_app_instance.config['OIDC_PKCE_ENABLED'] = pkce_enabled
    client_kwargs = {'scope': scope}
    if pkce_enabled:
        client_kwargs['code_challenge_method'] = 'S256'

    oauth.register(
        name=provider_name,
        client_id=client_id,
        client_secret=client_secret,
        server_metadata_url=f"{issuer_url.rstrip('/')}/.well-known/openid-configuration",
        client_kwargs=client_kwargs,
        override=True,
    )
    logger.info(f"[OIDC_INIT] Registered OIDC client '{provider_name}' (PKCE={pkce_enabled}).")


@oidc_bp.route('/oidc/login')
def oidc_login_route():
    ensure_oidc_client_current()
    if not current_app.config.get('OIDC_ENABLED'):
        return jsonify({'message': 'OIDC (SSO) login is not enabled.'}), 403
    provider = current_app.config.get('OIDC_PROVIDER_NAME')
    if not provider:
        return jsonify({'message': 'OIDC provider not configured correctly.'}), 500

    # Pin redirect_uri to explicitly configured base URL so spoofed Host headers can't alter it (H-03).
    candidates = [
        val for val in (
            (os.environ.get('FRONTEND_URL') or '').strip(),
            (os.environ.get('APP_BASE_URL') or '').strip(),
        )
        if val.startswith(('http://', 'https://'))
    ]
    non_local = [
        val for val in candidates
        if (urlparse(val).hostname or '').lower() not in ('localhost', '127.0.0.1', '::1')
    ]
    configured_base = non_local[0] if non_local else (candidates[0] if candidates else '')
    if configured_base:
        redirect_uri = f"{configured_base.rstrip('/')}{url_for('oidc.oidc_callback_route', _external=False)}"
    else:
        redirect_uri = url_for('oidc.oidc_callback_route', _external=True)

    if os.environ.get('FLASK_ENV') == 'production' and not redirect_uri.startswith('https'):
        redirect_uri = redirect_uri.replace('http://', 'https://', 1)

    return oauth.create_client(provider).authorize_redirect(redirect_uri)


def _registration_enabled(cur):
    cur.execute("SELECT value FROM site_settings WHERE key = 'registration_enabled'")
    row = cur.fetchone()
    return True if not row else row[0].lower() == 'true'


@oidc_bp.route('/oidc/callback')
def oidc_callback_route():
    ensure_oidc_client_current()
    if not current_app.config.get('OIDC_ENABLED'):
        return _oidc_error_redirect("oidc_error=oidc_disabled")
    provider = current_app.config.get('OIDC_PROVIDER_NAME')
    if not provider:
        return _oidc_error_redirect("oidc_error=oidc_misconfigured")

    client = oauth.create_client(provider)
    try:
        token_data = client.authorize_access_token()
    except Exception as e:
        logger.error(f"[OIDC_HANDLER] Error authorizing access token: {e}")
        return _oidc_error_redirect("oidc_error=token_exchange_failed")
    if not token_data:
        return _oidc_error_redirect("oidc_error=token_missing")

    token_id_claims = token_data.get('userinfo')
    if not token_id_claims:
        return _oidc_error_redirect("oidc_error=userinfo_missing")

    try:
        userinfo = client.userinfo(token=token_data)
    except Exception as e:
        logger.error(f"[OIDC_HANDLER] Error fetching userinfo: {e}")
        return _oidc_error_redirect("oidc_error=userinfo_fetch_failed")
    if not userinfo:
        return _oidc_error_redirect("oidc_error=userinfo_missing")

    oidc_subject = token_id_claims.get('sub')
    oidc_issuer = token_id_claims.get('iss')
    if not oidc_subject:
        return _oidc_error_redirect("oidc_error=subject_missing")
    if not _userinfo_subject_matches(token_id_claims, userinfo):
        logger.error("[OIDC_HANDLER] userinfo subject does not match ID token subject; refusing login.")
        return _oidc_error_redirect("oidc_error=subject_mismatch")

    email, email_verified = _extract_oidc_email(token_id_claims, userinfo)
    first_name = token_id_claims.get('given_name') or userinfo.get('given_name', '')
    last_name = token_id_claims.get('family_name') or userinfo.get('family_name', '')
    if not first_name and not last_name:
        first_name = token_id_claims.get('name') or userinfo.get('name', '')

    raw_groups = token_id_claims.get('groups')
    if raw_groups is None:
        raw_groups = userinfo.get('groups')
    # Only accept collections of discrete group names so `"admin" in "non-admin"` never matches.
    user_groups = [str(g) for g in raw_groups if isinstance(g, str)] if isinstance(raw_groups, (list, tuple, set)) else []

    try:
        with db_cursor() as (cur, conn):
            cur.execute(
                "SELECT id, username, email, first_name, last_name, is_admin, is_owner, is_active "
                "FROM users WHERE oidc_sub = %s AND oidc_issuer = %s",
                (oidc_subject, oidc_issuer),
            )
            user_db_data = cur.fetchone()
            if user_db_data and not user_db_data[7]:
                return _oidc_error_redirect("oidc_error=account_inactive")

            admin_oidc_group = os.environ.get('OIDC_ADMIN_GROUP')
            if not admin_oidc_group:
                cur.execute("SELECT value FROM site_settings WHERE key = 'oidc_admin_group'")
                row = cur.fetchone()
                admin_oidc_group = row[0] if row else None

            user_id = None
            is_new_user = False

            if user_db_data:
                user_id = user_db_data[0]
                updates, params = [], []
                if email and email != user_db_data[2]:
                    # GHSA-vgmm-hpcp-9cw9: an IdP-asserted email change
                    # applies only when verified and not already used by
                    # another account under case-insensitive comparison.
                    if not email_verified:
                        logger.warning(
                            "[OIDC_HANDLER] Ignoring unverified email change for user %s.",
                            user_id,
                        )
                    else:
                        cur.execute(
                            "SELECT id FROM users WHERE LOWER(email) = LOWER(%s) AND id <> %s",
                            (email, user_id),
                        )
                        if cur.fetchone():
                            return _oidc_error_redirect(
                                "oidc_error=email_conflict_existing_account")
                        updates.append("email = %s")
                        params.append(email)
                for col, new_val, old_val in (
                    ('first_name', first_name, user_db_data[3]),
                    ('last_name', last_name, user_db_data[4]),
                ):
                    if new_val and new_val != old_val:
                        updates.append(f"{col} = %s")
                        params.append(new_val)
                if admin_oidc_group:
                    is_admin = (admin_oidc_group in user_groups) or user_db_data[6]
                    if is_admin != user_db_data[5]:
                        updates.append("is_admin = %s")
                        params.append(is_admin)
                if updates:
                    cur.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = %s", (*params, user_id))
            else:
                registration_enabled = _registration_enabled(cur)
                cur.execute("SELECT COUNT(*) FROM users")
                if not registration_enabled and cur.fetchone()[0] > 0:
                    return _oidc_error_redirect("oidc_error=registration_disabled")

                is_new_user = True
                if not email:
                    return _oidc_error_redirect("oidc_error=email_missing_for_new_user")

                # AUTH-07: serialize first-user owner assignment and
                # case-insensitive email/username conflict checks across
                # concurrent SSO logins.
                acquire_first_user_lock(cur)
                cur.execute("SELECT COUNT(*) FROM users")
                user_count = cur.fetchone()[0]
                if not _registration_enabled(cur) and user_count > 0:
                    conn.rollback()
                    return _oidc_error_redirect("oidc_error=registration_disabled")

                cur.execute(
                    "SELECT id, oidc_sub, oidc_issuer FROM users WHERE LOWER(email) = LOWER(%s)",
                    (email,),
                )
                conflict = cur.fetchone()
                if conflict:
                    conn.rollback()
                    if conflict[1] is None or conflict[2] is None:
                        return _oidc_error_redirect(
                            "oidc_error=email_conflict_local_account")
                    return _oidc_error_redirect(
                        "oidc_error=email_conflict_existing_account")

                username = (
                    token_id_claims.get('preferred_username') or userinfo.get('preferred_username')
                    or token_id_claims.get('name') or userinfo.get('name') or email.split('@')[0]
                )
                cur.execute("SELECT id FROM users WHERE username = %s", (username,))
                if cur.fetchone():
                    username = f"{username}_{str(uuid.uuid4())[:4]}"

                is_owner = user_count == 0
                if admin_oidc_group:
                    is_admin = (admin_oidc_group in user_groups) or is_owner
                else:
                    admin_email = (current_app.config.get('ADMIN_EMAIL') or '').strip().lower()
                    is_admin = is_owner or (email_verified and bool(admin_email) and email.lower() == admin_email)

                cur.execute(
                    "INSERT INTO users (username, email, first_name, last_name, is_admin, is_owner, oidc_sub, oidc_issuer, is_active) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id",
                    (username, email, first_name, last_name, is_admin, is_owner, oidc_subject, oidc_issuer),
                )
                user_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO user_preferences (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
                    (user_id,),
                )

            if not user_id:
                return _oidc_error_redirect("oidc_error=user_processing_failed")

            # AUTH-03: issue a short-lived single-use login code instead of putting the JWT in the URL.
            login_code = secrets.token_urlsafe(32)
            code_hash = hashlib.sha256(login_code.encode()).hexdigest()
            now = datetime.now(UTC)
            cur.execute(
                "INSERT INTO oidc_login_codes (code_hash, user_id, is_new_user, expires_at) VALUES (%s, %s, %s, %s)",
                (code_hash, user_id, is_new_user, now + timedelta(seconds=60)),
            )
            cur.execute("UPDATE users SET last_login = %s WHERE id = %s", (now, user_id))
            conn.commit()

            redirect_target = f"{_frontend_base_url()}/auth-redirect.html?code={login_code}"
            if is_new_user:
                redirect_target += "&new_user=true"
            return redirect(redirect_target)
    except psycopg2.errors.UniqueViolation as e:
        # A concurrent account creation or email change won the race
        # after the conflict pre-check. Report a clean auth error
        # instead of internal_error.
        constraint = (getattr(getattr(e, 'diag', None), 'constraint_name', None) or '').lower()
        if not constraint or 'email' in constraint:
            logger.warning("[OIDC_HANDLER] Email conflict during OIDC callback.")
            return _oidc_error_redirect("oidc_error=email_conflict_existing_account")
        logger.warning("[OIDC_HANDLER] Unique constraint conflict (%s) during OIDC callback.", constraint)
        return _oidc_error_redirect("oidc_error=user_processing_failed")
    except Exception as e:
        logger.error(f"[OIDC_HANDLER] OIDC callback error: {e}", exc_info=True)
        return _oidc_error_redirect("oidc_error=internal_error")


def _build_oidc_status_payload(settings):
    raw_name = _env_or_db('OIDC_PROVIDER_NAME', settings, 'oidc_provider_name', 'SSO Provider')
    return {
        "oidc_enabled": _env_or_db('OIDC_ENABLED', settings, 'oidc_enabled', 'false').lower() == 'true',
        "oidc_only_mode": _env_or_db('OIDC_ONLY_MODE', settings, 'oidc_only_mode', 'false').lower() == 'true',
        "oidc_skip_login_screen": _env_or_db('OIDC_SKIP_LOGIN_SCREEN', settings, 'oidc_skip_login_screen', 'false').lower() == 'true',
        "oidc_provider_display_name": raw_name.capitalize() if raw_name else "SSO Provider",
    }


@oidc_bp.route('/auth/oidc-status', methods=['GET'])
def get_oidc_status_route():
    settings = {}
    try:
        with db_cursor(autocommit=True) as (cur, _):
            cur.execute(
                "SELECT key, value FROM site_settings "
                "WHERE key IN ('oidc_enabled', 'oidc_only_mode', 'oidc_skip_login_screen', 'oidc_provider_name')"
            )
            settings = dict(cur.fetchall())
    except Exception as e:
        logger.error(f"[OIDC_HANDLER] Error fetching OIDC status: {e}")
    return jsonify(_build_oidc_status_payload(settings)), 200
