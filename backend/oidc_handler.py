# backend/oidc_handler.py
import hashlib
import os
import secrets
import uuid
from datetime import datetime, UTC, timedelta # Ensure timedelta is imported if used, though not in this snippet
from flask import Blueprint, jsonify, redirect, url_for, current_app, request, session

# Import shared extensions and utilities
try:
    # Try relative imports (when modules are in same directory)
    from .extensions import oauth
    from .db_handler import get_db_connection, release_db_connection
    from .auth_utils import acquire_first_user_lock
except ImportError:
    # Fallback to direct imports
    from extensions import oauth
    from db_handler import get_db_connection, release_db_connection
    from auth_utils import acquire_first_user_lock

import requests

import logging
logger = logging.getLogger(__name__) # Or use current_app.logger inside routes

oidc_bp = Blueprint('oidc', __name__) # url_prefix will be set when registering in app.py


def oidc_env_overrides():
    """Return {site_settings key: environment variable name} for each
    OIDC setting the environment overrides. Only names, never values.

    The precedence matches the readers: init_oidc_client and
    get_oidc_status_route (a variable that is set wins, even when empty
    or 'false'), OIDC_CLIENT_SECRET_FILE over OIDC_CLIENT_SECRET when
    non-empty, the callback's admin-group lookup (OIDC_ADMIN_GROUP wins
    when non-empty), and auth_routes._oidc_only_mode_enabled.
    """
    env = os.environ
    overrides = {}
    for key, var in (
        ('oidc_enabled', 'OIDC_ENABLED'),
        ('oidc_provider_name', 'OIDC_PROVIDER_NAME'),
        ('oidc_client_id', 'OIDC_CLIENT_ID'),
        ('oidc_issuer_url', 'OIDC_ISSUER_URL'),
        ('oidc_scope', 'OIDC_SCOPE'),
        ('oidc_only_mode', 'OIDC_ONLY_MODE'),
        ('oidc_skip_login_screen', 'OIDC_SKIP_LOGIN_SCREEN'),
    ):
        if env.get(var) is not None:
            overrides[key] = var
    if env.get('OIDC_CLIENT_SECRET_FILE'):
        overrides['oidc_client_secret'] = 'OIDC_CLIENT_SECRET_FILE'
    elif env.get('OIDC_CLIENT_SECRET') is not None:
        overrides['oidc_client_secret'] = 'OIDC_CLIENT_SECRET'
    if env.get('OIDC_ADMIN_GROUP'):
        overrides['oidc_admin_group'] = 'OIDC_ADMIN_GROUP'
    return overrides


# The readers treat these as on only when the value is 'true' (any case).
_OIDC_ENV_SWITCHES = ('oidc_enabled', 'oidc_only_mode', 'oidc_skip_login_screen')


def oidc_env_values(overrides=None):
    """Return {site_settings key: value} for each OIDC setting the
    environment overrides, as the readers apply it: the three switches
    as booleans, the other settings as the variable's string. The client
    secret is never included.
    """
    if overrides is None:
        overrides = oidc_env_overrides()
    values = {}
    for key, var in overrides.items():
        if key == 'oidc_client_secret':
            continue
        raw = os.environ.get(var, '')
        values[key] = raw.lower() == 'true' if key in _OIDC_ENV_SWITCHES else raw
    return values


def _userinfo_subject_matches(id_token_claims, userinfo):
    """True when the userinfo subject agrees with the ID token (AUTH-11).

    The userinfo endpoint is a second source of claims, and the callback
    falls back to it for email, names, and groups. If it names a
    different subject than the ID token, its claims describe a different
    user than the one who authenticated, so the login must be refused.
    A missing userinfo subject is tolerated, for providers that omit
    it, and the ID token claims stand on their own.
    """
    userinfo_subject = userinfo.get('sub')
    if not userinfo_subject:
        return True
    return userinfo_subject == id_token_claims.get('sub')

