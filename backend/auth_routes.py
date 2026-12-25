# backend/auth_routes.py
from datetime import UTC, datetime, timedelta
import hashlib
import html
import json
import os
import re
import threading
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Blueprint, current_app, jsonify, request
from psycopg2.extras import Json

from . import db_handler
from .auth_utils import (
    acquire_first_user_lock,
    generate_token,
    is_password_too_long,
    is_valid_email,
    is_valid_password,
    token_required,
)
from .db_handler import db_cursor
from .extensions import bcrypt
from .localization import SUPPORTED_LANGUAGES
from .rate_limit import (
    clear_login_failures,
    clear_password_reset_failures,
    clear_password_verification_failures,
    login_limited,
    password_reset_limited,
    password_verification_limited,
    record_login_failure,
    record_password_reset_failure,
    record_password_verification_failure,
    record_registration_attempt,
    record_reset_request,
    record_reset_request_ip,
    registration_limited,
    reset_request_ip_limited,
    reset_request_limited,
)
from .utils import send_html_email

auth_bp = Blueprint('auth_bp', __name__)

# AUTH-06: valid bcrypt hash checked unconditionally when an account is missing or OIDC-only.
_DUMMY_PASSWORD_HASH = '$2b$12$LItrc0bk3Uh0XRSXHNV2aO43hjnIhIrWoz9LLb2k514.lybEznWj6'
_GENERIC_RESET_MSG = 'If your email is registered, you will receive a password reset link.'
_TIME_RE = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$')

_DEFAULT_PREFERENCES = {
    'email_notifications': True,
    'default_view': 'grid',
    'theme': 'light',
    'expiring_soon_days': 30,
    'notification_frequency': 'daily',
    'notification_time': '09:00',
    'timezone': 'UTC',
    'notification_channel': 'email',
    'currency_symbol': '$',
    'date_format': 'MDY',
    'currency_position': 'left',
    'paperless_view_in_app': False,
    'preferred_language': 'en',
}

_PREF_ENUMS = {
    'default_view': (('grid', 'list', 'table'), 'Invalid default view'),
    'theme': (('light', 'dark'), 'Invalid theme'),
    'currency_position': (('left', 'right'), 'Invalid currency position'),
    'date_format': (('MDY', 'DMY', 'YMD', 'MDY_WORDS', 'DMY_WORDS', 'YMD_WORDS'), 'Invalid date format'),
    'notification_channel': (('none', 'email', 'apprise', 'both'), 'Invalid notification channel'),
}

_PREF_UPDATE_COLUMNS = (
    ('default_view', True),
    ('theme', True),
    ('expiring_soon_days', False),
    ('currency_symbol', False),
    ('currency_position', False),
    ('date_format', False),
    ('notification_channel', False),
    ('notification_frequency', True),
    ('notification_time', True),
    ('apprise_notification_time', True),
    ('apprise_notification_frequency', True),
    ('timezone', True),
    ('apprise_timezone', True),
    ('paperless_view_in_app', False),
)


