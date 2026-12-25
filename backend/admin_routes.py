from datetime import date, datetime
from functools import wraps
import logging
import os
import re
import time
import urllib.parse

from flask import Blueprint, current_app, jsonify, request
import psycopg2.errors
from psycopg2.extras import execute_values

from . import notifications
from .apprise_handler import APPRISE_AVAILABLE, apprise_handler
from .audit_logger import create_audit_log, create_audit_logs_batch
from .auth_routes import delete_user_and_data
from .auth_utils import admin_required
from .db_handler import (
    db_cursor,
    find_primary_admin_user_id,
    get_db_connection,
    get_site_setting,
    invalidate_site_settings_cache,
    release_db_connection,
)
from .oidc_handler import oidc_env_overrides, oidc_env_values
from .utils import validate_admin_http_url, validate_apprise_url_safe

admin_bp = Blueprint('admin_bp', __name__)
logger = logging.getLogger(__name__)

SITE_SETTING_KEYS = frozenset({
    'registration_enabled',
    'email_base_url',
    'global_view_enabled',
    'global_view_admin_only',
    'oidc_enabled',
    'oidc_only_mode',
    'oidc_skip_login_screen',
    'oidc_provider_name',
    'oidc_client_id',
    'oidc_client_secret',
    'oidc_issuer_url',
    'oidc_scope',
    'oidc_admin_group',
    'apprise_enabled',
    'apprise_urls',
    'apprise_expiration_days',
    'apprise_notification_time',
    'apprise_notification_mode',
    'apprise_warranty_scope',
    'apprise_title_prefix',
    'paperless_enabled',
    'paperless_url',
    'paperless_api_token',
    'paperless_strict_ownership',
})

_SENSITIVE_SETTING_KEYS = frozenset({'apprise_urls'})
_SECRET_SETTINGS = frozenset({'oidc_client_secret', 'paperless_api_token'})
_INTERNAL_SETTING_KEYS = frozenset({'oidc_config_version', 'apprise_config_version'})
_HTTP_URL_SETTING_LABELS = {
    'paperless_url': 'Paperless URL',
    'email_base_url': 'Email base URL',
    'oidc_issuer_url': 'OIDC issuer URL',
}
BOOLEAN_SITE_SETTING_KEYS = frozenset({
    'registration_enabled', 'oidc_enabled', 'oidc_only_mode', 'oidc_skip_login_screen',
    'apprise_enabled', 'global_view_enabled', 'global_view_admin_only',
    'paperless_enabled', 'paperless_strict_ownership',
})

_CREATE_SITE_SETTINGS_SQL = """
    CREATE TABLE IF NOT EXISTS site_settings (
        key VARCHAR(255) PRIMARY KEY,
        value TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
"""
_UPSERT_SITE_SETTINGS_SQL = """
    INSERT INTO site_settings (key, value, updated_at)
    VALUES %s
    ON CONFLICT (key)
    DO UPDATE SET value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
"""


def _setting_value_for_audit(key, value):
    """Mask sensitive setting values before writing them to the audit log."""
    key_lower = str(key).lower()
    if key in _SENSITIVE_SETTING_KEYS or any(w in key_lower for w in ('secret', 'token', 'password')):
        return '********'
    return value


def _query_with_owner_fallback(cur, conn, sql_with_owner, sql_fallback, params=(), *, fetch_all=False):
    """Run a user query that selects is_owner, falling back cleanly if the column is absent."""
    try:
        cur.execute(sql_with_owner, params)
        return (cur.fetchall() if fetch_all else cur.fetchone()), True
    except Exception as e:
        logger.warning(f"Failed to query with is_owner column, falling back: {e}")
        conn.rollback()
        cur.execute(sql_fallback, params)
        return (cur.fetchall() if fetch_all else cur.fetchone()), False