def _provider_supports_pkce(issuer_url):
    """True when the provider discovery document advertises PKCE S256.

    PKCE is enabled per provider (#288): providers whose discovery
    document does not list S256 keep the plain authorization code flow,
    so an IdP without PKCE support is not broken. Any discovery failure
    also falls back to no PKCE, with a warning, rather than blocking
    sign-in entirely.
    """
    metadata_url = f"{issuer_url.rstrip('/')}/.well-known/openid-configuration"
    try:
        response = requests.get(metadata_url, timeout=5)
        response.raise_for_status()
        methods = response.json().get('code_challenge_methods_supported') or []
    except (requests.RequestException, ValueError, AttributeError) as e:
        logger.warning(
            f"[FACTORY OIDC_INIT] Could not read OIDC discovery document at "
            f"{metadata_url} ({e}); continuing without PKCE.")
        return False
    return 'S256' in methods

def init_oidc_client(current_app_instance, db_conn_func, db_release_func):
    """Function to initialize OIDC client based on settings"""
    from .extensions import oauth

    logger.info("[FACTORY OIDC_INIT] Attempting to initialize OIDC client...")
    conn = None
    oidc_db_settings = {}
    try:
        conn = db_conn_func()
        if conn:
            with conn.cursor() as cur:
                cur.execute("SELECT key, value FROM site_settings WHERE key LIKE 'oidc_%%'")
                for row in cur.fetchall():
                    oidc_db_settings[row[0]] = row[1]

                # Mask sensitive values for logging (inline, no external dependency)
                safe_settings = {k: ('***REDACTED***' if 'secret' in k.lower() or 'password' in k.lower() or 'token' in k.lower() else v)
                                for k, v in oidc_db_settings.items()}
                logger.info(f"[FACTORY OIDC_INIT] Fetched OIDC settings from DB: {safe_settings}")
        else:
            logger.error("[FACTORY OIDC_INIT] Database connection failed, cannot fetch OIDC settings from DB.")
    except Exception as e:
        logger.error(f"[FACTORY OIDC_INIT] Error fetching OIDC settings from DB: {e}. Proceeding without DB settings.")
    finally:
        if conn:
            db_release_func(conn)

    # Priority: Environment Variable > Database Setting > Hardcoded Default
    # Check Environment Variable first for OIDC enabled
    oidc_enabled_from_env = os.environ.get('OIDC_ENABLED')
    if oidc_enabled_from_env is not None:
        # If the environment variable is set (even to 'false'), it takes highest priority
        is_enabled = oidc_enabled_from_env.lower() == 'true'
    else:
        # If no environment variable, fall back to the database setting
        oidc_enabled_from_db = oidc_db_settings.get('oidc_enabled', 'false')  # Default to 'false' if not in DB
        is_enabled = oidc_enabled_from_db.lower() == 'true'

    current_app_instance.config['OIDC_ENABLED'] = is_enabled
    logger.info(f"[FACTORY OIDC_INIT] OIDC enabled status: {is_enabled}")

    if is_enabled:
        # Apply same precedence logic to all OIDC settings
        provider_name = os.environ.get('OIDC_PROVIDER_NAME', oidc_db_settings.get('oidc_provider_name', 'oidc'))
        client_id = os.environ.get('OIDC_CLIENT_ID', oidc_db_settings.get('oidc_client_id', ''))
        client_secret = os.environ.get('OIDC_CLIENT_SECRET', oidc_db_settings.get('oidc_client_secret', ''))
        if os.environ.get('OIDC_CLIENT_SECRET_FILE'):
            client_secret = open(os.environ.get('OIDC_CLIENT_SECRET_FILE'), 'r').read().strip()
        issuer_url = os.environ.get('OIDC_ISSUER_URL', oidc_db_settings.get('oidc_issuer_url', ''))
        scope = os.environ.get('OIDC_SCOPE', oidc_db_settings.get('oidc_scope', 'openid email profile'))

        current_app_instance.config['OIDC_PROVIDER_NAME'] = provider_name

        if client_id and client_secret and issuer_url:
            logger.info(f"[FACTORY OIDC_INIT] Registering OIDC client '{provider_name}' with Authlib.")

            pkce_enabled = _provider_supports_pkce(issuer_url)
            current_app_instance.config['OIDC_PKCE_ENABLED'] = pkce_enabled
            client_kwargs = {'scope': scope}
            if pkce_enabled:
                client_kwargs['code_challenge_method'] = 'S256'
            logger.info(
                f"[FACTORY OIDC_INIT] PKCE (S256) for provider '{provider_name}': "
                f"{'enabled' if pkce_enabled else 'not advertised by the provider, disabled'}.")

            oauth.register(
                name=provider_name,
                client_id=client_id,
                client_secret=client_secret,
                server_metadata_url=f"{issuer_url.rstrip('/')}/.well-known/openid-configuration",
                client_kwargs=client_kwargs,
                override=True
            )
            logger.info(f"[FACTORY OIDC_INIT] OIDC client '{provider_name}' registered successfully.")
        else:
            logger.warning("[FACTORY OIDC_INIT] OIDC is enabled, but critical parameters are missing. OIDC login will be unavailable.")
            current_app_instance.config['OIDC_ENABLED'] = False
    else:
        current_app_instance.config['OIDC_PROVIDER_NAME'] = None
        logger.info("[FACTORY OIDC_INIT] OIDC is disabled.")