def _hash_reset_token(token):
    """One-way SHA-256 hash of a password reset token for DB storage (AUTH-08)."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def is_valid_timezone(tz):
    """Validate if a timezone string is a valid IANA timezone."""
    if not isinstance(tz, str) or not tz.strip():
        return False
    try:
        ZoneInfo(tz)
        return True
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return False


def _oidc_only_mode_enabled(cur):
    """True when OIDC-only mode is active (AUTH-12; env overrides site_settings)."""
    env_value = os.environ.get('OIDC_ONLY_MODE')
    if env_value is not None:
        return env_value.lower() == 'true'
    try:
        cur.execute("SELECT value FROM site_settings WHERE key = 'oidc_only_mode'")
        row = cur.fetchone()
        return bool(row) and row[0].lower() == 'true'
    except Exception:
        return False


def _create_user_session(cur, user_id, login_method='local', update_last_login=True):
    """Mint a JWT, record its session row (AUTH-01), and optionally stamp last_login."""
    token, session_jti = generate_token(user_id)
    now = datetime.now(UTC)
    if update_last_login:
        cur.execute('UPDATE users SET last_login = %s WHERE id = %s', (now, user_id))
    cur.execute(
        'INSERT INTO user_sessions (user_id, session_token, expires_at, ip_address, user_agent, login_method) '
        'VALUES (%s, %s, %s, %s, %s, %s)',
        (
            user_id,
            session_jti,
            now + current_app.config['JWT_EXPIRATION_DELTA'],
            request.remote_addr,
            request.headers.get('User-Agent', ''),
            login_method,
        ),
    )
    return token


def delete_user_and_data(cur, conn, user_id):
    """Delete a user, all owned records, and unreferenced local upload files on disk."""
    cur.execute(
        'SELECT invoice_path, manual_path, other_document_path, product_photo_path '
        'FROM warranties WHERE user_id = %s',
        (user_id,),
    )
    user_file_paths = [p for row in cur.fetchall() for p in row if p]

    cur.execute("SAVEPOINT collect_claim_docs")
    try:
        cur.execute(
            'SELECT d.file_path FROM claim_documents d '
            'JOIN warranty_claims c ON d.claim_id = c.id '
            'JOIN warranties w ON c.warranty_id = w.id '
            'WHERE w.user_id = %s AND d.file_path IS NOT NULL',
            (user_id,),
        )
        user_file_paths.extend(p for (p,) in cur.fetchall() if p)
        cur.execute("RELEASE SAVEPOINT collect_claim_docs")
    except Exception as e:
        current_app.logger.warning(f"Could not collect claim document paths for user {user_id}: {e}")
        cur.execute("ROLLBACK TO SAVEPOINT collect_claim_docs")
        cur.execute("RELEASE SAVEPOINT collect_claim_docs")

    for table, col in (
        ('warranties', 'user_id'),
        ('password_reset_tokens', 'user_id'),
        ('user_sessions', 'user_id'),
        ('tags', 'user_id'),
        ('users', 'id'),
    ):
        cur.execute(f'DELETE FROM {table} WHERE {col} = %s', (user_id,))
    conn.commit()

    if user_file_paths:
        from .warranties_routes import _delete_stored_files
        _delete_stored_files(cur, user_file_paths)
        conn.rollback()


def _validate_new_password(password, prefix='Password'):
    if not is_valid_password(password):
        return f'{prefix} must be at least 8 characters and include uppercase, lowercase, and numbers!'
    if is_password_too_long(password):
        return f'{prefix} must not exceed 72 characters!'
    return None


def _password_verification_rate_limited(user_id):
    return password_verification_limited(request.remote_addr, user_id)


def _record_password_verification_failure(user_id):
    record_password_verification_failure(request.remote_addr, user_id)


def _too_many_password_verification_attempts():
    return jsonify({
        'message': 'Too many failed password verification attempts. Try again later!'
    }), 429


def _verify_current_password(password_hash, candidate):
    """Verify a current-password candidate safely without raising on non-string or >72-byte input."""
    if not isinstance(candidate, str) or not candidate or is_password_too_long(candidate):
        return False
    return bcrypt.check_password_hash(password_hash, candidate)


@auth_bp.route('/register', methods=['POST'])
def register():
    try:
        if registration_limited(request.remote_addr):
            return jsonify({
                'message': 'Too many registration attempts. Try again later!'
            }), 429
        data = request.get_json(silent=True) or {}
        with db_cursor() as (cur, conn):
            registration_enabled = True
            table_exists = True
            cur.execute("SAVEPOINT reg_settings_check")
            try:
                cur.execute("SELECT value FROM site_settings WHERE key = 'registration_enabled'")
                row = cur.fetchone()
                if row:
                    registration_enabled = row[0].lower() == 'true'
                cur.execute("RELEASE SAVEPOINT reg_settings_check")
            except Exception:
                table_exists = False
                cur.execute("ROLLBACK TO SAVEPOINT reg_settings_check")
                cur.execute("RELEASE SAVEPOINT reg_settings_check")

            cur.execute('SELECT EXISTS (SELECT 1 FROM users)')
            has_existing_users = cur.fetchone()[0]

            if _oidc_only_mode_enabled(cur):
                return jsonify({'message': 'Local registration is disabled. Please use single sign-on!'}), 403
            if not registration_enabled and has_existing_users:
                return jsonify({'message': 'Registration is currently disabled!'}), 403

            for field in ('username', 'email', 'password'):
                if not data.get(field):
                    return jsonify({'message': f'{field} is required!'}), 400

            username = data['username']
            email = data['email']
            password = data['password']
            first_name = data.get('first_name', '')
            last_name = data.get('last_name', '')

            if not is_valid_email(email):
                return jsonify({'message': 'Invalid email format!'}), 400
            pw_err = _validate_new_password(password)
            if pw_err:
                return jsonify({'message': pw_err}), 400
            if registration_limited(request.remote_addr):
                return jsonify({
                    'message': 'Too many registration attempts. Try again later!'
                }), 429
            record_registration_attempt(request.remote_addr)

            password_hash = bcrypt.generate_password_hash(password).decode('utf-8')

            # AUTH-07: serialize first-user owner/admin assignment after bcrypt finishes.
            acquire_first_user_lock(cur)

            cur.execute('SELECT id FROM users WHERE username = %s OR LOWER(email) = LOWER(%s)', (username, email))
            if cur.fetchone():
                return jsonify({'message': 'Username or email already exists!'}), 409

            cur.execute('SELECT COUNT(*) FROM users')
            user_count = cur.fetchone()[0]

            if _oidc_only_mode_enabled(cur):
                return jsonify({'message': 'Local registration is disabled. Please use single sign-on!'}), 403
            if table_exists:
                cur.execute("SELECT value FROM site_settings WHERE key = 'registration_enabled'")
                reg_row = cur.fetchone()
                if reg_row:
                    registration_enabled = reg_row[0].lower() == 'true'
            if not registration_enabled and user_count > 0:
                return jsonify({'message': 'Registration is currently disabled!'}), 403

            is_admin = is_owner = (user_count == 0)
            cur.execute(
                'INSERT INTO users (username, email, password_hash, first_name, last_name, is_admin, is_owner) '
                'VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id',
                (username, email, password_hash, first_name, last_name, is_admin, is_owner),
            )
            user_id = cur.fetchone()[0]
            if is_owner:
                current_app.logger.info(f"First user registered: {username} ({email}) - set as admin and owner")

            token = _create_user_session(cur, user_id, login_method='local')
            conn.commit()

            return jsonify({
                'message': 'User registered successfully!',
                'token': token,
                'user': {'id': user_id, 'username': username, 'email': email, 'is_admin': is_admin},
            }), 201
    except Exception as e:
        current_app.logger.error(f"Registration error: {e}")
        return jsonify({'message': 'Registration failed!'}), 500


@auth_bp.route('/login', methods=['POST'])
def login():
    try:
        data = request.get_json()
        if not data.get('username') or not data.get('password'):
            return jsonify({'message': 'Username and password are required!'}), 400

        username, password = data['username'], data['password']
        if is_password_too_long(password):
            return jsonify({'message': 'Password must not exceed 72 characters!'}), 400
        if login_limited(request.remote_addr, username):
            return jsonify({'message': 'Too many failed login attempts. Try again later!'}), 429

        with db_cursor() as (cur, conn):
            if _oidc_only_mode_enabled(cur):
                return jsonify({'message': 'Local sign-in is disabled. Please use single sign-on!'}), 403

            cur.execute(
                'SELECT id, username, email, password_hash, is_active, is_admin '
                'FROM users WHERE username = %s OR email = %s',
                (username, username),
            )
            user = cur.fetchone()
            password_hash = user[3] if user and user[3] else _DUMMY_PASSWORD_HASH
            password_ok = bcrypt.check_password_hash(password_hash, password)
            if not user or not password_ok:
                record_login_failure(request.remote_addr, username)
                return jsonify({'message': 'Invalid username or password!'}), 401
            if not user[4]:
                return jsonify({'message': 'Account is inactive!'}), 401

            clear_login_failures(request.remote_addr, username)
            token = _create_user_session(cur, user[0], login_method='local')
            conn.commit()

            return jsonify({
                'message': 'Login successful!',
                'token': token,
                'user': {
                    'id': user[0],
                    'username': user[1],
                    'email': user[2],
                    'is_admin': user[5],
                    'oidc_managed': False,
                },
            }), 200
    except Exception as e:
        current_app.logger.error(f"Login error: {e}")
        return jsonify({'message': 'Login failed!'}), 500


@auth_bp.route('/logout', methods=['POST'])
@token_required
def logout():
    try:
        auth_header = request.headers.get('Authorization')
        if not auth_header or not auth_header.startswith('Bearer '):
            return jsonify({'message': 'No token provided!'}), 400

        with db_cursor(commit=True) as (cur, _):
            cur.execute('DELETE FROM user_sessions WHERE user_id = %s', (request.user['id'],))
        return jsonify({'message': 'Logout successful!'}), 200
    except Exception as e:
        current_app.logger.error(f"Logout error: {e}")
        return jsonify({'message': 'Logout failed!'}), 500


@auth_bp.route('/validate-token', methods=['GET'])
@token_required
def validate_token():
    """Validate JWT token and return user info."""
    try:
        u = request.user
        return jsonify({
            'valid': True,
            'user': {
                'id': u['id'],
                'username': u['username'],
                'email': u['email'],
                'is_admin': u['is_admin'],
                'is_owner': u.get('is_owner', False),
                'oidc_managed': u['oidc_managed'],
            },
            'message': 'Token is valid',
        }), 200
    except Exception as e:
        current_app.logger.error(f"Token validation error: {e}")
        return jsonify({'valid': False, 'message': 'Invalid token'}), 401


@auth_bp.route('/oidc-exchange', methods=['POST'])
def oidc_exchange():
    """Exchange a single-use OIDC login code for a JWT (AUTH-03)."""
    data = request.get_json(silent=True) or {}
    code = data.get('code')
    if not code or not isinstance(code, str):
        return jsonify({"error": "Invalid or expired login code!"}), 400
    code_hash = hashlib.sha256(code.encode()).hexdigest()

    try:
        with db_cursor() as (cur, conn):
            cur.execute("DELETE FROM oidc_login_codes WHERE expires_at <= NOW()")
            cur.execute(
                "DELETE FROM oidc_login_codes "
                "WHERE code_hash = %s AND expires_at > NOW() "
                "RETURNING user_id, is_new_user",
                (code_hash,),
            )
            row = cur.fetchone()
            if not row:
                conn.rollback()
                return jsonify({"error": "Invalid or expired login code!"}), 400

            user_id, is_new_user = row
            token = _create_user_session(cur, user_id, login_method='oidc', update_last_login=False)
            conn.commit()
        return jsonify({"token": token, "new_user": bool(is_new_user)}), 200
    except Exception as e:
        current_app.logger.error(f"OIDC code exchange failed: {e}")
        return jsonify({"error": "Login failed!"}), 500


@auth_bp.route('/user', methods=['GET'])
@token_required
def get_user():
    try:
        user_id = request.user['id']
        with db_cursor() as (cur, conn):
            try:
                cur.execute(
                    'SELECT id, username, email, first_name, last_name, is_admin, is_owner, oidc_sub, '
                    '(password_hash IS NOT NULL) FROM users WHERE id = %s',
                    (user_id,),
                )
                user_data = cur.fetchone()
                has_owner_column = True
                columns = ['id', 'username', 'email', 'first_name', 'last_name', 'is_admin', 'is_owner', 'oidc_managed', 'has_password']
            except Exception as e:
                current_app.logger.warning(f"Failed to query with is_owner column in get_user, falling back: {e}")
                conn.rollback()
                cur.execute(
                    'SELECT id, username, email, first_name, last_name, is_admin, (password_hash IS NOT NULL) '
                    'FROM users WHERE id = %s',
                    (user_id,),
                )
                user_data = cur.fetchone()
                has_owner_column = False
                columns = ['id', 'username', 'email', 'first_name', 'last_name', 'is_admin', 'has_password']

        if not user_data:
            return jsonify({'message': 'User not found!'}), 404

        user_info = dict(zip(columns, user_data))
        if has_owner_column:
            user_info['oidc_managed'] = user_info['oidc_managed'] is not None
        else:
            user_info['is_owner'] = False
            user_info['oidc_managed'] = False
        user_info['has_password'] = bool(user_info.get('has_password', False))
        return jsonify(user_info), 200
    except Exception as e:
        current_app.logger.error(f"Get user error: {e}")
        return jsonify({'message': 'Failed to retrieve user information!'}), 500


@auth_bp.route('/password/reset-request', methods=['POST'])
def request_password_reset():
    try:
        data = request.get_json()
        if not data or not data.get('email'):
            return jsonify({'message': 'Email is required!'}), 400
        email = data['email']

        client_ip = request.remote_addr
        if reset_request_ip_limited(client_ip):
            current_app.logger.warning("Password reset requests rate-limited for client IP.")
            return jsonify({'message': _GENERIC_RESET_MSG}), 200
        record_reset_request_ip(client_ip)

        with db_cursor() as (cur, conn):
            cur.execute('SELECT id, oidc_sub, email FROM users WHERE LOWER(email) = LOWER(%s)', (email,))
            user = cur.fetchone()
            if not user:
                return jsonify({'message': _GENERIC_RESET_MSG}), 200

            user_id, oidc_sub, stored_email = user
            if oidc_sub is not None and _oidc_only_mode_enabled(cur):
                return jsonify({'message': _GENERIC_RESET_MSG}), 200
            if reset_request_limited(stored_email):
                current_app.logger.warning(f"Password reset requests rate-limited for {stored_email}.")
                return jsonify({'message': _GENERIC_RESET_MSG}), 200

            reset_token = str(uuid.uuid4())
            expires_at = datetime.now(UTC) + timedelta(hours=1)
            cur.execute('DELETE FROM password_reset_tokens WHERE user_id = %s', (user_id,))
            cur.execute(
                'INSERT INTO password_reset_tokens (user_id, token, expires_at) VALUES (%s, %s, %s)',
                (user_id, _hash_reset_token(reset_token), expires_at),
            )
            conn.commit()
            record_reset_request(stored_email)

            email_base_url = (os.environ.get('APP_BASE_URL') or '').strip()
            if not email_base_url:
                email_base_url = 'http://localhost:8080'
                try:
                    cur.execute("SELECT value FROM site_settings WHERE key = 'email_base_url'")
                    row = cur.fetchone()
                    if row and row[0] and row[0].strip():
                        email_base_url = row[0].strip()
                except Exception as e:
                    current_app.logger.error(f"Error fetching email_base_url: {e}")

        # DB connection is already released; dispatch SMTP asynchronously (L-03).
        reset_link = f"{email_base_url.rstrip('/')}/reset-password.html?token={reset_token}"
        app_obj = current_app._get_current_object()

        def _send_async():
            with app_obj.app_context():
                try:
                    send_password_reset_email(stored_email, reset_link)
                except Exception as mail_err:
                    app_obj.logger.error(f"Failed to send password reset email to {stored_email}: {mail_err}")

        threading.Thread(target=_send_async, daemon=True).start()
        return jsonify({'message': _GENERIC_RESET_MSG}), 200
    except Exception as e:
        current_app.logger.error(f"Password reset request error: {e}")
        return jsonify({'message': 'Password reset request failed!'}), 500


@auth_bp.route('/status', methods=['GET'])
def auth_status():
    return jsonify({
        "authentication_required": True,
        "message": "Authentication is required for most endpoints",
    })


@auth_bp.route('/profile', methods=['PUT'])
@token_required
def update_profile():
    user_id = request.user['id']
    try:
        data = request.get_json()
        if not data:
            return jsonify({'message': 'No input data provided'}), 400

        first_name = data.get('first_name', '').strip()
        last_name = data.get('last_name', '').strip()
        new_email = data.get('email', '').strip()
        if not first_name or not last_name:
            return jsonify({'message': 'First name and last name are required'}), 400

        with db_cursor() as (cur, conn):
            update_fields = ["first_name = %s", "last_name = %s"]
            update_params = [first_name, last_name]
            email_changed, old_email = False, None

            if new_email:
                if not is_valid_email(new_email):
                    return jsonify({'message': 'Invalid email format!'}), 400

                cur.execute("SELECT email, password_hash, oidc_sub FROM users WHERE id = %s", (user_id,))
                current_row = cur.fetchone()
                if not current_row:
                    return jsonify({'message': 'User not found while fetching current email.'}), 404

                if new_email.lower() != current_row[0].lower():
                    # AUTH-09: require current password for email changes.
                    if current_row[1] is None:
                        return jsonify({'message': 'Email changes for single sign-on accounts must be made by an administrator.'}), 403
                    current_password = data.get('current_password', '')
                    if not current_password:
                        return jsonify({'message': 'Incorrect current password!'}), 401
                    if _password_verification_rate_limited(user_id):
                        return _too_many_password_verification_attempts()
                    if not _verify_current_password(current_row[1], current_password):
                        _record_password_verification_failure(user_id)
                        return jsonify({'message': 'Incorrect current password!'}), 401
                    clear_password_verification_failures(user_id)

                    cur.execute("SELECT id FROM users WHERE LOWER(email) = LOWER(%s) AND id != %s", (new_email, user_id))
                    if cur.fetchone():
                        return jsonify({'message': 'This email address is already in use by another account.'}), 409
                    update_fields.append("email = %s")
                    update_params.append(new_email)
                    email_changed, old_email = True, current_row[0]

            cur.execute(
                f"UPDATE users SET {', '.join(update_fields)} WHERE id = %s "
                "RETURNING id, username, email, first_name, last_name, created_at",
                (*update_params, user_id),
            )
            user_data = cur.fetchone()
            if not user_data:
                return jsonify({'message': 'User not found'}), 404
            conn.commit()

        if email_changed and old_email:
            try:
                send_email_change_notice(old_email, new_email)
            except Exception as notice_err:
                current_app.logger.error(f"Failed to send email-change notice to {old_email}: {notice_err}")

        return jsonify({
            'id': user_data[0],
            'username': user_data[1],
            'email': user_data[2],
            'first_name': user_data[3],
            'last_name': user_data[4],
            'created_at': user_data[5].isoformat() if user_data[5] else None,
        }), 200
    except Exception as e:
        current_app.logger.error(f"Error in update_profile: {e}")
        return jsonify({'message': 'Database error occurred'}), 500


@auth_bp.route('/account', methods=['DELETE'])
@token_required
def delete_account():
    user_id = request.user['id']
    supplied_password = (request.get_json(silent=True) or {}).get('password')
    try:
        with db_cursor() as (cur, conn):
            try:
                cur.execute('SELECT is_owner, password_hash FROM users WHERE id = %s', (user_id,))
                row = cur.fetchone()
                is_owner = bool(row[0]) if row else False
                current_password_hash = row[1] if row else None
            except Exception as e:
                current_app.logger.warning(f"Failed to query is_owner in delete_account, falling back: {e}")
                conn.rollback()
                cur.execute('SELECT password_hash FROM users WHERE id = %s', (user_id,))
                row = cur.fetchone()
                is_owner = False
                current_password_hash = row[0] if row else None

            if is_owner:
                return jsonify({'message': 'The application owner cannot delete their own account. Please transfer ownership first.'}), 403

            # Require current password confirmation for local accounts (L-03).
            if current_password_hash:
                if not supplied_password or not isinstance(supplied_password, str):
                    return jsonify({'message': 'Current password is required to delete your account'}), 400
                if _password_verification_rate_limited(user_id):
                    return _too_many_password_verification_attempts()
                if not _verify_current_password(current_password_hash, supplied_password):
                    _record_password_verification_failure(user_id)
                    return jsonify({'message': 'Incorrect password'}), 401
                clear_password_verification_failures(user_id)

            delete_user_and_data(cur, conn, user_id)
        return jsonify({'message': 'Account deleted successfully'}), 200
    except Exception as e:
        current_app.logger.error(f"Error in delete_account: {e}")
        return jsonify({'message': 'Database error occurred'}), 500


@auth_bp.route('/registration-status', methods=['GET'])
def check_registration_status():
    """Check if registration is enabled."""
    try:
        val = db_handler.get_site_setting('registration_enabled', 'true')
        return jsonify({"enabled": str(val).lower() == 'true'}), 200
    except Exception as e:
        current_app.logger.error(f"Error checking registration status: {e}")
        return jsonify({"enabled": True}), 200


@auth_bp.route('/password/reset', methods=['POST'])
def reset_password():
    try:
        if password_reset_limited(request.remote_addr):
            return jsonify({'message': 'Too many failed password reset attempts. Try again later!'}), 429
        data = request.get_json(silent=True) or {}
        if not data.get('token') or not data.get('password'):
            return jsonify({'message': 'Token and password are required!'}), 400

        token, password = data['token'], data['password']
        if not isinstance(token, str) or not isinstance(password, str):
            return jsonify({'message': 'Token and password are required!'}), 400
        pw_err = _validate_new_password(password)
        if pw_err:
            return jsonify({'message': pw_err}), 400

        with db_cursor() as (cur, conn):
            cur.execute(
                "DELETE FROM password_reset_tokens "
                "WHERE token = %s AND expires_at > NOW() "
                "RETURNING user_id",
                (_hash_reset_token(token),),
            )
            token_info = cur.fetchone()
            if not token_info:
                conn.rollback()
                record_password_reset_failure(request.remote_addr)
                return jsonify({'message': 'Invalid or expired token!'}), 400

            user_id = token_info[0]
            cur.execute('SELECT oidc_sub FROM users WHERE id = %s', (user_id,))
            owner = cur.fetchone()
            if owner and owner[0] is not None and _oidc_only_mode_enabled(cur):
                conn.rollback()
                record_password_reset_failure(request.remote_addr)
                return jsonify({'message': 'Invalid or expired token!'}), 400

            password_hash = bcrypt.generate_password_hash(password).decode('utf-8')
            cur.execute('UPDATE users SET password_hash = %s WHERE id = %s', (password_hash, user_id))
            cur.execute('DELETE FROM user_sessions WHERE user_id = %s', (user_id,))
            conn.commit()
            clear_password_reset_failures(request.remote_addr)
        return jsonify({'message': 'Password reset successful!'}), 200
    except Exception as e:
        current_app.logger.error(f"Password reset error: {e}")
        return jsonify({'message': 'Password reset failed!'}), 500


@auth_bp.route('/password/change', methods=['POST'])
@token_required
def change_password():
    """Allow logged-in users to change their password."""
    try:
        data = request.get_json(silent=True) or {}
        if not data.get('current_password') or not data.get('new_password'):
            return jsonify({'message': 'Current password and new password are required!'}), 400

        current_password, new_password = data['current_password'], data['new_password']
        user_id = request.user['id']
        pw_err = _validate_new_password(new_password, prefix='New password')
        if pw_err:
            return jsonify({'message': pw_err}), 400

        with db_cursor() as (cur, conn):
            cur.execute('SELECT password_hash FROM users WHERE id = %s', (user_id,))
            user_data = cur.fetchone()
            if not user_data:
                return jsonify({'message': 'User not found!'}), 404
            if not user_data[0]:
                return jsonify({'message': 'Password changes are not available for SSO-managed accounts!'}), 400
            if _password_verification_rate_limited(user_id):
                return _too_many_password_verification_attempts()
            if not _verify_current_password(user_data[0], current_password):
                _record_password_verification_failure(user_id)
                return jsonify({'message': 'Incorrect current password!'}), 401
            clear_password_verification_failures(user_id)

            new_hash = bcrypt.generate_password_hash(new_password).decode('utf-8')
            cur.execute('UPDATE users SET password_hash = %s WHERE id = %s', (new_hash, user_id))

            # AUTH-01: revoke every other session for this user.
            current_jti = request.user.get('session_jti')
            if current_jti:
                cur.execute(
                    'DELETE FROM user_sessions WHERE user_id = %s AND session_token != %s',
                    (user_id, current_jti),
                )
            else:
                cur.execute('DELETE FROM user_sessions WHERE user_id = %s', (user_id,))
            conn.commit()
        return jsonify({'message': 'Password changed successfully!'}), 200
    except Exception as e:
        current_app.logger.error(f"Password change error: {e}")
        return jsonify({'message': 'Failed to change password!'}), 500


def send_password_reset_email(recipient_email, reset_link):
    """Send the password reset email."""
    safe_reset_link = html.escape(reset_link, quote=True)
    html_content = f"""
        <html><body>
            <p>Hello,</p>
            <p>You have requested a password reset for your Warracker account.</p>
            <p>Please click the link below to reset your password:</p>
            <p><a href="{safe_reset_link}">Reset Password</a></p>
            <p>If you did not request this password reset, please ignore this email.</p>
            <p>This link will expire in 1 hour.</p>
            <p>Thanks,<br>The Warracker Team</p>
        </body></html>
    """
    try:
        send_html_email(recipient_email, "Password Reset - Warracker", html_content)
        current_app.logger.info(f"Password reset email sent to {recipient_email}")
        return True
    except Exception as e:
        current_app.logger.error(f"Error sending password reset email: {e}")
        return False


def send_email_change_notice(old_email, new_email):
    """Best-effort notification to the previous email address on email change (AUTH-09)."""
    safe_new_email = html.escape(str(new_email), quote=True)
    html_content = f"""
        <html><body>
            <p>Hello,</p>
            <p>The email address on your Warracker account was changed to {safe_new_email}.</p>
            <p>If you did not make this change, please contact your administrator right away: someone with access to your account may have changed it.</p>
            <p>Thanks,<br>The Warracker Team</p>
        </body></html>
    """
    try:
        send_html_email(old_email, "Email Changed - Warracker", html_content)
        current_app.logger.info(f"Email-change notice sent to {old_email}")
        return True
    except Exception as e:
        current_app.logger.error(f"Error sending email-change notice: {e}")
        return False


def _row_to_preferences(row):
    """Map the 17-column user_preferences + users.preferred_language row to a response dict."""
    return {
        'email_notifications': row[0],
        'default_view': row[1],
        'theme': row[2],
        'expiring_soon_days': row[3],
        'notification_frequency': row[4],
        'notification_time': row[5],
        'timezone': row[6],
        'currency_symbol': row[7] or '$',
        'date_format': row[8] or 'MDY',
        'notification_channel': row[9] or 'email',
        'apprise_notification_time': row[10] or '09:00',
        'apprise_notification_frequency': row[11] or 'daily',
        'apprise_timezone': row[12] or 'UTC',
        'currency_position': row[13] or 'left',
        'paperless_view_in_app': row[14] if row[14] is not None else False,
        'preferred_language': row[15] or 'en',
        'saved_filters': row[16] if row[16] is not None else None,
    }


_PREF_SELECT_COLS = (
    "up.email_notifications, up.default_view, up.theme, up.expiring_soon_days, "
    "up.notification_frequency, up.notification_time, up.timezone, up.currency_symbol, "
    "up.date_format, up.notification_channel, up.apprise_notification_time, "
    "up.apprise_notification_frequency, up.apprise_timezone, up.currency_position, "
    "up.paperless_view_in_app, u.preferred_language, up.saved_filters"
)


@auth_bp.route('/preferences', methods=['GET'])
@token_required
def get_preferences():
    """Get user preferences with default values."""
    try:
        with db_cursor(autocommit=True) as (cur, _):
            cur.execute(
                f"SELECT up.user_id, {_PREF_SELECT_COLS} "
                "FROM users u LEFT JOIN user_preferences up ON up.user_id = u.id "
                "WHERE u.id = %s",
                (request.user['id'],),
            )
            row = cur.fetchone()
        if row and row[0] is not None:
            return jsonify(_row_to_preferences(row[1:])), 200
        prefs = dict(_DEFAULT_PREFERENCES)
        if row and row[16]:
            prefs['preferred_language'] = row[16]
        return jsonify(prefs), 200
    except Exception as e:
        current_app.logger.error(f"Error in get_preferences: {e}")
        return jsonify(dict(_DEFAULT_PREFERENCES)), 200


def _validate_preferences_payload(data):
    """Validate PUT /preferences fields; returns (cleaned_dict, error_msg_or_None)."""
    cleaned = dict(data)
    for field, (allowed, msg) in _PREF_ENUMS.items():
        val = cleaned.get(field)
        if val and val not in allowed:
            return None, msg

    days = cleaned.get('expiring_soon_days')
    if days is not None:
        try:
            days = int(days)
        except (TypeError, ValueError):
            return None, 'Expiring soon days must be a valid number'
        if not 1 <= days <= 365:
            return None, 'Expiring soon days must be between 1 and 365'
        cleaned['expiring_soon_days'] = days

    sym = cleaned.get('currency_symbol')
    if sym is not None and (not isinstance(sym, str) or len(sym) > 8):
        return None, 'Currency symbol must be 8 characters or less'

    for field, label in (
        ('notification_frequency', 'Invalid notification frequency'),
        ('apprise_notification_frequency', 'Invalid Apprise notification frequency'),
    ):
        val = cleaned.get(field)
        if val not in (None, '') and (not isinstance(val, str) or val not in ('daily', 'weekly', 'monthly')):
            return None, label

    for field, label in (
        ('notification_time', 'Invalid notification time format'),
        ('apprise_notification_time', 'Invalid Apprise notification time format'),
    ):
        val = cleaned.get(field)
        if val not in (None, '') and (not isinstance(val, str) or not _TIME_RE.match(val)):
            return None, label

    for field, label in (('timezone', 'Invalid timezone'), ('apprise_timezone', 'Invalid Apprise timezone')):
        val = cleaned.get(field)
        if val not in (None, '') and not is_valid_timezone(val):
            return None, label

    pvia = cleaned.get('paperless_view_in_app')
    if pvia is not None and not isinstance(pvia, bool):
        return None, 'paperless_view_in_app must be a boolean'

    lang = cleaned.get('preferred_language')
    if lang and lang not in SUPPORTED_LANGUAGES:
        return None, 'Invalid language preference'

    saved_filters = cleaned.get('saved_filters')
    if saved_filters is not None:
        try:
            serialized = json.dumps(saved_filters)
        except (TypeError, ValueError):
            return None, 'Invalid saved filters payload'
        if len(serialized.encode('utf-8')) > 65536:
            return None, 'Saved filters payload exceeds maximum allowed size'

    return cleaned, None


@auth_bp.route('/preferences', methods=['PUT'])
@token_required
def update_preferences():
    """Update user preferences."""
    user_id = request.user['id']
    try:
        data = request.get_json()
        if not data:
            return jsonify({'message': 'No input data provided'}), 400
        cleaned, err = _validate_preferences_payload(data)
        if err:
            return jsonify({'message': err}), 400

        with db_cursor() as (cur, conn):
            cur.execute("SELECT 1 FROM user_preferences WHERE user_id = %s", (user_id,))
            if cur.fetchone() is not None:
                fields, values = [], []
                for col, truthy_only in _PREF_UPDATE_COLUMNS:
                    val = cleaned.get(col)
                    if (val if truthy_only else val is not None):
                        fields.append(f"{col} = %s")
                        values.append(val)
                if cleaned.get('saved_filters') is not None:
                    fields.append("saved_filters = %s")
                    values.append(Json(cleaned['saved_filters']))
                if fields:
                    cur.execute(
                        f"UPDATE user_preferences SET {', '.join(fields)} WHERE user_id = %s",
                        (*values, user_id),
                    )
            else:
                cur.execute(
                    "INSERT INTO user_preferences ("
                    "user_id, default_view, theme, expiring_soon_days, currency_symbol, "
                    "currency_position, date_format, notification_channel, notification_frequency, "
                    "notification_time, apprise_notification_time, apprise_notification_frequency, "
                    "timezone, apprise_timezone, paperless_view_in_app"
                    ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        user_id,
                        cleaned.get('default_view') or 'grid',
                        cleaned.get('theme') or 'light',
                        cleaned.get('expiring_soon_days') or 30,
                        cleaned.get('currency_symbol') or '$',
                        cleaned.get('currency_position') or 'left',
                        cleaned.get('date_format') or 'MDY',
                        cleaned.get('notification_channel') or 'email',
                        cleaned.get('notification_frequency') or 'daily',
                        cleaned.get('notification_time') or '09:00',
                        cleaned.get('apprise_notification_time') or '09:00',
                        cleaned.get('apprise_notification_frequency') or 'daily',
                        cleaned.get('timezone') or 'UTC',
                        cleaned.get('apprise_timezone') or 'UTC',
                        cleaned['paperless_view_in_app'] if cleaned.get('paperless_view_in_app') is not None else False,
                    ),
                )

            if cleaned.get('preferred_language') is not None:
                cur.execute("UPDATE users SET preferred_language = %s WHERE id = %s", (cleaned['preferred_language'], user_id))
            conn.commit()

            cur.execute(
                f"SELECT {_PREF_SELECT_COLS} FROM user_preferences up "
                "JOIN users u ON up.user_id = u.id WHERE up.user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()
            return jsonify(_row_to_preferences(row) if row else dict(_DEFAULT_PREFERENCES)), 200
    except Exception as e:
        current_app.logger.error(f"Error in update_preferences: {e}")
        return jsonify({'message': 'Database error occurred'}), 500


@auth_bp.route('/change-email', methods=['POST'])
@token_required
def request_email_change():
    """Update email address with current password verification."""
    user_id = request.user['id']
    data = request.get_json(silent=True) or {}
    new_email, password = data.get('new_email'), data.get('password')

    if not new_email or not password:
        return jsonify({'message': 'New email and password are required'}), 400
    if not is_valid_email(new_email):
        return jsonify({'message': 'Invalid new email format'}), 400

    try:
        with db_cursor() as (cur, conn):
            cur.execute("SELECT password_hash, email FROM users WHERE id = %s", (user_id,))
            user_data = cur.fetchone()
            if not user_data:
                return jsonify({'message': 'User not found'}), 404

            current_password_hash, current_email = user_data
            if not current_password_hash:
                return jsonify({'message': 'Password authentication is not configured for this account.'}), 400
            if _password_verification_rate_limited(user_id):
                return _too_many_password_verification_attempts()
            if not _verify_current_password(current_password_hash, password):
                _record_password_verification_failure(user_id)
                return jsonify({'message': 'Incorrect password'}), 401
            clear_password_verification_failures(user_id)
            if new_email.lower() == current_email.lower():
                return jsonify({'message': 'New email cannot be the same as the current email'}), 400

            cur.execute("SELECT id FROM users WHERE LOWER(email) = LOWER(%s) AND id != %s", (new_email, user_id))
            if cur.fetchone():
                return jsonify({'message': 'This email address is already in use by another account.'}), 409

            cur.execute("UPDATE users SET email = %s WHERE id = %s", (new_email, user_id))
            conn.commit()

        send_email_change_notice(current_email, new_email)
        return jsonify({'message': 'Email address updated successfully.'}), 200
    except Exception as e:
        current_app.logger.error(f"Error changing email: {e}")
        return jsonify({'message': 'An unexpected error occurred.'}), 500


@auth_bp.route('/verify-email-change', methods=['POST'])
def verify_email_change():
    """Verify email change (stub endpoint)."""
    if not (request.get_json() or {}).get('token'):
        return jsonify({'message': 'Verification token is required'}), 400
    return jsonify({'message': 'Email verification functionality not fully implemented in this simplified version'}), 501


@auth_bp.route('/user/language-preference', methods=['PUT'])
@token_required
def update_language_preference():
    """Update user language preference."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'message': 'No input data provided'}), 400
        lang = data.get('preferred_language')
        if not lang:
            return jsonify({'message': 'Language preference is required'}), 400
        if lang not in SUPPORTED_LANGUAGES:
            return jsonify({'message': f'Invalid language preference. Supported languages: {", ".join(SUPPORTED_LANGUAGES)}'}), 400

        with db_cursor(commit=True) as (cur, _):
            cur.execute("UPDATE users SET preferred_language = %s WHERE id = %s", (lang, request.user['id']))
        return jsonify({'message': 'Language preference updated successfully'}), 200
    except Exception as e:
        current_app.logger.error(f"Error updating language preference: {e}")
        return jsonify({'message': 'Failed to update language preference'}), 500