def _require_apprise(unavailable_body):
    """Return 503 when Apprise is unavailable (reads module globals dynamically for monkeypatching)."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not APPRISE_AVAILABLE or apprise_handler is None:
                return jsonify(unavailable_body), 503
            return f(*args, **kwargs)
        return wrapper
    return decorator


# ============================
# User Management Routes
# ============================

@admin_bp.route('/users', methods=['GET'])
@admin_required
def get_all_users():
    """Get all users (admin only)."""
    try:
        with db_cursor() as (cur, conn):
            rows, has_owner = _query_with_owner_fallback(
                cur, conn,
                'SELECT id, username, email, first_name, last_name, is_active, is_admin, is_owner, '
                'created_at, last_login, oidc_sub FROM users ORDER BY created_at DESC',
                'SELECT id, username, email, first_name, last_name, is_active, is_admin, '
                'created_at, last_login FROM users ORDER BY created_at DESC',
                fetch_all=True,
            )
            columns = [desc[0] for desc in cur.description]
            users_list = []
            for row in rows:
                user_dict = dict(zip(columns, row))
                user_dict['auth_provider'] = 'oidc' if user_dict.pop('oidc_sub', None) else 'local'
                if not has_owner:
                    user_dict['is_owner'] = False
                for key, value in user_dict.items():
                    if isinstance(value, (datetime, date)):
                        user_dict[key] = value.isoformat() if value else None
                users_list.append(user_dict)
            return jsonify(users_list), 200
    except Exception as e:
        logger.error(f"Error retrieving users: {e}")
        return jsonify({"message": "Failed to retrieve users"}), 500


@admin_bp.route('/users/<int:user_id>', methods=['PUT'])
@admin_required
def update_user(user_id):
    """Update user details (admin only)."""
    try:
        if user_id == request.user['id']:
            return jsonify({"message": "Cannot modify your own admin status"}), 403
        data = request.get_json()

        with db_cursor() as (cur, conn):
            user, has_owner = _query_with_owner_fallback(
                cur, conn,
                'SELECT id, is_owner FROM users WHERE id = %s',
                'SELECT id FROM users WHERE id = %s',
                (user_id,),
            )
            if not user:
                return jsonify({"message": "User not found"}), 404
            is_owner = bool(user[1]) if has_owner else False

            for flag in ('is_admin', 'is_active'):
                if flag in data and not isinstance(data[flag], bool):
                    return jsonify({"message": f"{flag} must be a boolean"}), 400

            if is_owner:
                if 'is_admin' in data and not data['is_admin']:
                    return jsonify({"message": "The application owner cannot be demoted from admin status."}), 403
                if 'is_active' in data and not data['is_active']:
                    return jsonify({"message": "The application owner's account cannot be deactivated."}), 403
                if not request.user.get('is_owner'):
                    return jsonify({"message": "The application owner's account cannot be modified by another administrator."}), 403

            new_email = None
            if 'email' in data:
                raw_email = data.get('email')
                if (
                    not isinstance(raw_email, str)
                    or len(raw_email.strip()) > 255
                    or not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', raw_email.strip())
                ):
                    return jsonify({"message": "Invalid email address"}), 400
                new_email = raw_email.strip()
                cur.execute('SELECT id FROM users WHERE LOWER(email) = LOWER(%s) AND id != %s', (new_email, user_id))
                if cur.fetchone():
                    return jsonify({"message": "Email address is already in use by another account"}), 400

            updates, params, details_list = [], [], []
            for flag, label in (('is_admin', 'admin status'), ('is_active', 'active status')):
                if flag in data:
                    updates.append(f'{flag} = %s')
                    params.append(bool(data[flag]))
                    details_list.append(f"{label} to {data[flag]}")
            if new_email is not None:
                updates.append('email = %s')
                params.append(new_email)
                details_list.append("email address")

            if not updates:
                return jsonify({"message": "No fields to update"}), 400

            cur.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = %s", (*params, user_id))
            conn.commit()

            if details_list:
                create_audit_log(
                    'UPDATE_USER', target_type='User', target_id=user_id,
                    details='Updated user: set ' + ', '.join(details_list),
                )
            return jsonify({"message": "User updated successfully"}), 200
    except Exception as e:
        logger.error(f"Error updating user: {e}")
        return jsonify({"message": "Failed to update user"}), 500


@admin_bp.route('/users/<int:user_id>', methods=['DELETE'])
@admin_required
def delete_user(user_id):
    """Delete a user (admin only)."""
    try:
        if user_id == request.user['id']:
            return jsonify({"message": "Cannot delete your own account through admin API"}), 403

        with db_cursor() as (cur, conn):
            user, has_owner = _query_with_owner_fallback(
                cur, conn,
                'SELECT id, username, is_owner FROM users WHERE id = %s',
                'SELECT id, username FROM users WHERE id = %s',
                (user_id,),
            )
            if not user:
                return jsonify({"message": "User not found"}), 404
            if has_owner and user[2]:
                return jsonify({"message": "The application owner cannot be deleted."}), 403

            delete_user_and_data(cur, conn, user_id)
            create_audit_log(
                'DELETE_USER', target_type='User', target_id=user_id,
                details=f"Deleted user {user[1]} (ID: {user_id})", cur=cur,
            )
            conn.commit()
            return jsonify({"message": "User deleted successfully"}), 200
    except Exception as e:
        logger.error(f"Error deleting user: {e}")
        return jsonify({"message": "Failed to delete user"}), 500


@admin_bp.route('/transfer-ownership', methods=['POST'])
@admin_required
def transfer_ownership():
    """Transfer application ownership to another active admin user (owner only)."""
    if not request.user.get('is_owner'):
        return jsonify({"message": "Ownership transfer feature is not available. Please run the database migration first."}), 403

    data = request.get_json()
    new_owner_id = data.get('new_owner_id')
    current_owner_id = request.user['id']
    if not new_owner_id:
        return jsonify({"message": "New owner ID is required."}), 400
    if int(new_owner_id) == current_owner_id:
        return jsonify({"message": "Cannot transfer ownership to yourself."}), 400

    try:
        with db_cursor() as (cur, conn):
            cur.execute("SELECT id, is_admin, is_active FROM users WHERE id = %s", (new_owner_id,))
            new_owner = cur.fetchone()
            if not new_owner:
                return jsonify({"message": "The selected user does not exist."}), 404
            if not new_owner[1]:
                return jsonify({"message": "Ownership can only be transferred to another admin user."}), 400
            if not new_owner[2]:
                return jsonify({"message": "Cannot transfer ownership to an inactive user."}), 400

            try:
                cur.execute("UPDATE users SET is_owner = FALSE WHERE id = %s", (current_owner_id,))
                cur.execute("UPDATE users SET is_owner = TRUE, is_admin = TRUE WHERE id = %s", (new_owner_id,))
            except Exception as e:
                logger.error(f"Error updating ownership in database: {e}")
                conn.rollback()
                return jsonify({"message": "Ownership transfer feature is not available. Please run the database migration first."}), 500

            conn.commit()
            create_audit_log(
                'TRANSFER_OWNERSHIP', target_type='User', target_id=new_owner_id,
                details=f'Ownership transferred from user {current_owner_id} to user {new_owner_id}',
            )
            return jsonify({"message": "Ownership transferred successfully."}), 200
    except Exception as e:
        logger.error(f"Error during ownership transfer: {e}")
        return jsonify({"message": "An error occurred during ownership transfer. The operation has been rolled back."}), 500


@admin_bp.route('/fix-owner-role', methods=['POST'])
@admin_required
def fix_owner_role():
    """Manually trigger the startup owner-role repair check."""
    try:
        from . import ensure_owner_exists
        ensure_owner_exists()
        return jsonify({'success': True, 'message': 'Owner role fix attempted. Check logs for results.'}), 200
    except Exception as e:
        logger.error(f"Error in fix_owner_role endpoint: {e}")
        return jsonify({'success': False, 'message': 'Failed to fix the owner role. Check the server logs for details.'}), 500


# ============================
# Site Settings Routes
# ============================

@admin_bp.route('/settings', methods=['GET'])
@admin_required
def get_site_settings():
    """Get site settings (admin only)."""
    try:
        with db_cursor() as (cur, conn):
            cur.execute("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'site_settings')")
            if not cur.fetchone()[0]:
                cur.execute(_CREATE_SITE_SETTINGS_SQL)
                conn.commit()

            cur.execute('SELECT key, value FROM site_settings')
            raw_settings = dict(cur.fetchall())

            defaults = {
                'registration_enabled': 'true',
                'email_base_url': (os.environ.get('APP_BASE_URL') or '').strip() or 'http://localhost:8080',
                'global_view_enabled': 'false',
                'global_view_admin_only': 'true',
                'oidc_enabled': 'false',
                'oidc_only_mode': 'false',
                'oidc_skip_login_screen': 'false',
                'oidc_provider_name': 'oidc',
                'oidc_client_id': '',
                'oidc_issuer_url': '',
                'oidc_scope': 'openid email profile',
                'oidc_admin_group': '',
                'apprise_enabled': 'false',
                'apprise_urls': '',
                'apprise_expiration_days': '7,30',
                'apprise_notification_time': '09:00',
                'apprise_title_prefix': '[Warracker]',
                'paperless_enabled': 'false',
                'paperless_url': '',
                'paperless_strict_ownership': 'true',
            }

            settings_to_return = {}
            for key, value in raw_settings.items():
                if key in _SECRET_SETTINGS or key in _INTERNAL_SETTING_KEYS:
                    continue
                settings_to_return[key] = (
                    ('true' if str(value).lower() == 'true' else 'false')
                    if key in BOOLEAN_SITE_SETTING_KEYS else value
                )

            missing_rows = []
            for key, default_value in defaults.items():
                if key not in settings_to_return:
                    settings_to_return[key] = default_value
                    missing_rows.append((key, default_value))
            if missing_rows:
                execute_values(
                    cur,
                    'INSERT INTO site_settings (key, value) VALUES %s ON CONFLICT (key) DO NOTHING',
                    missing_rows,
                )
                conn.commit()
                invalidate_site_settings_cache([k for k, _ in missing_rows])

            settings_to_return['oidc_client_secret_set'] = bool(raw_settings.get('oidc_client_secret'))
            settings_to_return['paperless_api_token_set'] = bool(raw_settings.get('paperless_api_token'))
            env_overrides = oidc_env_overrides()
            settings_to_return['oidc_env_overrides'] = env_overrides
            settings_to_return['oidc_env_values'] = oidc_env_values(env_overrides)
            return jsonify(settings_to_return), 200
    except Exception as e:
        logger.error(f"Error retrieving site settings: {e}")
        return jsonify({"message": "Failed to retrieve site settings"}), 500


def _upsert_site_settings(cur, conn, rows_to_upsert):
    for attempt in (1, 2):
        try:
            execute_values(cur, _UPSERT_SITE_SETTINGS_SQL, rows_to_upsert, template="(%s, %s, CURRENT_TIMESTAMP)")
            return
        except psycopg2.errors.UndefinedTable:
            if attempt == 2:
                raise
            conn.rollback()
            cur.execute(_CREATE_SITE_SETTINGS_SQL)


@admin_bp.route('/settings', methods=['PUT'])
@admin_required
def update_site_settings():
    """Update site settings (admin only)."""
    try:
        data = request.get_json()
        env_overrides = oidc_env_overrides()
        rows_to_upsert, updated_keys, ignored_keys = [], [], []
        oidc_updates = {}
        apprise_updated = False

        for key, value in data.items():
            if key not in SITE_SETTING_KEYS or key in env_overrides:
                ignored_keys.append(key)
                continue
            if key in BOOLEAN_SITE_SETTING_KEYS:
                value = 'true' if str(value).lower() == 'true' else 'false'
            if key in _SECRET_SETTINGS and not value:
                continue
            if key in _HTTP_URL_SETTING_LABELS:
                try:
                    value = validate_admin_http_url(value, _HTTP_URL_SETTING_LABELS[key], allow_empty=True)
                except ValueError as url_err:
                    return jsonify({"message": str(url_err)}), 400
            if key == 'apprise_urls' and value:
                for raw_url in str(value).split(','):
                    raw_url = raw_url.strip()
                    if not raw_url:
                        continue
                    try:
                        validate_apprise_url_safe(raw_url)
                    except ValueError as url_err:
                        return jsonify({"message": str(url_err)}), 400
            str_val = str(value)
            rows_to_upsert.append((key, str_val))
            updated_keys.append(key)
            if key.startswith('oidc_'):
                oidc_updates[key] = str_val
            if key.startswith('apprise_'):
                apprise_updated = True

        oidc_values_changed = False
        keys_to_invalidate = list(updated_keys)
        with db_cursor() as (cur, conn):
            if oidc_updates:
                try:
                    cur.execute(
                        "SELECT key, value FROM site_settings WHERE key = ANY(%s)",
                        (list(oidc_updates.keys()),),
                    )
                    prev = dict(cur.fetchall())
                    oidc_values_changed = any(prev.get(k) != v for k, v in oidc_updates.items())
                except psycopg2.errors.UndefinedTable:
                    conn.rollback()
                    cur.execute(_CREATE_SITE_SETTINGS_SQL)
                    oidc_values_changed = True

            if oidc_values_changed:
                rows_to_upsert.append(('oidc_config_version', str(time.time_ns())))
                keys_to_invalidate.append('oidc_config_version')
            if apprise_updated:
                rows_to_upsert.append(('apprise_config_version', str(time.time_ns())))
                keys_to_invalidate.append('apprise_config_version')

            if rows_to_upsert:
                _upsert_site_settings(cur, conn, rows_to_upsert)

            if updated_keys:
                audit_entries = [
                    ('UPDATE_SETTING', 'SiteSetting', key, f'Set {key} to {_setting_value_for_audit(key, data[key])}')
                    for key in updated_keys
                ]
                create_audit_logs_batch(audit_entries, cur=cur)

            conn.commit()
            invalidate_site_settings_cache(keys_to_invalidate)

        # DB connection is released before any outbound OIDC discovery I/O.
        response_message = "Settings updated successfully."
        if oidc_updates:
            if oidc_values_changed:
                try:
                    from .oidc_handler import init_oidc_client
                    with current_app.app_context():
                        init_oidc_client(current_app, get_db_connection, release_db_connection)
                    response_message = "Settings updated successfully. OIDC configuration has been re-applied."
                except Exception as err:
                    logger.error(f"Error re-initializing OIDC client: {err}")
                    response_message = (
                        "Settings updated, but OIDC re-configuration failed. "
                        "A manual restart might be needed for OIDC changes to take effect."
                    )
            else:
                response_message = "Settings updated successfully. OIDC configuration has been re-applied."

        body = {"message": response_message}
        if ignored_keys:
            body["ignored_keys"] = ignored_keys
        return jsonify(body), 200
    except Exception as e:
        logger.error(f"Error updating site settings: {e}")
        return jsonify({"message": "Failed to update site settings"}), 500


# ============================
# Audit Trail & Scheduler Routes
# ============================

@admin_bp.route('/audit-trail', methods=['GET'])
@admin_required
def get_audit_trail():
    """Fetch audit trail records for administrators."""
    limit = request.args.get('limit', 100, type=int)
    limit = min(limit if (limit and limit >= 1) else 100, 1000)
    try:
        with db_cursor(autocommit=True) as (cur, _):
            cur.execute(
                "SELECT id, timestamp, username, action, target_type, target_id, details, ip_address "
                "FROM audit_log ORDER BY timestamp DESC LIMIT %s",
                (limit,),
            )
            columns = [desc[0] for desc in cur.description]
            return jsonify([dict(zip(columns, row)) for row in cur.fetchall()])
    except Exception as e:
        logger.error(f'Error fetching audit trail: {e}')
        return jsonify({'error': 'Failed to fetch audit trail'}), 500


@admin_bp.route('/send-notifications', methods=['POST'])
@admin_required
def trigger_notifications():
    """Manually trigger warranty expiration notifications."""
    try:
        result, status_code = notifications.trigger_notifications_manually(get_db_connection, release_db_connection)
        return jsonify(result), status_code
    except Exception as e:
        logger.error(f"Error triggering notifications: {e}")
        return jsonify({'message': 'Failed to trigger notifications', 'error': 'Internal server error'}), 500


@admin_bp.route('/scheduler-status', methods=['GET'])
@admin_required
def get_scheduler_status():
    """Check scheduler status and configuration."""
    try:
        return jsonify(notifications.get_scheduler_status()), 200
    except Exception as e:
        logger.error(f"Error getting scheduler status: {e}")
        return jsonify({'error': 'Failed to get scheduler status'}), 500


# ============================
# Apprise Admin Routes
# ============================

def _apprise_destination_summary(urls):
    """Summarize per-request Apprise URLs by scheme and count without logging secrets."""
    if not urls:
        return 'configured URLs'
    if isinstance(urls, str):
        urls = [urls]
    schemes = []
    for url in urls:
        try:
            schemes.append(urllib.parse.urlparse(str(url)).scheme or '?')
        except Exception:
            schemes.append('?')
    noun = 'URL' if len(schemes) == 1 else 'URLs'
    return f"{len(schemes)} per-request {noun} (schemes: {', '.join(schemes)})"


@admin_bp.route('/apprise/test', methods=['POST'])
@admin_required
@_require_apprise({'success': False, 'message': 'Apprise notifications are not available'})
def test_apprise_notification():
    """Send a test Apprise notification."""
    try:
        data = request.get_json()
        test_url = data.get('test_url') if data else None
        if test_url:
            try:
                validate_apprise_url_safe(test_url)
            except ValueError as url_err:
                return jsonify({'success': False, 'message': str(url_err)}), 400
        success = apprise_handler.send_test_notification(test_url)
        create_audit_log(
            'APPRISE_TEST', target_type='Apprise', target_id='test-notification',
            details=f"Test notification via {_apprise_destination_summary(test_url)}: {'sent' if success else 'failed'}",
        )
        if success:
            return jsonify({'success': True, 'message': 'Test notification sent successfully'}), 200
        return jsonify({'success': False, 'message': 'Failed to send test notification'}), 400
    except Exception as e:
        logger.error(f"Error sending test Apprise notification: {e}")
        create_audit_log('APPRISE_TEST', target_type='Apprise', target_id='test-notification', details='Test notification attempt errored')
        return jsonify({'success': False, 'message': 'Failed to send test notification'}), 500


@admin_bp.route('/apprise/validate-url', methods=['POST'])
@admin_required
@_require_apprise({'valid': False, 'message': 'Apprise notifications are not available'})
def validate_apprise_url():
    """Validate an Apprise notification URL."""
    try:
        url = request.get_json().get('url')
        if not url:
            return jsonify({'valid': False, 'message': 'URL is required'}), 400
        is_valid = apprise_handler.validate_url(url)
        return jsonify({'valid': is_valid, 'message': 'URL is valid' if is_valid else 'URL is invalid or unsupported'}), 200
    except Exception as e:
        logger.error(f"Error validating Apprise URL: {e}")
        return jsonify({'valid': False, 'message': 'Failed to validate URL'}), 500


@admin_bp.route('/apprise/supported-services', methods=['GET'])
@admin_required
@_require_apprise({'services': [], 'message': 'Apprise notifications are not available'})
def get_supported_apprise_services():
    """Get list of supported Apprise services."""
    try:
        return jsonify({'services': apprise_handler.get_supported_services()}), 200
    except Exception as e:
        logger.error(f"Error getting supported Apprise services: {e}")
        return jsonify({'services': [], 'message': 'Failed to retrieve supported services'}), 500


@admin_bp.route('/apprise/send-expiration', methods=['POST'])
@admin_required
@_require_apprise({'success': False, 'message': 'Apprise notifications are not available'})
def trigger_apprise_expiration_notifications():
    """Manually trigger Apprise expiration notifications with warranty scope filtering."""
    try:
        warranty_scope = get_site_setting('apprise_warranty_scope', 'all') or 'all'
        eligible_user_ids = None
        if warranty_scope == 'admin':
            # Fail closed: never broadcast all users' warranties if admin lookup fails.
            eligible_user_ids = []
            try:
                with db_cursor(autocommit=True) as (cur, _):
                    admin_user_id = find_primary_admin_user_id(cur)
                if admin_user_id:
                    eligible_user_ids = [admin_user_id]
                else:
                    logger.warning("apprise_warranty_scope='admin' but no primary admin user found; failing closed.")
            except Exception as e:
                logger.error(f"Error finding admin user ID for warranty scope filtering; failing closed: {e}")

        results = apprise_handler.send_expiration_notifications(eligible_user_ids=eligible_user_ids)
        return jsonify({
            'success': True,
            'message': f'Notifications processed: {results["sent"]} sent, {results["errors"]} errors',
            'results': results,
            'warranty_scope': warranty_scope,
        }), 200
    except Exception as e:
        logger.error(f"Error triggering Apprise expiration notifications: {e}")
        return jsonify({'success': False, 'message': 'Failed to trigger Apprise expiration notifications'}), 500


@admin_bp.route('/apprise/reload-config', methods=['POST'])
@admin_required
@_require_apprise({'success': False, 'message': 'Apprise notifications are not available'})
def reload_apprise_configuration():
    """Reload Apprise configuration from database and environment across workers."""
    try:
        try:
            with db_cursor() as (cur, conn):
                _upsert_site_settings(cur, conn, [('apprise_config_version', str(time.time_ns()))])
                conn.commit()
            invalidate_site_settings_cache(['apprise_config_version'])
        except Exception as ver_err:
            logger.warning(f"Could not bump apprise_config_version on reload: {ver_err}")
        apprise_handler.reload_configuration()
        return jsonify({
            'success': True,
            'message': 'Apprise configuration reloaded successfully',
            'enabled': apprise_handler.enabled,
            'urls_configured': len(apprise_handler.notification_urls),
        }), 200
    except Exception as e:
        logger.error(f"Error reloading Apprise configuration: {e}")
        return jsonify({'success': False, 'message': 'Failed to reload Apprise configuration'}), 500


@admin_bp.route('/apprise/send-custom', methods=['POST'])
@admin_required
@_require_apprise({'success': False, 'message': 'Apprise notifications are not available'})
def send_custom_apprise_notification():
    """Send a custom Apprise notification."""
    try:
        data = request.get_json()
        title, message, urls = data.get('title'), data.get('message'), data.get('urls')
        if not title or not message:
            return jsonify({'success': False, 'message': 'Title and message are required'}), 400
        if urls:
            url_list = [urls] if isinstance(urls, str) else urls
            for raw_url in url_list:
                try:
                    validate_apprise_url_safe(raw_url)
                except ValueError as url_err:
                    return jsonify({'success': False, 'message': str(url_err)}), 400

        success = apprise_handler.send_custom_notification(title, message, urls)
        create_audit_log(
            'APPRISE_SEND_CUSTOM', target_type='Apprise', target_id='custom-notification',
            details=f"Custom notification via {_apprise_destination_summary(urls)}: {'sent' if success else 'failed'}",
        )
        if success:
            return jsonify({'success': True, 'message': 'Custom notification sent successfully'}), 200
        return jsonify({'success': False, 'message': 'Failed to send custom notification'}), 400
    except Exception as e:
        logger.error(f"Error sending custom Apprise notification: {e}")
        create_audit_log('APPRISE_SEND_CUSTOM', target_type='Apprise', target_id='custom-notification', details='Custom notification attempt errored')
        return jsonify({'success': False, 'message': 'Failed to send custom notification'}), 500


@admin_bp.route('/apprise/status', methods=['GET'])
@admin_required
@_require_apprise({'available': False, 'enabled': False, 'message': 'Apprise library is not installed or not available'})
def get_apprise_status():
    """Get current Apprise configuration status."""
    try:
        status = apprise_handler.get_status()
        status.update({
            'expiration_days': apprise_handler.expiration_days,
            'notification_time': apprise_handler.notification_time,
            'title_prefix': apprise_handler.title_prefix,
            'message': 'Apprise is available and configured' if status.get('available') else status.get('error', 'Unknown error'),
        })
        return jsonify(status), 200
    except Exception as e:
        logger.error(f"Error getting Apprise status: {e}")
        return jsonify({'available': False, 'enabled': False, 'message': 'Failed to retrieve Apprise status'}), 500