@oidc_bp.route('/oidc/login') # Original path was /api/oidc/login
def oidc_login_route():
    if not current_app.config.get('OIDC_ENABLED'):
        logger.warning("[OIDC_HANDLER] OIDC login attempt while OIDC is disabled.")
        return jsonify({'message': 'OIDC (SSO) login is not enabled.'}), 403

    oidc_provider_name = current_app.config.get('OIDC_PROVIDER_NAME')
    if not oidc_provider_name:
        logger.error("[OIDC_HANDLER] OIDC is enabled but provider name not configured.")
        return jsonify({'message': 'OIDC provider not configured correctly.'}), 500

    # Prefer an explicitly configured public base URL so OIDC redirect_uri
    # cannot be influenced by spoofed Host/X-Forwarded-* headers (H-03).
    # Match oidc_callback_route's precedence (FRONTEND_URL then APP_BASE_URL)
    # and prefer a non-localhost URL over a Compose default like localhost:8005
    # so users who only override one variable don't hit redirect_uri_mismatch.
    from urllib.parse import urlparse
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
    configured_base = (non_local[0] if non_local else (candidates[0] if candidates else ''))
    if configured_base:
        callback_path = url_for('oidc.oidc_callback_route', _external=False)
        redirect_uri = f"{configured_base.rstrip('/')}{callback_path}"
    else:
        redirect_uri = url_for('oidc.oidc_callback_route', _external=True)

    # HTTPS check for production
    if os.environ.get('FLASK_ENV') == 'production' and not redirect_uri.startswith('https'):
        redirect_uri = redirect_uri.replace('http://', 'https://', 1)

    logger.info(f"[OIDC_HANDLER] /oidc/login redirect_uri: {redirect_uri}")
    return oauth.create_client(oidc_provider_name).authorize_redirect(redirect_uri)

