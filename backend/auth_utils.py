# backend/auth_utils.py
from datetime import UTC, datetime
from functools import wraps
import re
import uuid

from flask import current_app, jsonify, request
import jwt
from werkzeug.exceptions import HTTPException

from . import db_handler

# AUTH-07: advisory lock key serializing first-user provisioning across workers.
FIRST_USER_LOCK_KEY = 20261118


def acquire_first_user_lock(cur):
    """Take the transaction-scoped advisory lock for first-user checks."""
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (FIRST_USER_LOCK_KEY,))


def generate_token(user_id):
    """Generate a JWT token and its per-login jti session id (AUTH-01)."""
    jti = str(uuid.uuid4())
    now = datetime.now(UTC)
    payload = {
        'exp': now + current_app.config['JWT_EXPIRATION_DELTA'],
        'iat': now,
        'sub': str(user_id),
        'jti': jti,
    }
    return jwt.encode(payload, current_app.config['SECRET_KEY'], algorithm='HS256'), jti


def decode_token_payload(token):
    """Decode a JWT token and return the full payload, or None.

    Issued tokens always carry exp, iat, sub, and jti. Require all four
    and verify sub/jti are well-formed non-empty strings so a signed token
    cannot omit expiry or bypass session revocation checks.
    """
    try:
        payload = jwt.decode(
            token,
            current_app.config['SECRET_KEY'],
            algorithms=['HS256'],
            options={'require': ['exp', 'iat', 'sub', 'jti']},
        )
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        return None
    sub = payload.get('sub')
    jti = payload.get('jti')
    if not isinstance(sub, str) or not sub.isdigit() or int(sub) <= 0:
        return None
    if not isinstance(jti, str) or not jti.strip():
        return None
    return payload


def decode_token(token):
    """Decode a JWT token and return the user_id."""
    payload = decode_token_payload(token)
    return payload['sub'] if payload else None


_SESSION_EXISTS_EXPR = (
    "EXISTS ("
    "SELECT 1 FROM user_sessions s "
    "WHERE s.user_id = u.id "
    "AND s.session_token = %s "
    "AND s.expires_at > (NOW() AT TIME ZONE 'UTC')"
    ") AS session_valid"
)


def _fetch_authenticated_user(conn, cur, user_id, session_jti):
    """Fetch active user row and validate session_jti in a single query.

    Returns (user_tuple_or_None, has_owner_column, session_revoked).
    """
    if not isinstance(session_jti, str) or not session_jti.strip():
        return None, True, True
    session_col = f", {_SESSION_EXISTS_EXPR}"
    params = (session_jti, user_id)
    try:
        cur.execute(
            f"SELECT u.id, u.username, u.email, u.is_admin, u.is_owner, u.oidc_sub{session_col} "
            "FROM users u WHERE u.id = %s AND u.is_active = TRUE",
            params,
        )
        row = cur.fetchone()
        has_owner_column = True
    except Exception as e:
        current_app.logger.warning(f"Failed to query with is_owner column, falling back: {e}")
        if not conn.autocommit:
            conn.rollback()
        cur.execute(
            f"SELECT u.id, u.username, u.email, u.is_admin{session_col} "
            "FROM users u WHERE u.id = %s AND u.is_active = TRUE",
            params,
        )
        row = cur.fetchone()
        has_owner_column = False

    if not row:
        return None, has_owner_column, False
    if not row[-1]:
        return None, has_owner_column, True
    return row[:-1], has_owner_column, False


def token_required(f):
    """Decorator to protect routes that require Bearer JWT authentication."""
    @wraps(f)
    def decorated(*args, **kwargs):
        # Accept token exclusively from Authorization Bearer header (L-01).
        auth_header = request.headers.get('Authorization')
        token = auth_header.split(' ', 1)[1].strip() if auth_header and auth_header.startswith('Bearer ') else None
        if not token:
            current_app.logger.warning(f"Authentication attempt without token: {request.path}")
            return jsonify({'message': 'Authentication token is missing!'}), 401

        payload = decode_token_payload(token)
        user_id = payload['sub'] if payload else None
        if not user_id:
            current_app.logger.warning(f"Invalid token used for: {request.path}")
            return jsonify({'message': 'Invalid or expired token!'}), 401

        session_jti = payload.get('jti')

        # Release the DB connection before running the route so requests don't hold two connections.
        conn = None
        try:
            conn = db_handler.get_db_connection()
            conn.autocommit = True
            with conn.cursor() as cur:
                user, has_owner_column, session_revoked = _fetch_authenticated_user(
                    conn, cur, user_id, session_jti
                )
        except HTTPException:
            raise
        except Exception as e:
            current_app.logger.error(f"Authentication error: {e}")
            return jsonify({'message': 'Authentication error!'}), 500
        finally:
            if conn:
                db_handler.release_db_connection(conn)

        if not user:
            msg = 'Session expired or revoked!' if session_revoked else 'User not found or inactive!'
            return jsonify({'message': msg}), 401

        request.user = {
            'id': user[0],
            'username': user[1],
            'email': user[2],
            'is_admin': user[3],
            'session_jti': session_jti,
        }
        if has_owner_column:
            request.user.update({'is_owner': user[4], 'oidc_managed': user[5] is not None})

        try:
            return f(*args, **kwargs)
        except HTTPException:
            raise
        except Exception:
            current_app.logger.exception(f"Unhandled error in {request.path}")
            return jsonify({'message': 'Authentication error!'}), 500

    return decorated


def admin_required(f):
    """Decorator to protect routes that require admin privileges."""
    @wraps(f)
    @token_required
    def decorated(*args, **kwargs):
        if not request.user.get('is_admin', False):
            current_app.logger.error(f"User {request.user.get('username')} is not an admin")
            return jsonify({'message': 'Admin privileges required!'}), 403
        return f(*args, **kwargs)

    return decorated


def is_valid_email(email):
    """Validate email format."""
    return re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email) is not None


def is_valid_password(password):
    """Validate password strength: >= 8 chars with upper, lower, and digit."""
    return (
        len(password) >= 8
        and bool(re.search(r'[A-Z]', password))
        and bool(re.search(r'[a-z]', password))
        and bool(re.search(r'[0-9]', password))
    )


def is_password_too_long(password):
    """bcrypt rejects passwords longer than 72 UTF-8 bytes."""
    return len(password.encode('utf-8')) > 72