@oidc_bp.route('/oidc/callback') # Original path was /api/oidc/callback
def oidc_callback_route():
    if not current_app.config.get('OIDC_ENABLED'):
        logger.warning("[OIDC_HANDLER] OIDC callback received while OIDC is disabled.")
        frontend_login_url = os.environ.get('FRONTEND_URL', current_app.config.get('APP_BASE_URL', 'http://localhost:8080')).rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=oidc_disabled")

    oidc_provider_name = current_app.config.get('OIDC_PROVIDER_NAME')
    if not oidc_provider_name:
        logger.error("[OIDC_HANDLER] OIDC provider name not configured for callback.")
        frontend_login_url = os.environ.get('FRONTEND_URL', current_app.config.get('APP_BASE_URL', 'http://localhost:8080')).rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=oidc_misconfigured")

    client = oauth.create_client(oidc_provider_name)
    try:
        token_data = client.authorize_access_token()
    except Exception as e:
        logger.error(f"[OIDC_HANDLER] OIDC callback error authorizing access token: {e}")
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=token_exchange_failed")

    if not token_data:
        logger.error("[OIDC_HANDLER] OIDC callback: Failed to retrieve access token.")
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=token_missing")

    token_id_claims = token_data.get('userinfo')
    if not token_id_claims:
        logger.error("[OIDC_HANDLER] OIDC callback: Failed to retrieve token userinfo.")
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=userinfo_missing")

    try:
        userinfo = client.userinfo(token=token_data)
    except Exception as e:
        logger.error(f"[OIDC_HANDLER] OIDC callback error fetching userinfo: {e}")
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=userinfo_fetch_failed")

    if not userinfo:
        logger.error("[OIDC_HANDLER] OIDC callback: Failed to retrieve userinfo.")
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=userinfo_missing")

    oidc_subject = token_id_claims.get('sub')
    oidc_issuer = token_id_claims.get('iss')

    if not oidc_subject:
        logger.error("[OIDC_HANDLER] OIDC callback: 'sub' (subject) missing in token userinfo.")
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=subject_missing")

    if not _userinfo_subject_matches(token_id_claims, userinfo):
        logger.error("[OIDC_HANDLER] OIDC callback: userinfo subject does not match the ID token subject; refusing login.")
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=subject_mismatch")
    if not userinfo.get('sub'):
        logger.warning("[OIDC_HANDLER] OIDC callback: userinfo response carries no subject; continuing on the ID token claims.")

    email = token_id_claims.get('email') or userinfo.get('email')

    first_name = token_id_claims.get('given_name') or userinfo.get('given_name', '')
    last_name = token_id_claims.get('family_name') or userinfo.get('family_name', '')

    if not first_name and not last_name:
        first_name = token_id_claims.get('name') or userinfo.get('name', '')

    raw_groups = token_id_claims.get('groups')
    if raw_groups is None:
        raw_groups = userinfo.get('groups')
    # Only treat groups as a collection of discrete group names — never run
    # `in` against a raw string, where `"admin" in "non-admin"` would be True.
    if isinstance(raw_groups, (list, tuple, set)):
        user_groups = [str(g) for g in raw_groups if isinstance(g, str)]
    else:
        user_groups = []

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            # Check for existing OIDC user (including inactive accounts so a
            # deactivated user is rejected cleanly instead of hitting the
            # new-user provisioning path and failing on the unique constraint).
            cur.execute("SELECT id, username, email, first_name, last_name, is_admin, is_owner, is_active FROM users WHERE oidc_sub = %s AND oidc_issuer = %s",
                        (oidc_subject, oidc_issuer))
            user_db_data = cur.fetchone()

            if user_db_data and not user_db_data[7]:
                logger.warning(f"[OIDC_HANDLER] Inactive OIDC user ID {user_db_data[0]} attempted login.")
                frontend_login_url = os.environ.get('FRONTEND_URL', current_app.config.get('APP_BASE_URL', 'http://localhost:8080')).rstrip('/') + "/login.html"
                return redirect(f"{frontend_login_url}?oidc_error=account_inactive")

            user_id = None
            is_new_user = False

            admin_oidc_group = os.environ.get('OIDC_ADMIN_GROUP')
            if not admin_oidc_group:
                cur.execute("SELECT value FROM site_settings WHERE key = 'oidc_admin_group'")
                result = cur.fetchone()
                if result:
                    admin_oidc_group = result[0]

            if user_db_data:
                user_id = user_db_data[0]
                logger.info(f"[OIDC_HANDLER] Existing OIDC user found with ID {user_id} for sub {oidc_subject}")

                # Update any changed user info
                if email and email != user_db_data[2]:
                    cur.execute('UPDATE users SET email = %s WHERE id = %s', (email, user_id))
                    logger.info(f"[OIDC_HANDLER] Updated email for OIDC user ID {user_id} to {email}")
                if first_name and first_name != user_db_data[3]:
                    cur.execute('UPDATE users SET first_name = %s WHERE id = %s', (first_name, user_id))
                    logger.info(f"[OIDC_HANDLER] Updated first name for OIDC user ID {user_id} to {first_name}")
                if last_name and last_name != user_db_data[4]:
                    cur.execute('UPDATE users SET last_name = %s WHERE id = %s', (last_name, user_id))
                    logger.info(f"[OIDC_HANDLER] Updated last name for OIDC user ID {user_id} to {last_name}")
                if admin_oidc_group:
                    is_admin = admin_oidc_group in user_groups or user_db_data[6]
                    if is_admin != user_db_data[5]:
                        cur.execute('UPDATE users SET is_admin = %s WHERE id = %s', (is_admin, user_id))
                        logger.info(f"[OIDC_HANDLER] Updated admin status for OIDC user ID {user_id} to {is_admin} based on group membership.")
            else:
                # Check if registration is enabled before creating new users
                cur.execute("""
                    SELECT EXISTS (
                        SELECT FROM information_schema.tables
                        WHERE table_name = 'site_settings'
                    )
                """)
                table_exists = cur.fetchone()[0]

                registration_enabled = True
                if table_exists:
                    # Get registration_enabled setting
                    cur.execute("SELECT value FROM site_settings WHERE key = 'registration_enabled'")
                    result = cur.fetchone()

                    if result:
                        registration_enabled = result[0].lower() == 'true'

                # Check if there are any users (first user can register regardless of setting)
                cur.execute('SELECT COUNT(*) FROM users')
                user_count = cur.fetchone()[0]

                # If registration is disabled and this is not the first user, deny SSO signup
                if not registration_enabled and user_count > 0:
                    logger.warning(f"[OIDC_HANDLER] New OIDC user registration denied - registrations are disabled. Subject: {oidc_subject}")
                    frontend_login_url = os.environ.get('FRONTEND_URL', current_app.config.get('APP_BASE_URL', 'http://localhost:8080')).rstrip('/') + "/login.html"
                    return redirect(f"{frontend_login_url}?oidc_error=registration_disabled")

                # New user provisioning
                is_new_user = True
                if not email:
                    logger.error("[OIDC_HANDLER] 'email' missing in userinfo for new OIDC user.")
                    frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
                    return redirect(f"{frontend_login_url}?oidc_error=email_missing_for_new_user")

                # Check for email conflict with local account
                cur.execute("SELECT id FROM users WHERE LOWER(email) = LOWER(%s) AND (oidc_sub IS NULL OR oidc_issuer IS NULL)", (email,))
                if cur.fetchone():
                    logger.warning(f"[OIDC_HANDLER] Email {email} already exists for a local account. OIDC user cannot be created.")
                    frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
                    return redirect(f"{frontend_login_url}?oidc_error=email_conflict_local_account")

                username = token_id_claims.get('preferred_username') or userinfo.get('preferred_username') or \
                            token_id_claims.get('name') or userinfo.get('name') or \
                            email.split('@')[0]
                # Ensure username uniqueness
                cur.execute("SELECT id FROM users WHERE username = %s", (username,))
                if cur.fetchone():
                    username = f"{username}_{str(uuid.uuid4())[:4]}" # Short random suffix

                # AUTH-07: serialize here, before the count that decides
                # owner and admin. Two concurrent first OIDC logins used
                # to both see zero users and both become owners.
                acquire_first_user_lock(cur)
                cur.execute('SELECT COUNT(*) FROM users')
                user_count = cur.fetchone()[0]

                # Re-check registration gate under the lock so a concurrent
                # second signup cannot slip past registration_enabled=false.
                if table_exists:
                    cur.execute("SELECT value FROM site_settings WHERE key = 'registration_enabled'")
                    result = cur.fetchone()
                    if result:
                        registration_enabled = result[0].lower() == 'true'
                if not registration_enabled and user_count > 0:
                    logger.warning(f"[OIDC_HANDLER] New OIDC user registration denied after lock - registrations are disabled. Subject: {oidc_subject}")
                    conn.rollback()
                    frontend_login_url = os.environ.get('FRONTEND_URL', current_app.config.get('APP_BASE_URL', 'http://localhost:8080')).rstrip('/') + "/login.html"
                    return redirect(f"{frontend_login_url}?oidc_error=registration_disabled")

                if admin_oidc_group:
                    is_admin = admin_oidc_group in user_groups
                    if is_admin:
                        logger.info(f"[OIDC_HANDLER] New OIDC user {username} granted admin via OIDC group '{admin_oidc_group}'.")
                else:
                    # Determine admin status: first user OR email matches configured admin email
                    is_first_user_admin = (user_count == 0)

                    admin_email_from_env = current_app.config.get('ADMIN_EMAIL', '').lower()
                    oidc_user_email_lower = email.lower() if email else ''

                    is_email_match_admin = False
                    if admin_email_from_env and oidc_user_email_lower == admin_email_from_env:
                        is_email_match_admin = True
                        logger.info(f"[OIDC_HANDLER] New OIDC user email {oidc_user_email_lower} matches ADMIN_EMAIL {admin_email_from_env}.")

                    is_admin = is_first_user_admin or is_email_match_admin

                    if is_admin and not is_first_user_admin:
                        logger.info(f"[OIDC_HANDLER] Granting admin rights to new OIDC user {oidc_user_email_lower} based on email match.")
                    elif is_first_user_admin:
                        logger.info(f"[OIDC_HANDLER] Granting admin rights to new OIDC user {oidc_user_email_lower} as they are the first user.")

                is_owner = user_count == 0
                is_admin = is_admin or is_owner

                # Insert new OIDC user
                cur.execute(
                    """INSERT INTO users (username, email, first_name, last_name, is_admin, is_owner, oidc_sub, oidc_issuer, is_active)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id""",
                    (username, email, first_name, last_name, is_admin, is_owner, oidc_subject, oidc_issuer)
                )
                user_id = cur.fetchone()[0]
                logger.info(f"[OIDC_HANDLER] New OIDC user created with ID {user_id} for sub {oidc_subject}")

                # Initialize default preferences (local registration does the
                # same; without this row various preference lookups return
                # nothing for OIDC-provisioned users)
                cur.execute(
                    """INSERT INTO user_preferences (user_id)
                       VALUES (%s) ON CONFLICT (user_id) DO NOTHING""",
                    (user_id,),
                )

            if user_id:
                # AUTH-03: never put the JWT in the redirect URL (it
                # would persist in browser history). Store a short-lived
                # single-use code and let the frontend exchange it for
                # the token over POST. Only the hash is stored, and the
                # JWT plus its session row are minted at exchange time.
                login_code = secrets.token_urlsafe(32)
                code_hash = hashlib.sha256(login_code.encode()).hexdigest()
                code_expires_at = datetime.now(UTC) + timedelta(seconds=60)
                cur.execute(
                    'INSERT INTO oidc_login_codes (code_hash, user_id, is_new_user, expires_at) VALUES (%s, %s, %s, %s)',
                    (code_hash, user_id, is_new_user, code_expires_at)
                )

                # Update last login timestamp
                cur.execute('UPDATE users SET last_login = %s WHERE id = %s', (datetime.now(UTC), user_id))
                conn.commit()

                frontend_url = os.environ.get('FRONTEND_URL', current_app.config.get('APP_BASE_URL', 'http://localhost:8080')).rstrip('/')
                redirect_target = f"{frontend_url}/auth-redirect.html?code={login_code}"
                if is_new_user:
                    redirect_target += "&new_user=true"

                # Log the destination page only: the code is single-use,
                # but it must not land in the logs either.
                logger.info("[OIDC_HANDLER] /oidc/callback redirecting to frontend auth-redirect")
                return redirect(redirect_target)
            else:
                logger.error("[OIDC_HANDLER] /oidc/callback User ID not established after DB ops.")
                frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
                return redirect(f"{frontend_login_url}?oidc_error=user_processing_failed")

    except Exception as e: # Catch more specific psycopg2.Error if preferred
        logger.error(f"[OIDC_HANDLER] OIDC callback: Database or general error: {e}", exc_info=True)
        if conn: conn.rollback()
        frontend_login_url = os.environ.get('FRONTEND_URL', 'http://localhost:8080').rstrip('/') + "/login.html"
        return redirect(f"{frontend_login_url}?oidc_error=internal_error")
    finally:
        if conn: release_db_connection(conn)

@oidc_bp.route('/auth/oidc-status', methods=['GET']) # Path relative to blueprint's url_prefix
def get_oidc_status_route():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            # Get OIDC settings including the new oidc_only_mode
            cur.execute("SELECT key, value FROM site_settings WHERE key IN ('oidc_enabled', 'oidc_only_mode', 'oidc_skip_login_screen', 'oidc_provider_name')")
            settings = {row[0]: row[1] for row in cur.fetchall()}

            # Apply same precedence logic as init_oidc_client()
            # Priority: Environment Variable > Database Setting > Hardcoded Default

            # Check OIDC enabled status with correct precedence
            oidc_enabled_from_env = os.environ.get('OIDC_ENABLED')
            if oidc_enabled_from_env is not None:
                oidc_is_enabled = oidc_enabled_from_env.lower() == 'true'
            else:
                oidc_is_enabled = settings.get('oidc_enabled', 'false').lower() == 'true'

            # Check OIDC only mode with correct precedence
            oidc_only_mode_from_env = os.environ.get('OIDC_ONLY_MODE')
            if oidc_only_mode_from_env is not None:
                oidc_only_mode = oidc_only_mode_from_env.lower() == 'true'
            else:
                oidc_only_mode = settings.get('oidc_only_mode', 'false').lower() == 'true'

            # Check skip-login-screen (issue #186) with correct precedence
            oidc_skip_from_env = os.environ.get('OIDC_SKIP_LOGIN_SCREEN')
            if oidc_skip_from_env is not None:
                oidc_skip_login_screen = oidc_skip_from_env.lower() == 'true'
            else:
                oidc_skip_login_screen = settings.get('oidc_skip_login_screen', 'false').lower() == 'true'

            # Check provider name with correct precedence
            oidc_provider_name_from_env = os.environ.get('OIDC_PROVIDER_NAME')
            if oidc_provider_name_from_env is not None:
                oidc_provider_name = oidc_provider_name_from_env.capitalize()
            else:
                raw_name = settings.get('oidc_provider_name', 'SSO Provider')
                oidc_provider_name = raw_name.capitalize() if raw_name else 'SSO Provider'

            return jsonify({
                "oidc_enabled": oidc_is_enabled,
                "oidc_only_mode": oidc_only_mode,
                "oidc_skip_login_screen": oidc_skip_login_screen,
                "oidc_provider_display_name": oidc_provider_name
            }), 200
    except Exception as e:
        logger.error(f"[OIDC_HANDLER] Error fetching OIDC status: {e}")
        # On error, check environment variables as fallback
        oidc_enabled_from_env = os.environ.get('OIDC_ENABLED')
        oidc_only_mode_from_env = os.environ.get('OIDC_ONLY_MODE')
        oidc_skip_from_env = os.environ.get('OIDC_SKIP_LOGIN_SCREEN')
        oidc_provider_name_from_env = os.environ.get('OIDC_PROVIDER_NAME')

        return jsonify({
            "oidc_enabled": oidc_enabled_from_env.lower() == 'true' if oidc_enabled_from_env else False,
            "oidc_only_mode": oidc_only_mode_from_env.lower() == 'true' if oidc_only_mode_from_env else False,
            "oidc_skip_login_screen": oidc_skip_from_env.lower() == 'true' if oidc_skip_from_env else False,
            "oidc_provider_display_name": oidc_provider_name_from_env.capitalize() if oidc_provider_name_from_env else "SSO Provider"
        }), 200
    finally:
        if conn:
            release_db_connection(conn)
